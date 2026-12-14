"""命令行入口测试。

只验证「换机换账号」这条主线上的命令能跑通并给出正确退出码，
不重复断言底层细节（那些在各自模块的用例里已经覆盖）。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from server.vault.cli import main

requires_git = pytest.mark.skipif(not shutil.which("git"), reason="需要本机安装 git")


def test_status_without_login(app_home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """未登录时 status 返回 1 并给出下一步提示。"""
    code = main(["status"])
    output = capsys.readouterr().out
    assert code == 1
    assert "尚未登录" in output


def test_login_then_status(app_home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """login 后 status 能显示账号与 device_id。"""
    assert main(["login", "alice"]) == 0
    capsys.readouterr()
    assert main(["status"]) == 0
    output = capsys.readouterr().out
    assert "alice" in output
    assert "device_id" in output


@requires_git
def test_bootstrap_json(vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """bootstrap --json 输出可解析的结构化结果。"""
    code = main(
        [
            "bootstrap",
            "--account",
            "alice",
            "--local-root",
            str(vault_root),
            "--software",
            "",
            "--skip-materialize",
            "--json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)

    assert code == 0
    assert payload["ok"] is True
    assert payload["account"] == "alice"
    names = [step["name"] for step in payload["steps"]]
    assert names[:3] == ["profile", "workspace", "layout"]


@requires_git
def test_bootstrap_requires_account(app_home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """没有激活账号又没有 --account 时返回 1。"""
    code = main(["bootstrap"])
    assert code == 1
    assert "尚未登录" in capsys.readouterr().err


@requires_git
def test_materialize_dry_run_on_empty_vault(
    vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """空仓库物化是提示而非报错，退出码 0。"""
    main(["login", "alice", "--local-root", str(vault_root)])
    main(["bootstrap", "--account", "alice", "--local-root", str(vault_root), "--skip-materialize"])
    capsys.readouterr()

    code = main(["materialize", "--account", "alice", "--dry-run"])
    output = capsys.readouterr().out

    assert code == 0
    assert "预演" in output


@requires_git
def test_analyze_requires_login(app_home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """未登录时 analyze 返回 1，不建任何目录。"""
    code = main(["analyze"])
    assert code == 1
    assert "尚未登录" in capsys.readouterr().err


@requires_git
def test_analyze_without_llm_merges_identical_rules(
    vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """没有模型也要能跑完夜间批，并对纯重复产出合并条目。"""
    main(["login", "alice", "--local-root", str(vault_root)])
    main(
        [
            "bootstrap",
            "--account",
            "alice",
            "--local-root",
            str(vault_root),
            "--skip-materialize",
        ]
    )
    same = "---\ntitle: 发布前跑全量\n---\n发布前必须跑一遍全量回归\n"
    for name in ("R001", "R002"):
        target = vault_root / "projects" / "demo" / "rules" / f"{name}.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(same, encoding="utf-8")
    capsys.readouterr()

    code = main(["analyze", "--account", "alice", "--no-llm", "--force"])
    output = capsys.readouterr().out

    assert code == 0
    assert "自动合并 1" in output
    assert (vault_root / "distilled" / "manifest.json").is_file()


@requires_git
def test_analyze_json_output(
    vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--json 输出可解析，且带批次号与统计。"""
    main(["login", "alice", "--local-root", str(vault_root)])
    main(
        [
            "bootstrap",
            "--account",
            "alice",
            "--local-root",
            str(vault_root),
            "--skip-materialize",
        ]
    )
    capsys.readouterr()

    code = main(["analyze", "--account", "alice", "--no-llm", "--json", "--force"])
    payload = json.loads(capsys.readouterr().out)

    assert code == 0
    assert payload["status"] == "success"
    assert payload["stats"]["assets_scanned"] == 0
    assert payload["run_id"]
