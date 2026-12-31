"""独立后台同步服务（service）的测试。

覆盖三层：
1. 纯逻辑：时间校验、任务命令拼装、环境文件、schtasks 参数与结果翻译（假 runner）。
2. 真实 git 仓库上的 sync / nightly 一次性执行（本地裸仓库充当 origin）。
3. CLI 子命令 `harness service run/install/uninstall/status` 的退出码与输出。
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from server.vault import changes, git_ops, service
from server.vault.cli import main
from server.vault.tests.conftest import make_clone, seed_commit

requires_git = pytest.mark.skipif(not shutil.which("git"), reason="需要本机安装 git")


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


class _FakeLLM:
    """按预设返回 JSON 的假模型，不触网。"""

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload
        self.calls = 0

    def chat(self, messages, *, schema=None, **kwargs):  # noqa: ANN001
        self.calls += 1
        return {
            "content": json.dumps(self._payload, ensure_ascii=False),
            "usage": {"total_tokens": 10},
            "model": "fake",
        }


class _FakeSchtasks:
    """记录 schtasks 调用参数并返回预设退出码。"""

    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.calls: list[list[str]] = []

    def __call__(self, args, **kwargs):  # noqa: ANN001
        self.calls.append(list(args))
        return subprocess.CompletedProcess(
            args, self.returncode, self.stdout, self.stderr
        )


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return path


def _init_pair(remote: Path, tmp_path: Path) -> tuple[Path, Path]:
    """机器 A 先推初始提交，机器 B 再克隆，两边都带干净的 origin。"""
    machine_a = make_clone(remote, tmp_path / "machine-a", name="dev-a")
    seed_commit(
        machine_a,
        {
            "harness/rules/R001.md": "---\ntitle: 初始\n---\n初始规则\n",
            # 旧服务端夜间测试按基座期的自动合并策略运行；严格 manual 策略由 test_vault_chain_upgrade 覆盖
            ".teamharness/vault.yaml": "sync:\n  review_policy: auto\n",
        },
        message="init",
    )
    assert git_ops.push(machine_a, set_upstream=True)
    machine_b = make_clone(remote, tmp_path / "machine-b", name="dev-b")
    return machine_a, machine_b


def _register(account: str, root: Path) -> None:
    """登记账号并把 vault 目录指到 root（只写 profile，不拉仓库）。"""
    assert main(["login", account, "--local-root", str(root)]) == 0


# ---------------------------------------------------------------------------
# 纯逻辑
# ---------------------------------------------------------------------------


def test_validate_time_normalizes_and_rejects_bad() -> None:
    assert service.validate_time("3:5") == "03:05"
    assert service.validate_time(" 23:59 ") == "23:59"
    for bad in ("24:00", "03:60", "-1:00", "abc", "", "12"):
        with pytest.raises(ValueError):
            service.validate_time(bad)


def test_default_task_names() -> None:
    assert service.default_task_name(service.MODE_SYNC) == service.SYNC_TASK_NAME
    assert service.default_task_name(service.MODE_NIGHTLY) == service.NIGHTLY_TASK_NAME


def test_build_task_command_sync_includes_delay_and_args() -> None:
    argv = service.build_task_command(
        service.MODE_SYNC,
        account="alice",
        local_root="/tmp/vault",
        env_file="/tmp/env",
        python_exe="/venv/pythonw.exe",
    )

    assert argv[:4] == ["/venv/pythonw.exe", "-m", "server.vault.service", "run"]
    assert argv[argv.index("--mode") + 1] == "sync"
    assert argv[argv.index("--account") + 1] == "alice"
    assert argv[argv.index("--local-root") + 1] == "/tmp/vault"
    assert argv[argv.index("--delay") + 1] == str(service.DEFAULT_SYNC_DELAY_SECONDS)
    assert argv[argv.index("--env-file") + 1] == "/tmp/env"


def test_build_task_command_nightly_has_no_delay_by_default() -> None:
    argv = service.build_task_command(service.MODE_NIGHTLY, account="alice", python_exe="py.exe")

    assert argv[:4] == ["py.exe", "-m", "server.vault.service", "run"]
    assert argv[argv.index("--mode") + 1] == "nightly"
    assert "--delay" not in argv
    assert "--local-root" not in argv
    assert "--env-file" not in argv


def test_build_task_command_rejects_unknown_mode() -> None:
    with pytest.raises(ValueError):
        service.build_task_command("weekly")


def test_build_task_command_default_python_is_pythonw_on_windows() -> None:
    argv = service.build_task_command(service.MODE_SYNC, account="alice")

    if service.is_windows():
        # 同目录存在 pythonw.exe 时必须优先选它（无控制台窗口）
        sibling = Path(sys.executable).with_name("pythonw.exe")
        if sibling.is_file():
            assert Path(argv[0]).name.lower() == "pythonw.exe"
    else:
        assert argv[0] == sys.executable


def test_build_create_args_sync_and_nightly() -> None:
    command = ["py.exe", "-m", "server.vault.service", "run", "--mode", "sync"]

    sync_args = service.build_create_args(
        service.MODE_SYNC, task_name="T1", command=command
    )
    assert sync_args[:2] == ["/Create", "/TN"]
    assert sync_args[2] == "T1"
    assert "/TR" in sync_args
    tr = sync_args[sync_args.index("/TR") + 1]
    assert "server.vault.service" in tr
    assert sync_args[sync_args.index("/SC") + 1] == "ONLOGON"
    assert "/RL" in sync_args and "/F" in sync_args
    assert "/ST" not in sync_args

    nightly_args = service.build_create_args(
        service.MODE_NIGHTLY, task_name="T2", command=command, at="4:30"
    )
    assert nightly_args[nightly_args.index("/SC") + 1] == "DAILY"
    assert nightly_args[nightly_args.index("/ST") + 1] == "04:30"

    with pytest.raises(ValueError):
        service.build_create_args("weekly", task_name="T", command=command)


def test_build_create_args_rejects_bad_time_for_nightly() -> None:
    with pytest.raises(ValueError):
        service.build_create_args(
            service.MODE_NIGHTLY, task_name="T", command=["py.exe"], at="25:00"
        )


def test_apply_env_file_imports_without_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EXISTING_KEY", "keep")
    monkeypatch.delenv("NEW_QUOTED", raising=False)
    env_file = _write(
        tmp_path / "service.env",
        "# 注释\n\nEXISTING_KEY=replace\nNEW_QUOTED=\"hello world\"\nBARE = raw \nNO_EQUALS\n",
    )

    applied = service.apply_env_file(env_file)

    assert applied == 2
    assert service.os.environ["EXISTING_KEY"] == "keep"
    assert service.os.environ["NEW_QUOTED"] == "hello world"
    assert service.os.environ["BARE"] == "raw"


def test_apply_env_file_missing_raises(tmp_path: Path) -> None:
    with pytest.raises(service.ServiceError):
        service.apply_env_file(tmp_path / "nope.env")


# ---------------------------------------------------------------------------
# 计划任务（假 runner，不碰真实任务计划程序）
# ---------------------------------------------------------------------------


def _fake_windows(monkeypatch: pytest.MonkeyPatch, account: str = "alice") -> None:
    monkeypatch.setattr(service, "is_windows", lambda: True)
    monkeypatch.setattr(service, "get_active_account", lambda: account)


def test_install_sync_task_registers_onlogon(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_windows(monkeypatch)
    fake = _FakeSchtasks(returncode=0, stdout="SUCCESS")

    result = service.install_task(service.MODE_SYNC, runner=fake)

    assert result.ok is True
    assert result.task_name == service.SYNC_TASK_NAME
    assert result.detail["schedule"] == "ONLOGON"
    args = fake.calls[0]
    assert args[0] == "schtasks"
    assert "/Create" in args and "/TN" in args
    assert args[args.index("/TN") + 1] == service.SYNC_TASK_NAME
    assert args[args.index("/SC") + 1] == "ONLOGON"
    assert "--account" in result.detail["command"]
    assert "--delay" in result.detail["command"]


def test_install_nightly_task_registers_daily(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_windows(monkeypatch)
    fake = _FakeSchtasks()

    result = service.install_task(
        service.MODE_NIGHTLY, account="bob", at="4:05", task_name="CustomNight", runner=fake
    )

    assert result.ok is True
    assert result.task_name == "CustomNight"
    assert result.detail["schedule"] == "DAILY 04:05"
    args = fake.calls[0]
    assert args[args.index("/ST") + 1] == "04:05"
    assert result.detail["command"][result.detail["command"].index("--account") + 1] == "bob"
    assert "--delay" not in result.detail["command"]


def test_install_task_resolves_env_file_and_local_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """计划任务的工作目录不是 vault，相对路径要转成绝对路径；环境文件缺失要当场报错。"""
    _fake_windows(monkeypatch)
    monkeypatch.chdir(tmp_path)
    fake = _FakeSchtasks()

    missing = service.install_task(service.MODE_NIGHTLY, env_file="nope.env", runner=fake)
    assert missing.ok is False
    assert "环境文件不存在" in missing.message
    assert fake.calls == []

    env_file = _write(tmp_path / "llm.env", "LLM_MODEL=fake\n")
    vault_dir = tmp_path / "vault"
    vault_dir.mkdir()
    result = service.install_task(
        service.MODE_NIGHTLY,
        env_file=str(env_file),
        local_root="vault",
        runner=fake,
    )

    assert result.ok is True
    command = result.detail["command"]
    assert command[command.index("--env-file") + 1] == str(env_file.resolve())
    assert command[command.index("--local-root") + 1] == str(vault_dir.resolve())


def test_install_task_failure_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_windows(monkeypatch)

    failed = service.install_task(service.MODE_SYNC, runner=_FakeSchtasks(returncode=1, stderr="拒绝访问"))
    assert failed.ok is False
    assert "注册失败" in failed.message
    assert "拒绝访问" in failed.message

    bad_time = service.install_task(service.MODE_NIGHTLY, at="9pm", runner=_FakeSchtasks())
    assert bad_time.ok is False
    assert "HH:MM" in bad_time.message

    unknown = service.install_task("weekly", runner=_FakeSchtasks())
    assert unknown.ok is False
    assert "未知模式" in unknown.message


def test_install_task_without_account(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_windows(monkeypatch, account="")
    fake = _FakeSchtasks()

    result = service.install_task(service.MODE_SYNC, runner=fake)

    assert result.ok is False
    assert "尚未登录" in result.message
    assert fake.calls == []


def test_uninstall_and_query_task(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_windows(monkeypatch)

    fake_ok = _FakeSchtasks(returncode=0, stdout="OK")
    uninstalled = service.uninstall_task(service.MODE_NIGHTLY, runner=fake_ok)
    assert uninstalled.ok is True
    assert fake_ok.calls[0] == ["schtasks", "/Delete", "/TN", service.NIGHTLY_TASK_NAME, "/F"]

    fake_missing = _FakeSchtasks(returncode=1, stderr="ERROR: 系统找不到指定的任务")
    failed = service.uninstall_task(service.MODE_SYNC, runner=fake_missing)
    assert failed.ok is False
    assert "删除失败" in failed.message

    installed = service.query_task(service.MODE_SYNC, runner=_FakeSchtasks(returncode=0))
    assert installed.ok is True
    assert installed.detail["installed"] is True
    assert installed.message == "已注册"

    absent = service.query_task(service.MODE_SYNC, runner=_FakeSchtasks(returncode=1))
    assert absent.ok is False
    assert absent.detail["installed"] is False
    assert absent.message == "未注册"

    named = service.query_task(
        service.MODE_SYNC, task_name="MyTask", runner=_FakeSchtasks(returncode=0)
    )
    assert named.task_name == "MyTask"


def test_task_operations_refuse_non_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "is_windows", lambda: False)

    for result in (
        service.install_task(service.MODE_SYNC),
        service.uninstall_task(service.MODE_SYNC),
        service.query_task(service.MODE_SYNC),
    ):
        assert result.ok is False
        assert "Windows" in result.message


# ---------------------------------------------------------------------------
# run_once：参数校验、日志与最近运行结果
# ---------------------------------------------------------------------------


def test_run_once_rejects_unknown_mode(app_home: Path) -> None:
    result = service.run_once("weekly")

    assert result.ok is False
    assert "未知模式" in result.message
    assert service.last_run() is None
    assert not service.log_path().exists()


def test_run_once_missing_env_file_logs_failure(app_home: Path, tmp_path: Path) -> None:
    result = service.run_once(service.MODE_SYNC, env_file=str(tmp_path / "nope.env"))

    assert result.ok is False
    assert "环境文件不存在" in result.message
    saved = service.last_run()
    assert saved is not None and saved["ok"] is False and saved["mode"] == "sync"
    assert "[sync] ok=False" in service.log_path().read_text(encoding="utf-8")


def test_last_run_returns_none_when_corrupted(app_home: Path) -> None:
    target = service.last_run_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("{not json", encoding="utf-8")

    assert service.last_run() is None


def test_run_once_nightly_without_llm_records_note_and_logs(
    app_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无模型配置时夜间批照常完成（确定性预筛），并把原因记进结果。"""
    root = tmp_path / "local-vault"
    _write(root / "projects" / "demo" / "rules" / "R001.md", "---\ntitle: A\n---\n发布前跑全量回归\n")
    _write(root / "projects" / "demo" / "rules" / "R002.md", "---\ntitle: A\n---\n发布前跑全量回归\n")
    git_ops.init_repo(root)
    git_ops.ensure_identity(root)
    git_ops.commit_all(root, "init")
    _register("alice", root)
    monkeypatch.setattr(service, "try_build_llm", lambda: (None, "未配置 LLM_BASE_URL，本次只做确定性预筛"))

    first = service.run_once(service.MODE_NIGHTLY, use_llm=True)

    assert first.ok is True
    assert first.detail["llm_note"].startswith("未配置 LLM_BASE_URL")
    assert "跳过回推" in first.message
    assert (root / "projects" / "demo" / "rules" / "R003.md").is_file()
    saved = service.last_run()
    assert saved is not None and saved["ok"] is True and saved["mode"] == "nightly"

    # 同一天重跑：批次被复用，不重复合并，也不会崩
    second = service.run_once(service.MODE_NIGHTLY, use_llm=False)
    assert second.ok is True
    assert second.detail["batch"]["status"] == "reused"

    log_text = service.log_path().read_text(encoding="utf-8")
    assert "[nightly] ok=True" in log_text


