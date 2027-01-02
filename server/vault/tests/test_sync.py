"""同步编排的测试。

全部对着真实 git 仓库跑（本地裸仓库充当 origin），不 mock：
裁决逻辑的正确性完全依赖 git 的三点比较，mock 掉就测不到真东西。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from server.vault import git_ops
from server.vault.sync import CONFLICT_DIRNAME, build_plan, sync as _sync


def sync(*args, **kwargs):
    kwargs.setdefault('allow_protected', True)
    return _sync(*args, **kwargs)
from server.vault.tests.conftest import make_clone, seed_commit


def _init_pair(remote: Path, tmp_path: Path) -> tuple[Path, Path]:
    """建两台「机器」：A 先推初始提交，B 再克隆。"""
    machine_a = make_clone(remote, tmp_path / "machine-a", name="dev-a")
    seed_commit(machine_a, {"harness/rules/R041.md": "# R041 初始\n"}, message="init")
    assert git_ops.push(machine_a, set_upstream=True)

    machine_b = make_clone(remote, tmp_path / "machine-b", name="dev-b")
    return machine_a, machine_b


def test_plan_without_remote(vault_root: Path) -> None:
    """没有远端时预演直接说明原因，不当成错误。"""
    from server.vault.layout import ensure_layout

    ensure_layout(vault_root, account="alice")
    git_ops.init_repo(vault_root)

    plan = build_plan(vault_root)

    assert plan.can_proceed is False
    assert "没有配置远端" in plan.reason


def test_plan_not_a_repo(tmp_path: Path) -> None:
    """目录不是仓库时也给出明确原因。"""
    plan = build_plan(tmp_path / "nope")
    assert plan.can_proceed is False
    assert "不是 Git 仓库" in plan.reason


def test_local_ahead_pushes(remote_repo: Path, tmp_path: Path) -> None:
    """只有本地改动 → 提交并推送，远端 HEAD 前进。"""
    machine_a, _ = _init_pair(remote_repo, tmp_path)

    seed_commit(machine_a, {"harness/rules/R042.md": "# R042 新增\n"}, message="add R042")
    result = sync(machine_a)

    assert result.ok
    assert result.pushed
    assert result.taken_from_remote == []
    assert git_ops.rev_parse(machine_a, "origin/main") == git_ops.head_sha(machine_a)


def test_remote_ahead_fast_forwards(remote_repo: Path, tmp_path: Path) -> None:
    """只有远端改动、本地干净 → 快进，本地文件跟着更新。"""
    machine_a, machine_b = _init_pair(remote_repo, tmp_path)

    seed_commit(machine_a, {"harness/rules/R043.md": "# R043 由 A 新增\n"}, message="add R043")
    assert sync(machine_a).ok

    result = sync(machine_b)

    assert result.ok
    assert result.fast_forwarded
    assert (machine_b / "harness" / "rules" / "R043.md").is_file()


def test_sync_repairs_empty_core_files_before_commit(remote_repo: Path, tmp_path: Path) -> None:
    """同步前发现核心引导文件为空会自动补模板，并随本次同步提交推送。"""
    machine_a, _ = _init_pair(remote_repo, tmp_path)
    seed_commit(
        machine_a,
        {
            ".teamharness/vault.yaml": "account: alice\n",
            "AGENTS.md": "",
            "harness/skills/vault-recording.md": " \n",
        },
        message="break core docs",
    )

    result = sync(machine_a)

    assert result.ok
    assert any(step.name == "核心引导" and step.ok for step in result.steps)
    assert (machine_a / "AGENTS.md").read_text(encoding="utf-8").startswith("# 个人金库协作入口")
    assert not (machine_a / "harness" / "skills" / "vault-recording.md").exists()
    assert (
        machine_a / "harness" / "skills" / "vault-recording" / "SKILL.md"
    ).stat().st_size > 100
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=machine_a, capture_output=True, text=True, check=True
    ).stdout.strip()
    assert status == ""


def test_diverged_different_files_merges_both(remote_repo: Path, tmp_path: Path) -> None:
    """两侧改不同文件 → 双向合并，两边内容都在。"""
    machine_a, machine_b = _init_pair(remote_repo, tmp_path)

    seed_commit(machine_a, {"harness/rules/RA.md": "# A 侧规则\n"}, message="A")
    assert sync(machine_a).ok

    seed_commit(machine_b, {"harness/rules/RB.md": "# B 侧规则\n"}, message="B")
    result = sync(machine_b)

    assert result.ok
    assert "harness/rules/RA.md" in result.taken_from_remote
    assert (machine_b / "harness" / "rules" / "RA.md").is_file()
    assert (machine_b / "harness" / "rules" / "RB.md").is_file()
    # 合并结果已推回远端，A 下次能拿到
    assert git_ops.rev_parse(machine_b, "origin/main") == git_ops.head_sha(machine_b)


def test_same_file_diverged_local_wins(remote_repo: Path, tmp_path: Path) -> None:
    """两侧改同一文件 → 本机赢，远端版本整份留档。"""
    machine_a, machine_b = _init_pair(remote_repo, tmp_path)

    seed_commit(machine_a, {"harness/rules/R041.md": "# R041 远端版本\n"}, message="remote edit")
    assert sync(machine_a).ok

    seed_commit(machine_b, {"harness/rules/R041.md": "# R041 本机版本\n"}, message="local edit")
    result = sync(machine_b)

    assert result.ok
    assert "harness/rules/R041.md" in result.kept_local
    assert "harness/rules/R041.md" in result.archived

    # 本机内容原样保留，一个字节都没被覆盖
    local_text = (machine_b / "harness" / "rules" / "R041.md").read_text(encoding="utf-8")
    assert "本机版本" in local_text

    # 远端版本落在留档目录，可事后查看
    conflict_dir = Path(result.conflict_dir)
    assert conflict_dir.is_dir()
    archived_text = (conflict_dir / "harness" / "rules" / "R041.md").read_text(encoding="utf-8")
    assert "远端版本" in archived_text


def test_remote_deleted_local_modified_keeps_file(remote_repo: Path, tmp_path: Path) -> None:
    """远端删、本地改 → 本机赢，文件保留，删除意图记一笔。"""
    machine_a, machine_b = _init_pair(remote_repo, tmp_path)

    (machine_a / "harness" / "rules" / "R041.md").unlink()
    git_ops.commit_all(machine_a, "delete R041")
    assert sync(machine_a).ok

    seed_commit(machine_b, {"harness/rules/R041.md": "# R041 本机改过\n"}, message="local edit")
    result = sync(machine_b)

    assert result.ok
    assert (machine_b / "harness" / "rules" / "R041.md").is_file()
    marker = Path(result.conflict_dir) / "harness" / "rules" / "R041.md.remote-deleted"
    assert marker.is_file()


def test_dry_run_writes_nothing(remote_repo: Path, tmp_path: Path) -> None:
    """预演不提交、不写文件、不推送。"""
    machine_a, machine_b = _init_pair(remote_repo, tmp_path)

    seed_commit(machine_a, {"harness/rules/RA.md": "# A\n"}, message="A")
    assert sync(machine_a).ok

    before_head = git_ops.head_sha(machine_b)
    seed_commit(machine_b, {"harness/rules/RB.md": "# B\n"}, message="B")
    after_local_head = git_ops.head_sha(machine_b)

    result = sync(machine_b, dry_run=True)

    assert result.ok
    assert result.dry_run
    # 没有新提交、没有拉到远端文件、没有推送
    assert git_ops.head_sha(machine_b) == after_local_head
    assert not (machine_b / "harness" / "rules" / "RA.md").exists()
    assert git_ops.rev_parse(machine_b, "origin/main") != after_local_head
    assert before_head != after_local_head  # 确认本地确实领先了一步


def test_no_commit_rejects_dirty_worktree(remote_repo: Path, tmp_path: Path) -> None:
    """显式关掉自动提交时，脏工作区一律拒绝。"""
    machine_a, _ = _init_pair(remote_repo, tmp_path)

    # 制造未提交改动
    (machine_a / "harness" / "rules" / "dirty.md").write_text("x", encoding="utf-8")

    result = sync(machine_a, auto_commit=False)

    assert result.ok is False
    assert "工作区不干净" in result.message


def test_already_up_to_date(remote_repo: Path, tmp_path: Path) -> None:
    """两边一致时直接返回，不做多余动作。"""
    machine_a, machine_b = _init_pair(remote_repo, tmp_path)

    result = sync(machine_b, push_enabled=False)

    assert result.ok
    assert "已是最新" in result.message


def test_sync_after_identical_then_local_edit_pushes(remote_repo: Path, tmp_path: Path) -> None:
    """回归：两边一致后本地又改一笔，必须推送，不能报「已是最新」。

    build_plan 在两边一致时会提前返回、不设 base_sha；提交改变 HEAD 后若不重算，
    后续裁决会拿着过期的空 base_sha 掉进「无共同历史」分支，
    把远端整棵树当成分叉历史留档。
    """
    machine_a, _ = _init_pair(remote_repo, tmp_path)

    # 先确认一次「已是最新」
    first = sync(machine_a, push_enabled=False)
    assert "已是最新" in first.message

    # 此时再加一笔本地改动
    seed_commit(machine_a, {"harness/rules/R044.md": "# R044 新规则\n"}, message="add R044")
    result = sync(machine_a)

    assert result.ok
    assert result.pushed
    # 走的是「本机领先直接推」，不是「无共同历史」
    assert "<整棵树>" not in result.archived
    assert git_ops.rev_parse(machine_a, "origin/main") == git_ops.head_sha(machine_a)


def test_first_sync_pushes_initial_commit(remote_repo: Path, tmp_path: Path) -> None:
    """回归：首次同步（两边都空 → 提交 → 远端仍空）必须推送上去。

    这是最容易漏的一条：预演阶段判「两边均为空」，提交之后若还看旧标志，
    会直接返回「已是最新」，那个初始提交永远推不出去。
    """
    machine = make_clone(remote_repo, tmp_path / "machine-a", name="dev-a")
    seed_commit(machine, {"harness/rules/R041.md": "# R041\n"}, message="init")

    result = sync(machine)

    assert result.ok
    assert result.pushed
    assert git_ops.rev_parse(machine, "origin/main") == git_ops.head_sha(machine)


def test_sync_log_written(remote_repo: Path, tmp_path: Path) -> None:
    """发生实际同步时留一行日志，便于事后复盘。"""
    machine_a, machine_b = _init_pair(remote_repo, tmp_path)

    seed_commit(machine_a, {"harness/rules/RA.md": "# A\n"}, message="A")
    assert sync(machine_a).ok
    seed_commit(machine_b, {"harness/rules/RB.md": "# B\n"}, message="B")
    assert sync(machine_b).ok

    log_path = machine_b / ".teamharness" / "sync.log"
    assert log_path.is_file()
    assert "merge" in log_path.read_text(encoding="utf-8")


def test_conflict_dir_ignored_by_git(remote_repo: Path, tmp_path: Path) -> None:
    """冲突留档不该被提交进仓库，否则会随同步传播、越积越多。"""
    machine_a, machine_b = _init_pair(remote_repo, tmp_path)

    # 补上骨架里的 .gitignore
    from server.vault.layout import DEFAULT_GITIGNORE

    (machine_b / ".gitignore").write_text(DEFAULT_GITIGNORE, encoding="utf-8")

    seed_commit(machine_a, {"harness/rules/R041.md": "# 远端\n"}, message="remote")
    assert sync(machine_a).ok
    seed_commit(machine_b, {"harness/rules/R041.md": "# 本机\n"}, message="local")
    result = sync(machine_b)

    assert result.archived
    status = git_ops.run_git(["status", "--porcelain"], cwd=machine_b).stdout
    assert CONFLICT_DIRNAME not in status


def _head_tree(repo: Path) -> set[str]:
    completed = git_ops.run_git(["ls-tree", "-r", "--name-only", "HEAD"], cwd=repo)
    return {p for p in completed.stdout.splitlines() if p.strip()}


def test_disabled_project_not_pushed(remote_repo: Path, tmp_path: Path) -> None:
    """upload: false 的项目：本机改动不提交、不推送，其它资产照常上传。"""
    machine_a, machine_b = _init_pair(remote_repo, tmp_path)

    priv = machine_b / "projects" / "private"
    priv.mkdir(parents=True, exist_ok=True)
    (priv / "sync.yaml").write_text("upload: false\n", encoding="utf-8")
    (priv / "notes.md").write_text("# 私有笔记\n", encoding="utf-8")
    (machine_b / "harness" / "rules").mkdir(parents=True, exist_ok=True)
    (machine_b / "harness" / "rules" / "R042.md").write_text("# R042\n", encoding="utf-8")

    result = sync(machine_b)

    assert result.ok
    assert result.pushed
    tree = _head_tree(machine_b)
    assert "harness/rules/R042.md" in tree
    assert "projects/private/notes.md" not in tree
    assert "projects/private/sync.yaml" not in tree
    assert any("projects/private/notes.md" in p for p in result.skipped_upload)
    # 远端也没有私有文件
    assert "projects/private/notes.md" not in _head_tree(machine_a)


def test_disabled_project_inbound_still_pulled(remote_repo: Path, tmp_path: Path) -> None:
    """开关只挡出站：远端已有的私有项目文件，本机没动过仍会被拉下来。"""
    machine_a, machine_b = _init_pair(remote_repo, tmp_path)

    seed_commit(machine_a, {"projects/private/notes.md": "# v1\n"}, message="seed")
    assert sync(machine_a).ok

    # B 本地提交一条允许上传的规则，形成分叉；同时关掉私有项目上传
    (machine_b / "harness" / "rules").mkdir(parents=True, exist_ok=True)
    (machine_b / "harness" / "rules" / "R-local.md").write_text("# 本机\n", encoding="utf-8")
    seed_commit(machine_b, {"harness/rules/R-local.md": "# 本机\n"}, message="local")
    priv = machine_b / "projects" / "private"
    priv.mkdir(parents=True, exist_ok=True)
    (priv / "sync.yaml").write_text("upload: false\n", encoding="utf-8")

    # A 改私有项目文件并推送
    (machine_a / "projects" / "private" / "notes.md").write_text("# v2\n", encoding="utf-8")
    git_ops.commit_all(machine_a, "update private")
    assert sync(machine_a).ok

    result = sync(machine_b)

    assert result.ok
    assert "projects/private/notes.md" in result.taken_from_remote
    pulled = (machine_b / "projects" / "private" / "notes.md").read_text(encoding="utf-8")
    assert "# v2" in pulled


def _add_remote(repo: Path, remote: Path) -> None:
    git_ops.run_git(["remote", "add", "origin", str(remote)], cwd=repo)


def test_local_empty_takes_remote_head(remote_repo: Path, tmp_path: Path) -> None:
    """本地无提交、远端有 → 直接以远端 HEAD 为起点。"""
    _init_pair(remote_repo, tmp_path)

    fresh = git_ops.init_repo(tmp_path / "machine-c")
    git_ops.ensure_identity(fresh)
    _add_remote(fresh, remote_repo)

    result = sync(fresh)

    assert result.ok
    assert result.fast_forwarded
    assert (fresh / "harness" / "rules" / "R041.md").is_file()


def test_unrelated_history_keeps_local_and_archives_remote(remote_repo: Path, tmp_path: Path) -> None:
    """两条互不相干的历史：保留本机版本，远端整棵树留档。"""
    _init_pair(remote_repo, tmp_path)

    other = git_ops.init_repo(tmp_path / "machine-c")
    git_ops.ensure_identity(other)
    git_ops.run_git(["config", "user.name", "dev-c"], cwd=other)
    git_ops.run_git(["config", "user.email", "dev-c@local"], cwd=other)
    _add_remote(other, remote_repo)
    seed_commit(other, {"harness/rules/LOCAL.md": "# 本机独立历史\n"}, message="local init")

    result = sync(other)

    assert result.ok
    assert "<整棵树>" in result.archived
    assert (other / "harness" / "rules" / "LOCAL.md").is_file()
    archived = Path(result.conflict_dir)
    assert archived.is_dir()
    assert (archived / "harness" / "rules" / "R041.md").is_file()


def test_remote_deleted_file_local_untouched_is_removed(remote_repo: Path, tmp_path: Path) -> None:
    """远端删除、本地没动过（本机另有改动形成分叉）→ 跟着删除。"""
    machine_a, machine_b = _init_pair(remote_repo, tmp_path)

    (machine_a / "harness" / "rules" / "R041.md").unlink()
    git_ops.commit_all(machine_a, "delete R041")
    assert sync(machine_a).ok

    # B 另有一条本地提交，形成分叉，走三向裁决而不是快进
    seed_commit(machine_b, {"harness/rules/RB.md": "# B\n"}, message="B")
    result = sync(machine_b)

    assert result.ok
    assert "harness/rules/R041.md" in result.taken_from_remote
    assert not (machine_b / "harness" / "rules" / "R041.md").exists()


def test_push_disabled_leaves_remote_untouched(remote_repo: Path, tmp_path: Path) -> None:
    """关掉推送：本地合入照常，远端 HEAD 不变。"""
    machine_a, machine_b = _init_pair(remote_repo, tmp_path)
    seed_commit(machine_a, {"harness/rules/RA.md": "# A\n"}, message="A")
    before = git_ops.rev_parse(machine_b, "origin/main")

    result = sync(machine_a, push_enabled=False)

    assert result.ok
    assert not result.pushed
    assert git_ops.rev_parse(machine_a, "origin/main") == before


def test_plan_fetch_failure_reports_reason(remote_repo: Path, tmp_path: Path) -> None:
    """fetch 不通（离线/远端不可达）→ 预演明确报原因，不当成错误。"""
    machine = make_clone(remote_repo, tmp_path / "m", name="dev-x")
    git_ops.run_git(["remote", "set-url", "origin", str(tmp_path / "missing.git")], cwd=machine)

    plan = build_plan(machine)

    assert plan.can_proceed is False
    assert "fetch 失败" in plan.reason
    assert "missing.git" in plan.reason


def test_git_env_noninteractive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GIT_TERMINAL_PROMPT", raising=False)
    monkeypatch.delenv("GCM_INTERACTIVE", raising=False)
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)

    env = git_ops.git_env()

    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GCM_INTERACTIVE"] == "never"
    assert env.get("GIT_SSH_COMMAND", "").endswith("StrictHostKeyChecking=accept-new") or (
        env.get("GIT_SSH_COMMAND", "") == ""
    )
    if "GIT_SSH_COMMAND" in env:
        assert "-o StrictHostKeyChecking=accept-new" in env["GIT_SSH_COMMAND"]


def test_sync_push_failure_message_includes_git_detail(
    remote_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = make_clone(remote_repo, tmp_path / "m-push", name="dev-p")
    seed_commit(machine, {"a.md": "local\n"}, message="seed")

    def fake_push(path, *, remote="origin", branch="", set_upstream=False, timeout=600, error_out=None):
        if error_out is not None:
            error_out.append("fatal: remote rejected; Permission denied (publickey)")
        return False

    monkeypatch.setattr(git_ops, "push", fake_push)
    result = sync(machine)

    assert result.ok is False
    assert "推送失败" in result.message
    assert "remote rejected" in result.message
    assert "Permission denied (publickey)" in result.message


def test_run_git_timeout_reports_clear_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def fake_run(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 5)

    monkeypatch.setattr(git_ops, "git_executable", lambda: "git")
    monkeypatch.setattr(git_ops.subprocess, "run", fake_run)

    completed = git_ops.run_git(["fetch", "origin"], cwd=tmp_path, timeout=5)
    assert completed.returncode == 124
    assert "超时" in completed.stderr
    assert "5 秒" in completed.stderr

    with pytest.raises(git_ops.GitCommandError) as excinfo:
        git_ops.run_git(["fetch", "origin"], cwd=tmp_path, check=True, timeout=5)
    assert "超时" in str(excinfo.value)


def test_write_text_none_does_not_truncate_existing_file(tmp_path: Path) -> None:
    from server.vault import sync as sync_mod

    target = tmp_path / "vault-recording.md"
    target.write_text("保留的原内容\n", encoding="utf-8")

    with pytest.raises(TypeError, match="必须是字符串"):
        sync_mod._write_text(target, None)

    assert target.read_text(encoding="utf-8") == "保留的原内容\n"


def test_apply_target_change_none_content_keeps_original_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from server.vault import sync as sync_mod

    target = tmp_path / "vault-recording.md"
    target.write_text("金库原内容\n", encoding="utf-8")
    monkeypatch.setattr(git_ops, "read_file_at", lambda *args, **kwargs: None)
    result = sync_mod.SyncResult()

    with pytest.raises(git_ops.GitCommandError, match="未返回文本"):
        sync_mod._apply_target_change(tmp_path, "abc123", "vault-recording.md", "M", result)

    assert target.read_text(encoding="utf-8") == "金库原内容\n"
    assert result.taken_from_remote == []


def test_read_file_at_raises_clear_error_when_git_show_has_no_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo = git_ops.init_repo(tmp_path / "repo")
    monkeypatch.setattr(
        git_ops, "run_git",
        lambda *args, **kwargs: subprocess.CompletedProcess(["git"], 0, None, ""),
    )

    with pytest.raises(git_ops.GitCommandError, match="未返回文本输出"):
        git_ops.read_file_at(repo, "HEAD", "vault-recording.md")