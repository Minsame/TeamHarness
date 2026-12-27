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


def _bootstrap_with_demo(vault_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """建好一个已登录、已 bootstrap 且带 demo 项目的最小 vault。"""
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
    rule = vault_root / "projects" / "demo" / "rules" / "R001.md"
    rule.parent.mkdir(parents=True, exist_ok=True)
    rule.write_text("---\ntitle: 发布前跑全量\n---\n发布前必须跑一遍全量回归\n", encoding="utf-8")
    docs = vault_root / "projects" / "demo" / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    (docs / "decisions.md").write_text("# 决策记录\n\n- 2026-12-20 决定用 SQLite 存索引\n", encoding="utf-8")
    (docs / "todo.md").write_text("# 待办\n\n- [ ] 补迁移脚本\n", encoding="utf-8")
    capsys.readouterr()


@requires_git
def test_resume_command_json(
    vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """resume 不传 --project 时自动选中唯一项目，输出决策 / 待办 / 规则。"""
    _bootstrap_with_demo(vault_root, capsys)

    code = main(["resume", "--account", "alice", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert code == 0
    assert payload["project"] == "demo"
    assert payload["decisions"][0]["text"] == "决定用 SQLite 存索引"
    assert payload["open_todos"][0]["text"] == "补迁移脚本"
    assert payload["rules"][0]["asset_id"] == "R001"


@requires_git
def test_resume_command_missing_project_exits_nonzero(
    vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _bootstrap_with_demo(vault_root, capsys)

    code = main(["resume", "--account", "alice", "--project", "ghost"])

    assert code == 1
    assert "项目不存在" in capsys.readouterr().err


@requires_git
def test_context_command_markdown(
    vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _bootstrap_with_demo(vault_root, capsys)

    code = main(["context", "--account", "alice"])
    output = capsys.readouterr().out

    assert code == 0
    assert "# 上下文（TeamHarness 个人金库）" in output
    assert "续接简报：demo" in output
    assert "## 资产索引" in output


@requires_git
def test_inject_command_write(
    vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _bootstrap_with_demo(vault_root, capsys)

    code = main(["inject", "--account", "alice", "--write"])
    output = capsys.readouterr().out

    assert code == 0
    assert "注入文件已写出" in output
    target = vault_root / ".harness-cache" / "injection.md"
    assert target.is_file()
    assert "当前项目：demo" in target.read_text(encoding="utf-8")


@requires_git
def test_dossier_generate_then_apply(
    vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _bootstrap_with_demo(vault_root, capsys)

    code = main(["dossier", "demo", "--account", "alice", "--no-llm", "--json"])
    report = json.loads(capsys.readouterr().out)
    assert code == 0
    assert report["mode"] == "deterministic"
    assert (vault_root / "distilled" / "projects" / "demo" / "dossier" / "overview.md").is_file()

    code = main(["dossier", "demo", "--account", "alice", "--apply", "--json"])
    applied = json.loads(capsys.readouterr().out)
    assert code == 0
    assert "overview.md" in applied["written"]
    # decisions.md / todo.md 草稿与现有用户文档逐字一致 → 跳过，不覆盖也不报冲突
    assert applied["pending"] == []
    assert set(applied["skipped"]) == {"decisions.md", "todo.md"}
    assert "决定用 SQLite 存索引" in (
        vault_root / "projects" / "demo" / "docs" / "decisions.md"
    ).read_text(encoding="utf-8")


def _make_cli_legacy_repo(legacy: Path) -> None:
    (legacy / "rules").mkdir(parents=True, exist_ok=True)
    (legacy / "rules" / "R001.md").write_text("rule\n", encoding="utf-8")
    (legacy / "modules" / "demo" / "rules").mkdir(parents=True, exist_ok=True)
    (legacy / "modules" / "demo" / "rules" / "R010.md").write_text("p\n", encoding="utf-8")


def test_migrate_command_dry_run_then_real(
    tmp_path: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """migrate 先预演再执行，JSON 汇总与落盘结果一致。"""
    legacy = tmp_path / "legacy"
    _make_cli_legacy_repo(legacy)

    code = main(["migrate", str(legacy), "--account", "alice", "--dry-run", "--json"])
    preview = json.loads(capsys.readouterr().out)
    assert code == 0
    assert preview["dry_run"] is True
    assert preview["counts"]["moved"] == 2
    assert not (legacy / "harness").exists()

    code = main(["migrate", str(legacy), "--account", "alice", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["ok"] is True
    assert payload["counts"]["moved"] == 2
    assert (legacy / "harness" / "rules" / "R001.md").is_file()
    assert (legacy / "projects" / "demo" / "rules" / "R010.md").is_file()


def test_migrate_command_text_output(
    tmp_path: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """缺省文本输出包含动作计数与下一步提示。"""
    legacy = tmp_path / "legacy"
    _make_cli_legacy_repo(legacy)

    code = main(["migrate", str(legacy), "--account", "alice"])
    output = capsys.readouterr().out

    assert code == 0
    assert "移动 2" in output
    assert "下一步" in output


def test_migrate_command_conflict_returns_1(
    tmp_path: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """目标同名不同内容时返回 1 并列出冲突文件。"""
    legacy = tmp_path / "legacy"
    _make_cli_legacy_repo(legacy)
    (legacy / "harness" / "rules").mkdir(parents=True, exist_ok=True)
    (legacy / "harness" / "rules" / "R001.md").write_text("different\n", encoding="utf-8")

    code = main(["migrate", str(legacy), "--account", "alice"])
    output = capsys.readouterr().out

    assert code == 1
    assert "冲突 1" in output
    assert "rules/R001.md" in output


def test_migrate_command_missing_source_returns_1(
    tmp_path: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """源目录不存在：返回 1 并给出错误信息。"""
    code = main(["migrate", str(tmp_path / "missing"), "--account", "alice"])
    assert code == 1
    assert "源目录不存在" in capsys.readouterr().err


def test_migrate_command_requires_account(
    tmp_path: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """既没登录也没传 --account：返回 1。"""
    legacy = tmp_path / "legacy"
    _make_cli_legacy_repo(legacy)
    code = main(["migrate", str(legacy)])
    assert code == 1
    err = capsys.readouterr().err
    assert "账号" in err and "--account" in err


@requires_git
def test_sync_command_pushes_local_change(
    remote_repo: Path, vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI sync：本机新增改动提交并推送到远端。"""
    from server.vault.git_ops import push
    from server.vault.tests.conftest import make_clone, seed_commit

    machine = make_clone(remote_repo, vault_root, name="dev-a")
    seed_commit(machine, {"harness/rules/R001.md": "# R001\n"}, message="init")
    assert push(machine, set_upstream=True)

    main(["login", "alice", "--local-root", str(machine)])
    capsys.readouterr()
    (machine / "harness" / "rules" / "R002.md").write_text("# R002\n", encoding="utf-8")

    code = main(["sync", "--account", "alice", "--local-root", str(machine), "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert code == 0
    assert payload["ok"]
    assert payload["pushed"]


@requires_git
def test_sync_command_disabled_project_not_pushed(
    remote_repo: Path, vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI sync：upload: false 的项目不随出站提交。"""
    from server.vault.git_ops import push
    from server.vault.tests.conftest import make_clone, seed_commit

    machine = make_clone(remote_repo, vault_root, name="dev-a")
    seed_commit(machine, {"harness/rules/R001.md": "# R001\n"}, message="init")
    assert push(machine, set_upstream=True)
    main(["login", "alice", "--local-root", str(machine)])
    capsys.readouterr()

    priv = machine / "projects" / "private"
    priv.mkdir(parents=True, exist_ok=True)
    (priv / "sync.yaml").write_text("upload: false\n", encoding="utf-8")
    (priv / "notes.md").write_text("# 私有笔记\n", encoding="utf-8")
    (machine / "harness" / "rules").mkdir(parents=True, exist_ok=True)
    (machine / "harness" / "rules" / "R002.md").write_text("# R002\n", encoding="utf-8")

    code = main(["sync", "--account", "alice", "--local-root", str(machine), "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert code == 0
    assert payload["ok"]
    assert any("projects/private/notes.md" in p for p in payload["skipped_upload"])


@requires_git
def test_adopt_command_merges_manifest(
    vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI adopt：把 analyze 产出的清单合入本地。"""
    _bootstrap_with_demo(vault_root, capsys)
    main(["analyze", "--account", "alice", "--no-llm", "--force"])
    capsys.readouterr()

    code = main(["adopt", "--account", "alice", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert code == 0
    assert payload["ok"]