def test_run_once_no_llm_skips_provider_lookup(
    app_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "local-vault"
    root.mkdir(parents=True)
    git_ops.init_repo(root)
    _register("alice", root)

    def _boom() -> tuple[object | None, str]:
        raise AssertionError("--no-llm 时不应该构造模型客户端")

    monkeypatch.setattr(service, "try_build_llm", _boom)
    result = service.run_once(service.MODE_NIGHTLY, use_llm=False)

    assert result.ok is True
    assert "llm_note" not in result.detail


# ---------------------------------------------------------------------------
# 真实 git：resolve_root / run_sync / run_nightly
# ---------------------------------------------------------------------------


def test_resolve_root_errors_and_success(app_home: Path, tmp_path: Path) -> None:
    with pytest.raises(service.ServiceError, match="尚未登录"):
        service.resolve_root()

    root = tmp_path / "v1"
    _register("alice", root)
    with pytest.raises(service.ServiceError, match="vault 目录不存在"):
        service.resolve_root()

    root.mkdir()
    assert service.resolve_root() == root
    assert service.resolve_root("alice") == root

    with pytest.raises(service.ServiceError, match="profile"):
        service.resolve_root("ghost")
    with pytest.raises(service.ServiceError, match="vault 目录不存在"):
        service.resolve_root("alice", str(tmp_path / "missing"))


@requires_git
def test_run_sync_commits_and_pushes_then_is_idempotent(
    remote_repo: Path, tmp_path: Path, app_home: Path
) -> None:
    machine_a, machine_b = _init_pair(remote_repo, tmp_path)
    _register("alice", machine_a)
    _write(machine_a / "projects" / "demo" / "gotchas" / "G001.md", "---\ntitle: 踩坑\n---\n旧接口参数顺序变了\n")
    changes.record_change(
        machine_a,
        targets=["projects/demo/gotchas/G001.md"],
        reason="记录接口变更踩坑",
        scenario="接口参数顺序调整后回归",
        action="create",
    )

    main_before = git_ops.rev_parse(remote_repo, "refs/heads/main")
    first = service.run_sync("alice")

    assert first.ok is True
    assert first.detail["sync"]["committed"] is True
    assert first.detail["sync"]["pushed"] is True
    assert first.detail["root"] == str(machine_a)
    req = first.detail["contribution"]["request_branch"]
    assert req.startswith("requests/")
    assert git_ops.rev_parse(remote_repo, "refs/heads/main") == main_before
    assert git_ops.rev_parse(remote_repo, f"refs/heads/{req}") == git_ops.head_sha(machine_a)

    # 服务端审查合并请求分支后，另一台机器拉取才能看到新写入的踩坑
    from server.vault import request_review

    review = request_review.review_requests(machine_b, remote="origin", policy="auto")
    assert review["merged"] == 1, json.dumps(review, ensure_ascii=False)
    assert (machine_b / "projects" / "demo" / "gotchas" / "G001.md").is_file()

    # 同一请求分支已包含本地提交时再跑一次：不应产生新提交或重复推送
    before = git_ops.head_sha(machine_a)
    second = service.run_sync("alice")
    assert second.ok is True
    assert second.detail["sync"]["committed"] is False
    assert second.detail["sync"]["pushed"] is False
    assert git_ops.head_sha(machine_a) == before


@requires_git
def test_run_sync_via_run_once_writes_logs(
    remote_repo: Path, tmp_path: Path, app_home: Path
) -> None:
    machine_a, _ = _init_pair(remote_repo, tmp_path)
    _register("alice", machine_a)

    result = service.run_once(service.MODE_SYNC)

    assert result.ok is True
    saved = service.last_run()
    assert saved is not None and saved["mode"] == "sync" and saved["ok"] is True
    assert saved["at"]
    assert "[sync] ok=True" in service.log_path().read_text(encoding="utf-8")


@requires_git
def test_run_sync_auto_harvests_noted_skill_before_commit(
    remote_repo: Path, tmp_path: Path, app_home: Path
) -> None:
    from server.vault import failures, skills

    machine_a, _ = _init_pair(remote_repo, tmp_path)
    _register("alice", machine_a)
    skill_source = machine_a / "harness" / "skills" / "demo" / "SKILL.md"
    _write(skill_source, "---\nname: demo\n---\n旧内容\n")
    target = tmp_path / "tool-skills"
    skills.install_skill(machine_a, "demo", target)
    _write(target / "demo" / "SKILL.md", "---\nname: demo\n---\n自动回传的新内容\n")
    skills.write_skill_note(
        machine_a, "demo", reason="模型修正技能", scenario="同步前自动收集",
        source_tool="tool-skills", targets=[str(target)],
    )

    result = service.run_sync("alice")

    assert result.ok is True, result.message
    assert [item["name"] for item in result.detail["skill_harvest"]["imported"]] == ["demo"]
    assert "自动回传的新内容" in skill_source.read_text(encoding="utf-8")
    assert changes.list_changes(machine_a, target="harness/skills/demo/SKILL.md")["total"] == 1
    assert failures.list_failures(machine_a)["total"] == 0
    assert "pending_skill_changes" not in result.detail or result.detail["pending_skill_changes"]["count"] == 0


@requires_git
def test_run_sync_records_missing_note_failure_and_closes_after_note(
    remote_repo: Path, tmp_path: Path, app_home: Path
) -> None:
    from server.vault import failures, skills

    machine_a, _ = _init_pair(remote_repo, tmp_path)
    _register("alice", machine_a)
    skill_source = machine_a / "harness" / "skills" / "demo" / "SKILL.md"
    _write(skill_source, "---\nname: demo\n---\n旧内容\n")
    target = tmp_path / "tool-skills"
    skills.install_skill(machine_a, "demo", target)
    _write(target / "demo" / "SKILL.md", "---\nname: demo\n---\n待补便签的新内容\n")

    first = service.run_sync("alice")

    assert first.ok is True, first.message
    assert first.detail["skill_harvest"]["missing_records"][0]["name"] == "demo"
    assert "旧内容" in skill_source.read_text(encoding="utf-8")
    open_failures = failures.list_failures(machine_a, source="skills")["items"]
    assert [item["error_code"] for item in open_failures] == ["skill_missing_change_note"]
    assert open_failures[0]["action_key"].startswith("skill_missing_note:")
    assert open_failures[0]["action_key"].endswith(":demo")

    skills.write_skill_note(
        machine_a, "demo", reason="补写技能变更原因", scenario="上次同步缺便签后补记",
        source_tool="tool-skills", targets=[str(target)],
    )
    second = service.run_sync("alice")

    assert second.ok is True, second.message
    assert [item["name"] for item in second.detail["skill_harvest"]["imported"]] == ["demo"]
    assert "待补便签的新内容" in skill_source.read_text(encoding="utf-8")
    assert failures.list_failures(machine_a, source="skills")["total"] == 0


def test_run_sync_without_login_returns_failure(app_home: Path) -> None:
    result = service.run_sync()

    assert result.ok is False
    assert "尚未登录" in result.message
    assert result.detail == {}


@requires_git
def test_run_sync_without_remote_reports_reason(app_home: Path, vault_root: Path) -> None:
    assert main(["login", "alice", "--local-root", str(vault_root)]) == 0
    assert main(["bootstrap", "--account", "alice", "--local-root", str(vault_root), "--skip-materialize"]) == 0

    result = service.run_sync("alice")

    assert result.ok is False
    assert "没有配置远端" in result.message
    assert result.detail["root"] == str(vault_root)


@requires_git
def test_run_sync_unreachable_remote_is_failure(
    remote_repo: Path, tmp_path: Path, app_home: Path
) -> None:
    machine_a, _ = _init_pair(remote_repo, tmp_path)
    _register("alice", machine_a)
    git_ops.run_git(["remote", "set-url", "origin", str(tmp_path / "ghost.git")], cwd=machine_a)

    result = service.run_sync("alice")

    assert result.ok is False
    assert "fetch 失败" in result.message


@requires_git
def test_run_nightly_full_cycle_merges_and_reaches_other_machine(
    remote_repo: Path, tmp_path: Path, app_home: Path
) -> None:
    """夜间批：拉取 → 模型合并 → 落盘合入 → 回推 → 另一台机器能拉到产物。"""
    machine_a, machine_b = _init_pair(remote_repo, tmp_path)
    _register("alice", machine_a)
    _write(
        machine_a / "projects" / "demo" / "rules" / "R010.md",
        "---\ntitle: 连接池\n---\n数据库连接池必须在事务结束后立即归还连接\n",
    )
    _write(
        machine_a / "projects" / "demo" / "rules" / "R011.md",
        "---\ntitle: 连接池\n---\n数据库连接池要在事务结束后立刻归还，不能拖到请求结束\n",
    )
    llm = _FakeLLM(
        {
            "decision": "merge",
            "confidence": 0.92,
            "verdict": "same",
            "retest": "pass",
            "reason": "同一条经验的不同表述",
            "merged_content": "# 连接池归还时机\n\n事务结束后立即归还连接，不得延迟到请求结束。\n",
        }
    )

    first = service.run_nightly("alice", llm=llm)

    assert first.ok is True, first.message
    assert first.mode == "nightly"
    assert first.detail["pull"]["ok"] is True
    assert first.detail["batch"]["status"] == "success"
    assert first.detail["batch"]["stats"]["model_calls"] == 1
    assert first.detail["batch"]["stats"]["auto_merged"] == 1
    assert first.detail["adopt"]["ok"] is True
    assert first.detail["push"]["ok"] is True
    assert first.detail["push"]["pushed"] is True
    assert "回推成功" in first.message
    assert llm.calls == 1

    # 本机：旧的两条被合并成新条目，清单已落盘
    rules_dir = machine_a / "projects" / "demo" / "rules"
    assert (rules_dir / "R012.md").is_file()
    assert not (rules_dir / "R010.md").exists()
    assert (machine_a / "distilled" / "manifest.json").is_file()

    # 另一台机器拉一次同步，就能拿到合入结果与清单
    pulled = service.run_sync("alice", str(machine_b))
    assert pulled.ok is True
    assert (machine_b / "distilled" / "manifest.json").is_file()
    assert (machine_b / "projects" / "demo" / "rules" / "R012.md").is_file()

    # 次日同状态再跑一轮：没有新配对，也应正常完成并回推成功
    second = service.run_nightly("alice", llm=llm)
    assert second.ok is True, second.message
    assert second.detail["batch"]["stats"]["pairs_found"] == 0
    assert "回推成功" in second.message


@requires_git
def test_run_nightly_without_remote_analyzes_and_skips_push(
    app_home: Path, vault_root: Path
) -> None:
    assert main(["login", "alice", "--local-root", str(vault_root)]) == 0
    assert main(["bootstrap", "--account", "alice", "--local-root", str(vault_root), "--skip-materialize"]) == 0
    same = "---\ntitle: 发布前跑全量\n---\n发布前必须跑一遍全量回归\n"
    _write(vault_root / "projects" / "demo" / "rules" / "R001.md", same)
    _write(vault_root / "projects" / "demo" / "rules" / "R002.md", same)

    result = service.run_nightly("alice", llm=None)

    assert result.ok is True, result.message
    assert "跳过回推" in result.message
    assert result.detail["adopt"]["ok"] is True
    assert (vault_root / "projects" / "demo" / "rules" / "R003.md").is_file()


@requires_git
def test_run_nightly_reports_pull_failure(
    remote_repo: Path, tmp_path: Path, app_home: Path
) -> None:
    machine_a, _ = _init_pair(remote_repo, tmp_path)
    _register("alice", machine_a)
    git_ops.run_git(["remote", "set-url", "origin", str(tmp_path / "ghost.git")], cwd=machine_a)

    result = service.run_nightly("alice", llm=None)

    assert result.ok is False
    assert result.message.startswith("拉取失败")
    assert "pull" in result.detail
    assert "batch" not in result.detail


def test_run_nightly_without_login_returns_failure(app_home: Path) -> None:
    result = service.run_nightly()

    assert result.ok is False
    assert "尚未登录" in result.message


@requires_git
def test_run_nightly_failed_batch_returns_clear_error(
    remote_repo: Path, tmp_path: Path, app_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine_a, _ = _init_pair(remote_repo, tmp_path)
    _register("alice", machine_a)

    def _explode(*args, **kwargs):  # noqa: ANN002, ANN003
        raise RuntimeError("模型全挂了")

    monkeypatch.setattr(service, "run_batch", _explode)
    result = service.run_nightly("alice", llm=None)

    assert result.ok is False
    assert "夜间批失败" in result.message
    assert "模型全挂了" in result.message


@requires_git
def test_run_nightly_reports_corrupted_manifest(
    remote_repo: Path, tmp_path: Path, app_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """清单损坏要明确报错，而不是静默当成无事可做。"""
    machine_a, _ = _init_pair(remote_repo, tmp_path)
    _register("alice", machine_a)
    _write(machine_a / "distilled" / "manifest.json", "{broken")

    class _DummyBatch:
        def to_report(self) -> dict[str, Any]:
            return {"status": "success"}

    monkeypatch.setattr(service, "run_batch", lambda *a, **k: _DummyBatch())
    result = service.run_nightly("alice", llm=None)

    assert result.ok is False
    assert "清单损坏" in result.message


# ---------------------------------------------------------------------------
# CLI：harness service ...
# ---------------------------------------------------------------------------


@requires_git
def test_cli_service_run_json_ok_and_failure(
    remote_repo: Path,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    machine_a, _ = _init_pair(remote_repo, tmp_path)
    _register("alice", machine_a)
    _write(machine_a / "projects" / "demo" / "rules" / "R020.md", "---\ntitle: 新规则\n---\n提交前跑 lint\n")
    capsys.readouterr()

    code = main(["service", "run", "--mode", "sync", "--account", "alice", "--local-root", str(machine_a), "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert code == 0
    assert payload["ok"] is True
    assert payload["mode"] == "sync"
    assert payload["detail"]["sync"]["pushed"] is True

    # 失败路径：未登录 → 退出码 1，文本输出给出原因
    capsys.readouterr()
    monkeypatch.setenv("HARNESS_HOME", str(tmp_path / "other-home"))
    code = main(["service", "run", "--mode", "sync"])
    output = capsys.readouterr().out
    assert code == 1
    assert "尚未登录" in output


def test_cli_service_run_nightly_missing_vault_dir(
    app_home: Path, vault_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _register("alice", vault_root)
    capsys.readouterr()

    code = main(["service", "run", "--mode", "nightly", "--account", "alice", "--no-llm"])

    output = capsys.readouterr().out
    assert code == 1
    assert "vault 目录不存在" in output


def test_cli_service_install_uninstall_with_fake_schtasks(
    app_home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_windows(monkeypatch)
    fake = _FakeSchtasks(returncode=0, stdout="SUCCESS")
    monkeypatch.setattr(service, "_run_schtasks", lambda args, runner=None: fake(args))
    capsys.readouterr()

    code = main(["service", "install", "--mode", "nightly", "--account", "alice", "--at", "4:30", "--name", "TmpTask"])
    output = capsys.readouterr().out
    assert code == 0
    assert "已注册计划任务：TmpTask" in output
    assert "DAILY 04:30" in output
    assert fake.calls[0][fake.calls[0].index("/ST") + 1] == "04:30"

    code = main(["service", "install", "--mode", "sync", "--account", "alice", "--name", "TmpSync"])
    capsys.readouterr()
    assert code == 0
    assert fake.calls[1][fake.calls[1].index("/SC") + 1] == "ONLOGON"

    code = main(["service", "uninstall", "--mode", "nightly", "--name", "TmpTask"])
    output = capsys.readouterr().out
    assert code == 0
    assert "已删除计划任务：TmpTask" in output
    assert fake.calls[2][fake.calls[2].index("/TN") + 1] == "TmpTask"

    # 失败时退出码 1，原因打印到 stderr
    fake.returncode = 1
    fake.stderr = "ERROR: Access is denied"
    code = main(["service", "uninstall", "--mode", "sync", "--name", "TmpSync"])
    err = capsys.readouterr().err
    assert code == 1
    assert "删除失败" in err


def test_cli_service_status_text_and_json(
    app_home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def _query(mode, **kwargs):  # noqa: ANN001, ANN003
        installed = mode == service.MODE_SYNC
        return service.TaskResult(
            ok=installed,
            action="query",
            task_name=service.default_task_name(mode),
            message="已注册" if installed else "未注册",
            detail={"installed": installed},
        )

    monkeypatch.setattr(service, "query_task", _query)
    monkeypatch.setattr(service, "is_windows", lambda: True)
    service._save_last_run(
        service.ServiceResult(ok=True, mode=service.MODE_NIGHTLY, message="夜间批完成")
    )
    capsys.readouterr()

    code = main(["service", "status"])
    output = capsys.readouterr().out
    assert code == 0
    assert "任务 HarnessVaultSync：已注册" in output
    assert "任务 HarnessVaultNightly：未注册" in output
    assert "上次后台运行" in output
    assert "夜间批完成" in output

    code = main(["service", "status", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["windows"] is True
    assert payload["tasks"]["sync"]["ok"] is True
    assert payload["tasks"]["nightly"]["ok"] is False
    assert payload["last_run"]["mode"] == "nightly"


def test_cli_service_status_without_runs(
    app_home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(service, "is_windows", lambda: False)
    monkeypatch.setattr(
        service,
        "query_task",
        lambda mode, **kwargs: service.TaskResult(
            ok=False, action="query", task_name=service.default_task_name(mode), message="仅支持 Windows"
        ),
    )
    capsys.readouterr()

    code = main(["service", "status"])
    output = capsys.readouterr().out

    assert code == 0
    assert "仅支持 Windows" in output
    assert "尚无后台运行记录" in output


def test_service_main_delegates_to_cli(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[list[str]] = []

    def _fake_cli(argv=None):  # noqa: ANN001
        seen.append(list(argv))
        return 7

    monkeypatch.setattr("server.vault.cli.main", _fake_cli)
    assert service.main(["run", "--mode", "sync", "--json"]) == 7
    assert seen == [["service", "run", "--mode", "sync", "--json"]]

    # `python -m server.vault.service status`：sys.argv[0] 是模块路径，其后才是参数
    monkeypatch.setattr(sys, "argv", ["server/vault/service.py", "status"])
    assert service.main() == 7
    assert seen[-1] == ["service", "status"]


def test_ensure_std_streams_handles_pythonw(monkeypatch: pytest.MonkeyPatch) -> None:
    """pythonw 下 stdout/stderr 为 None，入口要先兜底成 devnull 再配置编码。"""
    from server.vault import cli

    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    cli._ensure_std_streams()
    cli._ensure_utf8_stdout()

    assert sys.stdout is not None and sys.stderr is not None
    print("后台任务也能安全输出")
    assert sys.stdout.reconfigure is not None


@requires_git
def test_run_sync_persists_traceback_when_stage_raises(
    remote_repo: Path, tmp_path: Path, app_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from server.vault import failures, pipeline

    machine_a, _ = _init_pair(remote_repo, tmp_path)
    _register("alice", machine_a)

    def _boom(*args, **kwargs):
        raise RuntimeError("stage boom")

    monkeypatch.setattr(pipeline, "run_stage", _boom)
    result = service.run_sync("alice")

    assert result.ok is False and "stage boom" in result.message
    assert "RuntimeError: stage boom" in result.detail["traceback"]
    items = failures.list_failures(machine_a, source="service")["items"]
    assert items and "RuntimeError: stage boom" in items[0]["details"]["traceback"]


@requires_git
def test_run_sync_records_missing_change_record_without_crashing(
    remote_repo: Path, tmp_path: Path, app_home: Path
) -> None:
    from server.vault import failures

    machine_a, _ = _init_pair(remote_repo, tmp_path)
    _register("alice", machine_a)
    _write(machine_a / "harness" / "rules" / "R001.md", "# 改了但没有记录原因和场景\n")

    result = service.run_sync("alice")

    assert "AttributeError" not in result.message
    items = failures.list_failures(machine_a, source="changes")["items"]
    assert [item["action_key"] for item in items] == ["missing_record:harness/rules/R001.md"]
    assert items[0]["error_code"] == "missing_change_record"


def test_refresh_skill_versions_failure_is_resolved_after_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app_home: Path
) -> None:
    from server.vault import failures

    root = tmp_path / "vault"
    root.mkdir()

    def _boom(_root):
        raise RuntimeError("版本扫描失败")

    monkeypatch.setattr(service.skill_versions, "refresh_version_cache", _boom)
    first = service._refresh_skill_versions(root)
    assert first["ok"] is False
    items = failures.list_failures(root, source="skills")["items"]
    assert [item["action_key"] for item in items] == ["skill_version_scan"]

    monkeypatch.setattr(service.skill_versions, "refresh_version_cache", lambda root: {})
    monkeypatch.setattr(service.skill_versions, "version_summary", lambda report: {"skills": []})
    second = service._refresh_skill_versions(root)
    assert second["ok"] is True
    assert failures.list_failures(root, source="skills")["total"] == 0