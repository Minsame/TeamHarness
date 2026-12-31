"""tools/spec_check.py 的行为测试：ruff/AST 违规识别、存量基线冻结、行数上限、暂存筛选与 lint 事件记录。"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_module():
    spec = importlib.util.spec_from_file_location("spec_check", ROOT / "tools" / "spec_check.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


spec_check = _load_module()


def _cfg(**overrides):
    cfg = {
        "ruff_select": ["E4", "E7", "E9", "F"],
        "exclude_dirs": [".venv", "build"],
        "max_effective_lines": {"default": 1000, "test": 1500, "style": 1200, "const": 2000},
        "baseline": ".specgate-baseline.json",
    }
    cfg.update(overrides)
    return cfg


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_new_violations_detected_without_baseline(tmp_path):
    _write(
        tmp_path,
        "server/sample.py",
        "import os\n\n\ndef f():\n    try:\n        return 1\n    except Exception:\n        pass\n\n    breakpoint()\n",
    )
    result = spec_check.evaluate(tmp_path, ["server/sample.py"], _cfg())

    codes = {item.code for item in result["new_violations"]}
    assert {"F401", "SPEC001", "SPEC002"} <= codes


def test_baseline_freezes_existing_violations_only(tmp_path):
    rel = "server/legacy.py"
    _write(tmp_path, rel, "import os\n\n\ndef f():\n    return 1\n")
    baseline = {"version": 1, "counts": {f"{rel}|F401": 1}, "max_lines": {}}

    frozen = spec_check.evaluate(tmp_path, [rel], _cfg(), baseline=baseline)
    assert frozen["new_violations"] == []

    _write(tmp_path, rel, "import os\nimport sys\n\n\ndef f():\n    return 1\n")
    grown = spec_check.evaluate(tmp_path, [rel], _cfg(), baseline=baseline)
    new_codes = [item.code for item in grown["new_violations"]]
    assert new_codes == ["F401"]


def test_effective_line_limit_allows_baseline_frozen_file(tmp_path):
    rel = "server/big.py"
    body = "\n".join(f"x{i} = {i}" for i in range(6)) + "\n\n# 注释不计\n"
    _write(tmp_path, rel, body)
    cfg = _cfg(max_effective_lines={"default": 5, "test": 5, "style": 5, "const": 5})

    fresh = spec_check.evaluate(tmp_path, [rel], cfg, baseline={"version": 1, "counts": {}, "max_lines": {}})
    assert [item.code for item in fresh["new_violations"]] == ["FILE_LINES"]

    frozen = spec_check.evaluate(
        tmp_path, [rel], cfg, baseline={"version": 1, "counts": {}, "max_lines": {rel: 6}}
    )
    assert frozen["new_violations"] == []


def test_staged_python_files_only_lists_added_python(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    _write(tmp_path, "server/staged.py", "VALUE = 1\n")
    _write(tmp_path, "server/untracked.py", "VALUE = 2\n")
    subprocess.run(["git", "add", "server/staged.py"], cwd=tmp_path, check=True)

    rels = spec_check.staged_python_files(tmp_path, _cfg())

    assert rels == ["server/staged.py"]


def test_load_rule_lint_codes_parses_inline_and_block_lists(tmp_path):
    vault = tmp_path / "vault"
    _write(
        vault,
        "harness/rules/R010.md",
        "---\ntitle: 先用后导入\nlint_codes:\n- F821\n- SPEC001\n---\n正文\n",
    )
    _write(vault, "harness/rules/R011.md", "---\ntitle: 别名\nlint_codes: [f811, F401]\n---\n正文\n")

    mapping = spec_check.load_rule_lint_codes(vault)

    assert mapping["F821"] == ["R010"]
    assert mapping["SPEC001"] == ["R010"]
    assert mapping["F811"] == ["R011"]
    assert mapping["F401"] == ["R011"]


def test_append_lint_events_records_new_violations_and_dedupes_same_day(tmp_path):
    rel = "server/sample.py"
    _write(tmp_path, rel, "import os\n\n\ndef f():\n    return 1\n")
    cfg = _cfg()
    empty_baseline = {"version": 1, "counts": {}, "max_lines": {}}
    result = spec_check.evaluate(tmp_path, [rel], cfg, baseline=empty_baseline)

    records = spec_check.append_lint_events(tmp_path, result["new_violations"], cfg, {"F401": ["R010"]})
    again = spec_check.append_lint_events(tmp_path, result["new_violations"], cfg, {"F401": ["R010"]})

    assert [(item["code"], item["rel"], item["line"]) for item in records] == [("F401", rel, 1)]
    assert records[0]["rule_ids"] == ["R010"] and records[0]["ts"]
    assert again == []
    lines = spec_check.lint_events_path(tmp_path, cfg).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["code"] == "F401"

    frozen_baseline = {"version": 1, "counts": {f"{rel}|F401": 1}, "max_lines": {}}
    frozen = spec_check.evaluate(tmp_path, [rel], cfg, baseline=frozen_baseline)
    assert spec_check.append_lint_events(tmp_path, frozen["new_violations"], cfg, {"F401": ["R010"]}) == []


def test_main_records_local_and_vault_rule_events(tmp_path, monkeypatch):
    _write(tmp_path, ".specgate.json", json.dumps(_cfg()))
    _write(tmp_path, "server/sample.py", "import os\n\n\ndef f():\n    return 1\n")
    vault = tmp_path / "vault"
    _write(vault, "harness/rules/R010.md", "---\ntitle: 先用后导入\nlint_codes:\n- F401\n---\n正文\n")
    monkeypatch.setattr(spec_check, "ROOT", tmp_path)
    monkeypatch.delenv("HARNESS_VAULT_ROOT", raising=False)

    code = spec_check.main(["--vault", str(vault)])

    assert code == 1
    lines = spec_check.lint_events_path(tmp_path, _cfg()).read_text(encoding="utf-8").splitlines()
    event = json.loads(lines[0])
    assert event["code"] == "F401" and event["rule_ids"] == ["R010"]
    from server.vault import rule_events

    failures = rule_events.list_events(vault, event="failed", source="lint.spec_check")
    assert [(item["asset_id"], item["source"]) for item in failures] == [("R010", "lint.spec_check")]
