"""技能版本、跨工具查重、版本缓存与回传基准校验测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from server.vault import context, failures, skill_versions, skills
from server.vault.cli import main
from server.vault.layout import ensure_layout


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _skill(vault: Path, name: str, version: str, body: str, extra: dict[str, str] | None = None) -> Path:
    directory = vault / "harness" / "skills" / name
    _write(
        directory / "SKILL.md",
        f"---\nname: {name}\nversion: {version}\ndescription: 演示技能 {name}\n---\n{body}\n",
    )
    for rel, content in (extra or {}).items():
        _write(directory / rel, content)
    return directory


def test_version_parse_revision_and_list_skills(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    ensure_layout(vault, account="alice")
    _skill(vault, "alpha", "1.2", "第一版")
    _write(vault / "harness" / "skills" / "legacy.md", "---\nname: legacy\n---\n无版本\n")

    items = {item.name: item for item in skills.list_skills(vault)}
    assert items["alpha"].version == "1.2"
    assert items["alpha"].revision == skill_versions.content_revision(
        "directory", vault / "harness" / "skills" / "alpha"
    )
    assert items["legacy"].version == skill_versions.DEFAULT_VERSION
    assert items["legacy"].revision == skill_versions.content_revision(
        "file", vault / "harness" / "skills" / "legacy.md"
    )
    assert skill_versions.compare_versions("1.2", "1.10") < 0


def test_install_safe_upgrade_remove_stale_refuse_downgrade_and_conflict(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    ensure_layout(vault, account="alice")
    target = tmp_path / "tool-skills"
    _skill(vault, "demo", "1", "v1", {"old_helper.py": "print('old')"})

    first = skills.install_skill(vault, "demo", target)
    assert first["action"] == "copied" and first["version"] == "1"
    manifest = skills._load_skill_manifest(target)
    assert manifest["skills"]["demo"]["version"] == "1"

    shutil_old = vault / "harness" / "skills" / "demo" / "old_helper.py"
    shutil_old.unlink()
    _skill(vault, "demo", "2", "v2", {"new_helper.py": "print('new')"})
    upgraded = skills.install_skill(vault, "demo", target)
    assert upgraded["version"] == "2" and upgraded["updated"] is True
    assert (target / "demo" / "SKILL.md").read_text(encoding="utf-8").find("v2") >= 0
    assert not (target / "demo" / "old_helper.py").exists()
    assert (target / "demo" / "new_helper.py").is_file()

    _skill(vault, "demo", "1", "back to v1")
    with pytest.raises(skills.SkillError, match="拒绝降级"):
        skills.install_skill(vault, "demo", target)
    forced = skills.install_skill(vault, "demo", target, force=True)
    assert forced["action"] == "copied" and forced["version"] == "1"

    _skill(vault, "demo", "2", "v2 again")
    _write(target / "demo" / "SKILL.md", "---\nname: demo\nversion: 2\n---\n模型本地改动\n")
    with pytest.raises(skills.SkillError, match="目标已存在不同内容"):
        skills.install_skill(vault, "demo", target)


def _prepare_states(tmp_path: Path) -> tuple[Path, Path, Path]:
    vault = tmp_path / "vault"
    ensure_layout(vault, account="alice")
    target1, target2 = tmp_path / "t1", tmp_path / "t2"
    _skill(vault, "alpha", "1", "alpha v1")
    skills.install_skill(vault, "alpha", target1)
    skills.install_skill(vault, "alpha", target2)
    _skill(vault, "alpha", "2", "alpha v2")

    _skill(vault, "beta", "1", "beta v1")
    skills.install_skill(vault, "beta", target1)
    _write(target1 / "beta" / "SKILL.md", "---\nname: beta\nversion: 1.1\n---\n本地改\n")

    _skill(vault, "gamma", "1", "gamma v1")
    skills.install_skill(vault, "gamma", target1)
    _write(target1 / "gamma" / "SKILL.md", "---\nname: gamma\nversion: 1.1\n---\n本地改\n")
    _skill(vault, "gamma", "2", "gamma v2")

    _skill(vault, "delta", "1", "delta v1")
    skills.install_skill(vault, "delta", target1)
    delta_dir = target1 / "delta"
    _write(delta_dir / "SKILL.md", "---\nname: delta\nversion: 2\n---\n目标更新\n")
    manifest = skills._load_skill_manifest(target1)
    manifest["skills"]["delta"]["sha256"] = skills._install_hash(delta_dir)
    manifest["skills"]["delta"]["version"] = "2"
    skills._save_skill_manifest(target1, manifest)

    _skill(vault, "epsilon", "1", "未登记副本")
    _write(target2 / "epsilon" / "SKILL.md", "---\nname: epsilon\nversion: 1\n---\n未登记副本\n")
    return vault, target1, target2


def test_check_versions_states_duplicates_and_cache(tmp_path: Path) -> None:
    vault, target1, target2 = _prepare_states(tmp_path)
    report = skill_versions.check_versions(vault, targets=[target1, target2])
    items = {item["name"]: item for item in report["skills"]}

    def states(name: str) -> dict[str, str]:
        return {Path(c["target"]).name: c["state"] for c in items[name]["copies"]}

    assert states("alpha") == {"t1": "vault_newer", "t2": "vault_newer"}
    assert items["alpha"]["duplicate"] is True
    assert states("beta") == {"t1": "local_modified"}
    assert states("gamma") == {"t1": "conflict"}
    assert states("delta") == {"t1": "vault_older"}
    assert states("epsilon") == {"t2": "unregistered"}
    assert report["counts"]["unregistered"] == 1

    refreshed = skill_versions.refresh_version_cache(vault, targets=[target1, target2])
    cache = skill_versions.load_version_cache(vault)
    assert cache["generated_at"] == refreshed["generated_at"]
    summary = skill_versions.version_summary(cache)
    payload = context.vault_context(vault)
    markdown = payload["markdown"]
    assert "## 技能版本提醒" in markdown
    assert "alpha" in markdown and "beta" in markdown
    assert payload["counts"]["skill_version_issues"] >= 1
    assert any(item["name"] == "alpha" for item in summary["skills"])
    injection = context.build_injection(vault)
    assert "## 技能版本提醒" in injection


def test_write_note_baseline_mismatch_blocks_harvest(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    ensure_layout(vault, account="alice")
    target = tmp_path / "tool-skills"
    _skill(vault, "demo", "1", "v1")
    skills.install_skill(vault, "demo", target)
    _write(target / "demo" / "SKILL.md", "---\nname: demo\nversion: 1.1\n---\n工具侧修改\n")
    note = skills.write_skill_note(
        vault, "demo", reason="补充边界", scenario="模型使用时发现遗漏", targets=[str(target)],
    )
    assert note["ok"] is True
    saved = json.loads((target / "demo" / skills.CHANGE_NOTE).read_text(encoding="utf-8"))
    assert saved["base_version"] == "1" and saved["base_revision"]

    _write(vault / "harness" / "skills" / "demo" / "extra.md", "金库在工具修改期间新增内容\n")
    result = skills.harvest_skill_changes(vault, targets=[str(target)])
    assert result["ok"] is False and result["imported"] == []
    assert result["failures"][0]["error_code"] == "skill_version_mismatch"
    assert "工具侧修改" not in (vault / "harness" / "skills" / "demo" / "SKILL.md").read_text(encoding="utf-8")
    listing = failures.list_failures(vault, status="open")
    assert any(item["error_code"] == "skill_version_mismatch" for item in listing["items"])
    assert Path(result["conflicts"][0]["archive"]).exists()


def test_cli_skill_versions_json(
    app_home: Path, vault_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ensure_layout(vault_root, account="alice")
    _skill(vault_root, "cli-demo", "1", "v1")
    target = tmp_path / "tool-skills"
    assert main(["login", "alice", "--local-root", str(vault_root)]) == 0
    capsys.readouterr()
    skills.install_skill(vault_root, "cli-demo", target)
    assert main([
        "skill", "versions", "--target", str(target),
        "--account", "alice", "--json",
    ]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"]["identical"] == 1
    assert (vault_root / skill_versions.VERSION_CACHE_RELPATH).is_file()