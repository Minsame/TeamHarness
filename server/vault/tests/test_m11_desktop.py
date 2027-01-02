"""M11 轻量桌面程序（控制器 / 打包入口 / 最小 GUI 冒烟）测试。

覆盖：
- 客户端 / 服务端配置读写与非法配置；
- 客户端禁止模型配置、服务端模型 env 读写（含保留已有密钥）；
- 计划任务安装 / 卸载按模式差异；
- frozen 计划任务命令与 `--run-service` / `--headless-status` 入口；
- 本地裸仓库上的真实 bootstrap → 写入资产 → sync ×2 → materialize ×2 链路；
- 冲突留档、日志、状态快照；
- tkinter GUI 最小构造（有显示时）：返回入口、标签分区、客户端无模型页。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from server.vault import contribution, desktop, desktop_config_ui, platform_tokens, service
from server.vault.assets import add_asset
from server.vault.layout import CURATION_SKILL_RELPATH
from server.vault.materialize import ACTION_COPIED, ACTION_SKIPPED, TARGET_SUBDIR
from server.vault.tests.conftest import make_clone, seed_commit


class _FakeSchtasks:
    def __init__(self, returncode: int = 0) -> None:
        self.returncode = returncode
        self.calls: list[list[str]] = []

    def __call__(self, args, **kwargs) -> Any:  # noqa: ANN001
        self.calls.append(list(args))
        return subprocess.CompletedProcess(args, self.returncode, "", "")


def _client_config(**overrides: Any) -> desktop.DesktopConfig:
    values: dict[str, Any] = {
        "mode": "client",
        "account": "alice",
        "vault_url": "git@example.com:vault.git",
        "local_root": str(Path("C:/vault/alice").resolve()),
        "remote": "origin",
        "sync_enabled": True,
        "nightly_enabled": True,
        "nightly_at": "04:00",
        "env_file": "C:/secret/llm.env",
        "softwares": ["trae"],
    }
    values.update(overrides)
    return desktop.DesktopConfig(**values)


def _server_config(**overrides: Any) -> desktop.DesktopConfig:
    values: dict[str, Any] = {
        "mode": "server",
        "account": "alice",
        "vault_url": "git@example.com:vault.git",
        "local_root": str(Path("C:/vault/alice").resolve()),
        "remote": "origin",
        "sync_enabled": True,
        "nightly_enabled": True,
        "nightly_at": "4:05",
        "env_file": "",
        "softwares": [],
    }
    values.update(overrides)
    return desktop.DesktopConfig(**values)


@pytest.fixture
def isolated_platform_env() -> Any:
    """隔离测试期间修改的进程令牌环境变量。"""
    saved = {key: os.environ.get(key) for key in platform_tokens.PLATFORM_TOKEN_KEYS}
    for key in platform_tokens.PLATFORM_TOKEN_KEYS:
        os.environ.pop(key, None)
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


# ---------------------------------------------------------------------------
# 配置读写
# ---------------------------------------------------------------------------


def test_desktop_config_roundtrip_and_client_strips_model_fields(app_home: Path) -> None:
    assert desktop.load_config() is None

    saved = desktop.save_config(_client_config())
    assert saved.mode == "client"
    assert saved.nightly_enabled is False
    assert saved.nightly_at == ""
    assert saved.env_file == ""
    assert saved.onboarding_completed is False
    raw = desktop.config_path().read_text(encoding="utf-8")
    assert "env_file" not in raw and "nightly_at" not in raw and "LLM_" not in raw

    loaded = desktop.load_config()
    assert loaded is not None
    assert loaded.account == "alice"
    assert loaded.vault_url == "git@example.com:vault.git"
    assert loaded.softwares == ["trae"]
    assert loaded.sync_enabled is True
    assert desktop.read_model_config(loaded) == {
        "LLM_PROVIDER": "",
        "LLM_BASE_URL": "",
        "LLM_API_KEY": "",
        "LLM_MODEL": "",
    }

    server = desktop.save_config(_server_config(onboarding_completed=True))
    assert server.mode == "server"
    assert server.nightly_at == "04:05"
    assert server.onboarding_completed is True
    assert Path(server.env_file) == desktop.default_env_file()
    loaded_server = desktop.load_config()
    assert loaded_server is not None
    assert loaded_server.nightly_enabled is True
    assert loaded_server.nightly_at == "04:05"
    assert loaded_server.env_file == str(desktop.default_env_file())
    assert loaded_server.onboarding_completed is True

    path = desktop.config_path()
    path.write_text(
        "mode: client\naccount: legacy\nvault_url: ''\nlocal_root: ''\n",
        encoding="utf-8",
    )
    legacy = desktop.load_config()
    assert legacy is not None
    assert legacy.account == "legacy"
    assert legacy.onboarding_completed is False


def test_desktop_config_validation_and_corruption(app_home: Path) -> None:
    for bad in (
        _client_config(mode=""),
        _client_config(mode="proxy"),
        _client_config(account="  "),
        _server_config(nightly_at="25:00"),
        _server_config(nightly_at="bad"),
    ):
        with pytest.raises(desktop.DesktopError):
            desktop.save_config(bad)

    path = desktop.config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("- not-a-dict\n", encoding="utf-8")
    with pytest.raises(desktop.DesktopError, match="格式不正确"):
        desktop.load_config()
    path.write_text("mode: strange\naccount: alice\n", encoding="utf-8")
    with pytest.raises(desktop.DesktopError, match="合法 mode"):
        desktop.load_config()
    path.write_text("mode: server\naccount: alice\nnightly_at: 99:99\n", encoding="utf-8")
    with pytest.raises(desktop.DesktopError, match="不合法"):
        desktop.load_config()
    path.write_text("mode: [broken\n", encoding="utf-8")
    with pytest.raises(desktop.DesktopError, match="读取失败"):
        desktop.load_config()


# ---------------------------------------------------------------------------
# 模型配置
# ---------------------------------------------------------------------------


def test_desktop_model_config_only_in_server_mode(app_home: Path, tmp_path: Path) -> None:
    client = desktop.save_config(_client_config())
    with pytest.raises(desktop.DesktopError, match="客户端模式不配置模型"):
        desktop.save_model_config(client, base_url="https://x", api_key="k", model="m")
    with pytest.raises(desktop.DesktopError, match="客户端模式不提供夜间整理"):
        desktop.nightly_now(client)

    env_file = tmp_path / "llm.env"
    server = desktop.save_config(_server_config(env_file=str(env_file)))
    target = desktop.save_model_config(
        server,
        provider="openai",
        base_url="https://api.example.com/v1",
        api_key="sk-secret",
        model="gpt-4o-mini",
    )
    assert target == env_file
    values = desktop.read_model_config(server)
    assert values == {
        "LLM_PROVIDER": "openai",
        "LLM_BASE_URL": "https://api.example.com/v1",
        "LLM_API_KEY": "sk-secret",
        "LLM_MODEL": "gpt-4o-mini",
    }

    # 第二次留空 api_key 沿用已有密钥，provider 支持 anthropic
    desktop.save_model_config(
        server,
        provider="Anthropic",
        base_url="https://api.anthropic.com",
        api_key="",
        model="claude-sonnet-4",
    )
    values2 = desktop.read_model_config(server)
    assert values2["LLM_PROVIDER"] == "anthropic"
    assert values2["LLM_API_KEY"] == "sk-secret"
    assert values2["LLM_MODEL"] == "claude-sonnet-4"
    assert "sk-secret" in env_file.read_text(encoding="utf-8")

    # 异常：非法 provider / 缺 base_url / 缺 model / 首次缺 key
    with pytest.raises(desktop.DesktopError, match="未知模型提供方"):
        desktop.save_model_config(server, provider="gemini", base_url="x", api_key="k", model="m")
    with pytest.raises(desktop.DesktopError, match="LLM_BASE_URL"):
        desktop.save_model_config(server, base_url="", api_key="k", model="m")
    with pytest.raises(desktop.DesktopError, match="LLM_MODEL"):
        desktop.save_model_config(server, base_url="x", api_key="k", model="")
    fresh_env = tmp_path / "fresh.env"
    fresh = desktop.save_config(_server_config(env_file=str(fresh_env)))
    with pytest.raises(desktop.DesktopError, match="LLM_API_KEY"):
        desktop.save_model_config(fresh, base_url="x", api_key="", model="m")
    assert not fresh_env.exists()


class _FakeModelProvider:
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs

    def chat(self, messages: list[dict[str, str]], **kwargs: Any) -> dict[str, Any]:
        return {"model": self.kwargs["model"]}


def test_platform_tokens_roundtrip_apply_and_clear(
    app_home: Path, isolated_platform_env: Any
) -> None:
    assert platform_tokens.read_platform_tokens() == {"GITEE_TOKEN": "", "GITHUB_TOKEN": ""}
    assert platform_tokens.save_platform_tokens(gitee_token="") is None
    target = platform_tokens.save_platform_tokens(gitee_token=" gitee-secret ")
    assert target == platform_tokens.platform_env_file()
    assert platform_tokens.read_platform_tokens() == {
        "GITEE_TOKEN": "gitee-secret",
        "GITHUB_TOKEN": "",
    }
    assert os.environ["GITEE_TOKEN"] == "gitee-secret"
    assert "GITEE_TOKEN=gitee-secret" in target.read_text(encoding="utf-8")

    desktop.save_config(_client_config())
    config_text = desktop.config_path().read_text(encoding="utf-8")
    assert "gitee-secret" not in config_text
    assert "GITHUB_TOKEN" not in config_text

    # 留空沿用已有，新增 GitHub 令牌
    platform_tokens.save_platform_tokens(gitee_token="", github_token="gh-secret")
    assert platform_tokens.read_platform_tokens() == {
        "GITEE_TOKEN": "gitee-secret",
        "GITHUB_TOKEN": "gh-secret",
    }
    assert os.environ["GITHUB_TOKEN"] == "gh-secret"

    # 覆盖 Gitee，GitHub 留空保留
    platform_tokens.save_platform_tokens(gitee_token="new-gitee", github_token="")
    assert platform_tokens.read_platform_tokens() == {
        "GITEE_TOKEN": "new-gitee",
        "GITHUB_TOKEN": "gh-secret",
    }
    assert os.environ["GITEE_TOKEN"] == "new-gitee"

    with pytest.raises(desktop.DesktopError, match="空白或控制字符"):
        platform_tokens.save_platform_tokens(gitee_token="bad\ntoken")

    assert platform_tokens.clear_platform_tokens() is True
    assert not platform_tokens.platform_env_file().exists()
    assert "GITEE_TOKEN" not in os.environ
    assert "GITHUB_TOKEN" not in os.environ
    assert platform_tokens.clear_platform_tokens() is False


def test_invalid_token_does_not_save_desktop_config(
    app_home: Path, isolated_platform_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from server.vault import desktop_ui

    class _Var:
        def __init__(self, value: str = "") -> None:
            self.value = value

        def get(self) -> str:
            return self.value

    app = object.__new__(desktop_ui.DesktopApp)
    app.mode = desktop.MODE_CLIENT
    app.config = desktop.DesktopConfig(
        account="alice", mode=desktop.MODE_CLIENT, vault_url="https://example.com/old.git"
    )
    app.account_var = _Var("alice")
    app.vault_url_var = _Var("https://example.com/new.git")
    app.local_root_var = _Var("")
    app.remote_var = _Var("origin")
    app.softwares_var = _Var("")
    app.contribution_mode_var = _Var(contribution.MODE_DIRECT)
    app.fork_url_var = _Var("")
    app.contributor_account_var = _Var("")
    app.gitee_token_var = _Var("bad token")
    app.github_token_var = _Var("")
    messages: list[str] = []
    errors: list[tuple[str, str]] = []
    app._set_form_message = lambda text, **kwargs: messages.append(text)
    app._append_result = lambda text: messages.append(text)
    monkeypatch.setattr(
        desktop_ui.messagebox,
        "showerror",
        lambda title, text: errors.append((title, text)),
    )
    assert desktop_ui.DesktopApp._save_config_internal(app) is None
    assert desktop.load_config() is None
    assert app.config.vault_url == "https://example.com/old.git"
    assert not platform_tokens.platform_env_file().exists()
    assert messages and "配置保存失败" in messages[0]
    assert errors and "不能包含空白或控制字符" in errors[0][1]


def test_refresh_token_status_reports_read_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Var:
        def __init__(self) -> None:
            self.value = ""

        def set(self, value: str) -> None:
            self.value = value

        def get(self) -> str:
            return self.value

    var = _Var()
    app = type("_App", (), {"token_status_var": var})()
    monkeypatch.setattr(
        platform_tokens,
        "read_platform_tokens",
        lambda: (_ for _ in ()).throw(desktop.DesktopError("平台令牌读取失败：denied")),
    )
    desktop_config_ui._refresh_token_status(app)
    assert var.value == "平台令牌读取失败：denied"


def test_token_write_failure_reports_partial_save(
    app_home: Path, isolated_platform_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from server.vault import desktop_ui

    class _Var:
        def __init__(self, value: str = "") -> None:
            self.value = value

        def get(self) -> str:
            return self.value

    target = platform_tokens.platform_env_file()
    target.mkdir(parents=True, exist_ok=True)
    app = object.__new__(desktop_ui.DesktopApp)
    app.mode = desktop.MODE_CLIENT
    app.config = desktop.DesktopConfig(account="alice", mode=desktop.MODE_CLIENT)
    app.account_var = _Var("alice")
    app.vault_url_var = _Var("https://example.com/new.git")
    app.local_root_var = _Var("")
    app.remote_var = _Var("origin")
    app.softwares_var = _Var("")
    app.contribution_mode_var = _Var(contribution.MODE_DIRECT)
    app.fork_url_var = _Var("")
    app.contributor_account_var = _Var("")
    app.gitee_token_var = _Var("valid-token")
    app.github_token_var = _Var("")
    messages: list[str] = []
    errors: list[tuple[str, str]] = []
    app._set_form_message = lambda text, **kwargs: messages.append(text)
    app._append_result = lambda text: messages.append(text)
    monkeypatch.setattr(
        desktop_ui.messagebox,
        "showerror",
        lambda title, text: errors.append((title, text)),
    )
    monkeypatch.setattr(
        platform_tokens, "read_platform_tokens", lambda: {"GITEE_TOKEN": "", "GITHUB_TOKEN": ""}
    )
    saved = desktop_ui.DesktopApp._save_config_internal(app)
    assert saved is not None
    loaded = desktop.load_config()
    assert loaded is not None and loaded.vault_url == "https://example.com/new.git"
    assert app.config.vault_url == "https://example.com/new.git"
    assert messages and "配置已保存" in messages[0] and "平台令牌保存失败" in messages[0]
    assert errors and errors[0][0] == "平台令牌错误" and "平台令牌写入失败" in errors[0][1]


def test_platform_env_bom_and_unreadable_file_errors(
    app_home: Path, isolated_platform_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = platform_tokens.platform_env_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"\xef\xbb\xbfGITEE_TOKEN=bom-token\n")
    assert platform_tokens.read_platform_tokens()["GITEE_TOKEN"] == "bom-token"
    os.environ.pop("GITEE_TOKEN", None)
    assert service.apply_env_file(target) == 1
    assert os.environ["GITEE_TOKEN"] == "bom-token"
    original_read_text = Path.read_text

    def broken_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        if self == target:
            raise PermissionError("denied")
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", broken_read_text)
    with pytest.raises(service.ServiceError, match="环境文件读取失败"):
        service.apply_env_file(target)
    with pytest.raises(desktop.DesktopError, match="平台令牌读取失败"):
        platform_tokens.read_platform_tokens()


def test_service_run_once_applies_platform_env(
    app_home: Path, isolated_platform_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    platform_tokens.save_platform_tokens(gitee_token="env-token")
    os.environ["GITEE_TOKEN"] = "old-token"
    captured: dict[str, str] = {}

    def fake_run_sync(*args: Any, **kwargs: Any) -> service.ServiceResult:
        captured["token"] = os.environ.get("GITEE_TOKEN", "")
        return service.ServiceResult(ok=True, mode=service.MODE_SYNC, message="ok")

    monkeypatch.setattr(service, "run_sync", fake_run_sync)
    result = service.run_once(service.MODE_SYNC)
    assert result.ok is True
    assert captured["token"] == "env-token"


class _FailingModelProvider:
    def __init__(self, **kwargs: Any) -> None:
        pass

    def chat(self, messages: list[dict[str, str]], **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("boom")


def test_model_preset_and_connection(app_home: Path, tmp_path: Path) -> None:
    assert desktop.model_preset("anthropic")["provider"] == "anthropic"
    assert desktop.model_preset("unknown")["provider"] == "openai"

    server = desktop.save_config(_server_config(env_file=str(tmp_path / "llm.env")))
    with pytest.raises(desktop.DesktopError, match="接口地址"):
        desktop.test_model_connection(
            server, provider="openai", base_url="", api_key="k", model="m",
            provider_factory=lambda **kw: _FakeModelProvider(**kw),
        )
    with pytest.raises(desktop.DesktopError, match="模型名"):
        desktop.test_model_connection(
            server, provider="openai", base_url="https://x", api_key="k", model="",
            provider_factory=lambda **kw: _FakeModelProvider(**kw),
        )

    ok_result = desktop.test_model_connection(
        server,
        provider="openai",
        base_url="https://x",
        api_key="k",
        model="m",
        provider_factory=lambda **kw: _FakeModelProvider(**kw),
    )
    assert ok_result["ok"] is True and "m" in ok_result["message"]

    fail_result = desktop.test_model_connection(
        server,
        provider="openai",
        base_url="https://x",
        api_key="k",
        model="m",
        provider_factory=lambda **kw: _FailingModelProvider(),
    )
    assert fail_result["ok"] is False and "boom" in fail_result["message"]

    client = desktop.save_config(_client_config())
    with pytest.raises(desktop.DesktopError, match="客户端模式"):
        desktop.test_model_connection(
            client, provider="openai", base_url="https://x", api_key="k", model="m",
            provider_factory=lambda **kw: _FakeModelProvider(**kw),
        )


def test_readiness_checks_point_to_next_action(
    app_home: Path, vault_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(desktop, "detect_softwares", lambda: [])
    monkeypatch.setattr(
        desktop.service,
        "query_task",
        lambda mode, **kwargs: type(
            "FakeTask", (), {"to_dict": lambda self: {"ok": True, "message": "已注册"}}
        )(),
    )

    client = desktop.save_config(_client_config(local_root=str(vault_root), vault_url=""))
    checks = desktop.readiness_checks(client)
    by_id = {item["id"]: item for item in checks}
    assert by_id["vault"]["level"] == "error"
    assert by_id["vault"]["action"] == "bootstrap"
    assert by_id["remote"]["level"] == "warn"
    assert "model" not in by_id

    vault_root.mkdir(parents=True)
    snapshot = desktop.status_snapshot(client, query_tasks=False)
    checks = desktop.readiness_checks(client, snapshot)
    by_id = {item["id"]: item for item in checks}
    assert by_id["vault"]["level"] == "ok"

    server = desktop.save_config(_server_config(
        local_root=str(vault_root), env_file=str(app_home / "missing.env")
    ))
    snapshot = desktop.status_snapshot(server, query_tasks=False)
    checks = desktop.readiness_checks(server, snapshot)
    by_id = {item["id"]: item for item in checks}
    assert by_id["model"]["level"] == "warn"
    assert by_id["model"]["action"] == "model"


# ---------------------------------------------------------------------------
# 计划任务与命令入口
# ---------------------------------------------------------------------------


def test_desktop_install_schedules_mode_differences(
    app_home: Path, vault_root: Path, tmp_path: Path
) -> None:
    vault_root.mkdir(parents=True, exist_ok=True)
    env_file = tmp_path / "llm.env"
    env_file.write_text("LLM_BASE_URL=https://x\n", encoding="utf-8")

    client = desktop.save_config(_client_config(local_root=str(vault_root)))
    runner_client = _FakeSchtasks()
    result_client = desktop.install_schedules(client, runner=runner_client)
    assert result_client["ok"] is True
    assert [item["task_name"] for item in result_client["tasks"]] == [service.SYNC_TASK_NAME]
    assert len(runner_client.calls) == 1
    assert "/Create" in runner_client.calls[0]

    server = desktop.save_config(
        _server_config(local_root=str(vault_root), env_file=str(env_file), nightly_at="03:30")
    )
    runner_server = _FakeSchtasks()
    result_server = desktop.install_schedules(server, runner=runner_server)
    assert result_server["ok"] is True
    assert [item["task_name"] for item in result_server["tasks"]] == [
        service.SYNC_TASK_NAME, service.NIGHTLY_TASK_NAME
    ]
    assert len(runner_server.calls) == 2
    nightly_args = runner_server.calls[1]
    assert "03:30" in nightly_args
    assert any("--env-file" in str(arg) for arg in nightly_args)

    # 关闭同步 / 夜间开关时少装对应任务
    quiet = desktop.save_config(_server_config(
        local_root=str(vault_root), env_file=str(env_file), sync_enabled=False, nightly_enabled=False
    ))
    runner_quiet = _FakeSchtasks()
    result_quiet = desktop.install_schedules(quiet, runner=runner_quiet)
    assert result_quiet["tasks"] == []
    assert result_quiet["ok"] is False
    assert runner_quiet.calls == []

    # 卸载两个任务
    runner_rm = _FakeSchtasks()
    removed = desktop.uninstall_schedules(runner=runner_rm)
    assert removed["ok"] is True
    assert len(runner_rm.calls) == 2
    assert all("/Delete" in call for call in runner_rm.calls)


def test_desktop_frozen_task_command_and_run_service_dispatch(
    app_home: Path, vault_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", r"C:\Apps\personal-vault\personal-vault.exe")

    argv = service.build_task_command(
        service.MODE_SYNC,
        account="alice",
        local_root=str(vault_root),
    )
    assert argv[:3] == [sys.executable, "--run-service", "run"]
    assert argv[3:5] == ["--mode", "sync"]
    assert "--account" in argv and "--delay" in argv

    argv_nightly = service.build_task_command(
        service.MODE_NIGHTLY,
        account="alice",
        local_root=str(vault_root),
        env_file=str(app_home / "llm.env"),
    )
    assert argv_nightly[:5] == [sys.executable, "--run-service", "run", "--mode", "nightly"]
    assert "--env-file" in argv_nightly

    captured: list[list[str]] = []

    def fake_service_main(args=None):  # noqa: ANN001
        captured.append(list(args or []))
        return 0

    monkeypatch.setattr(service, "main", fake_service_main)
    assert desktop.main(["--run-service", "run", "--mode", "sync", "--account", "alice"]) == 0
    assert captured == [["run", "--mode", "sync", "--account", "alice"]]


def test_desktop_headless_status_and_conflicts_logs(
    app_home: Path, vault_root: Path, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault_root.mkdir(parents=True, exist_ok=True)
    desktop.save_config(_client_config(
        local_root=str(vault_root), vault_url="git@example.com:vault.git", softwares=["trae"]
    ))

    # 无控制台（stdout/stderr 为 None）时入口不应因 print 崩溃
    real_stdout, real_stderr = sys.stdout, sys.stderr
    try:
        sys.stdout = None
        sys.stderr = None
        assert desktop.main(["--headless-status"]) == 0
        assert sys.stdout is not None and hasattr(sys.stdout, "write")
        assert sys.stderr is not None and hasattr(sys.stderr, "write")
    finally:
        sys.stdout, sys.stderr = real_stdout, real_stderr
    capsys.readouterr()

    # 状态快照不查真实 schtasks
    monkeypatch.setattr(desktop, "load_config", desktop.load_config)
    assert desktop.main(["--headless-status"]) == 0
    snapshot = json.loads(capsys.readouterr().out)
    assert snapshot["mode"] == "client"
    assert snapshot["mode_label"] == "客户端"
    assert snapshot["vault_ready"] is True
    assert snapshot["tasks"] == {}

    # 冲突留档 + 服务日志
    conflict_dir = vault_root / "sync-conflicts" / "20261228-010203" / "harness" / "rules"
    conflict_dir.mkdir(parents=True)
    (conflict_dir / "R001.md").write_text("本机版本\n", encoding="utf-8")
    older = vault_root / "sync-conflicts" / "20261227-010203"
    older.mkdir(parents=True)
    (older / "a.md").write_text("旧冲突\n", encoding="utf-8")
    conflicts = desktop.list_conflicts(vault_root)
    assert [item["name"] for item in conflicts] == ["20261228-010203", "20261227-010203"]
    assert conflicts[0]["files"] == ["harness/rules/R001.md"]
    assert desktop.list_conflicts(vault_root / "missing") == []

    log_file = service.log_path()
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log_file.write_text("\n".join(f"line {i}" for i in range(1, 101)) + "\n", encoding="utf-8")
    assert desktop.tail_log(5).splitlines() == [f"line {i}" for i in range(96, 101)]
    assert desktop.tail_log(0).splitlines()[-1] == "line 100"
    monkeypatch.setattr(service, "log_path", lambda: app_home / "missing.log")
    assert desktop.tail_log() == ""

    snapshot2 = desktop.status_snapshot(desktop.load_config(), query_tasks=False, log_lines=3)
    assert [item["name"] for item in snapshot2["conflicts"]] == [
        "20261228-010203", "20261227-010203"
    ]
    assert snapshot2["vault_ready"] is True


def test_desktop_default_account_and_result_summary() -> None:
    assert desktop.default_account().strip() != ""
    original = desktop.socket.gethostname
    try:
        desktop.socket.gethostname = lambda: "  My-PC  "
        assert desktop.default_account() == "My-PC"
        desktop.socket.gethostname = lambda: ""
        assert desktop.default_account().strip() != ""
    finally:
        desktop.socket.gethostname = original

    ok, message = desktop.summarize_result({"ok": False, "message": "不是 Git 仓库：C:/v"})
    assert ok is False and "不是 Git 仓库" in message

    ok, message = desktop.summarize_result(
        {"ok": False, "steps": [{"name": "workspace", "ok": False, "detail": "目录非空且不是 Git 仓库"}]}
    )
    assert ok is False and "workspace" in message and "目录非空" in message

    ok, message = desktop.summarize_result(
        {"ok": False, "tasks": [{"ok": False, "task_name": "HarnessVaultSync", "message": "schtasks 失败"}]}
    )
    assert ok is False and "HarnessVaultSync" in message and "schtasks 失败" in message

    ok, message = desktop.summarize_result({"ok": False, "tasks": []})
    assert ok is False and "没有可执行的任务" in message

    ok, message = desktop.summarize_result({"ok": True, "message": "已推送"})
    assert ok is True and message == "已推送"
    ok, message = desktop.summarize_result({"errors": ["目标目录无权限"], "counts": {}})
    assert ok is False and "无权限" in message
    ok, message = desktop.summarize_result({"errors": [], "counts": {"copied": 3, "skipped": 1, "conflict": 1, "error": 0}})
    assert ok is True and "已复制 3" in message and "冲突 1" in message


def test_desktop_is_ready_and_vault_root_helpers(app_home: Path, vault_root: Path) -> None:
    vault_root.mkdir(parents=True, exist_ok=True)
    cfg = desktop.save_config(_client_config(local_root=str(vault_root)))
    assert desktop.is_ready_to_run(cfg) is True
    assert desktop.vault_root_of(cfg) == vault_root
    desktop.materialize_from_config(cfg, softwares=[])
    missing = desktop.DesktopConfig(mode="client", account="alice", local_root=str(vault_root / "missing"))
    with pytest.raises(desktop.DesktopError, match="vault 目录不存在"):
        desktop.materialize_from_config(missing, softwares=[])
    with pytest.raises(desktop.DesktopError, match="账号名不能为空"):
        desktop.apply_profile(desktop.DesktopConfig(mode="client", account=""))


# ---------------------------------------------------------------------------
# SSH 公钥辅助
# ---------------------------------------------------------------------------


def test_ssh_key_helpers_generation_and_auth_hint(
    tmp_path: Path, app_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ssh_home = tmp_path / "ssh"
    monkeypatch.setenv("HARNESS_SSH_DIR", str(ssh_home))

    assert desktop.is_ssh_url("git@gitee.com:minsame/th_-rep.git") is True
    assert desktop.is_ssh_url("ssh://git@example.com:2222/vault.git") is True
    assert desktop.is_ssh_url("https://gitee.com/minsame/th_-rep.git") is False
    assert desktop.ssh_repo_host("git@gitee.com:minsame/th_-rep.git") == "gitee.com"
    assert desktop.ssh_repo_host("ssh://git@example.com:2222/vault.git") == "example.com"
    assert desktop.ssh_repo_host("https://github.com/a/b") == ""
    assert "Gitee → 设置 → SSH 公钥" in desktop.ssh_add_instruction("git@gitee.com:a/b.git")
    assert "GitHub → Settings" in desktop.ssh_add_instruction("git@github.com:a/b.git")

    # 已有公钥时直接读取，不重新覆盖或生成
    ssh_home.mkdir(parents=True)
    pub_file = ssh_home / "id_ed25519.pub"
    pub_file.write_text("ssh-ed25519 AAAATESTKEY user@pc\n", encoding="utf-8")
    existing = desktop.ensure_ssh_key()
    assert existing["ok"] is True
    assert existing["created"] is False
    assert existing["public_key"] == "ssh-ed25519 AAAATESTKEY user@pc"
    assert existing["public_key_path"] == str(pub_file)
    assert "已有 SSH 公钥" in existing["message"]
    snapshot = desktop.status_snapshot(query_tasks=False)
    assert snapshot["ssh_key"]["exists"] is True
    assert snapshot["ssh_key"]["public_key_path"] == str(pub_file)

    # 无密钥时调用 ssh-keygen 生成（用假实现避免依赖本机工具）
    gen_dir = tmp_path / "ssh-gen"
    monkeypatch.setenv("HARNESS_SSH_DIR", str(gen_dir))

    class _FakeCompleted:
        def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    calls: list[list[str]] = []

    def fake_run(args, **kwargs):  # noqa: ANN001
        calls.append(list(args))
        assert args[0] == "ssh-keygen"
        assert "-t" in args and "ed25519" in args
        target = Path(args[args.index("-f") + 1])
        target.write_text("PRIVATE", encoding="utf-8")
        Path(str(target) + ".pub").write_text(
            "ssh-ed25519 AAAAGENKEY personal-vault@test\n", encoding="utf-8"
        )
        return _FakeCompleted(0, "generated", "")

    monkeypatch.setattr(desktop, "find_ssh_keygen", lambda: "ssh-keygen")
    monkeypatch.setattr(desktop.subprocess, "run", fake_run)
    generated = desktop.ensure_ssh_key()
    assert generated["ok"] is True
    assert generated["created"] is True
    assert generated["public_key"].startswith("ssh-ed25519 AAAAGENKEY")
    assert calls and any("personal-vault@" in arg for arg in calls[0])

    # 没有 ssh-keygen 时给出明确原因
    monkeypatch.setenv("HARNESS_SSH_DIR", str(tmp_path / "ssh-missing"))
    monkeypatch.setattr(desktop, "find_ssh_keygen", lambda: None)
    missing = desktop.ensure_ssh_key()
    assert missing["ok"] is False and "ssh-keygen" in missing["message"]

    ok, message = desktop.summarize_result(
        {
            "ok": False,
            "steps": [
                {
                    "name": "workspace",
                    "ok": False,
                    "detail": "git clone 失败：git@gitee.com: Permission denied (publickey).",
                }
            ],
        }
    )
    assert ok is False
    assert "Permission denied (publickey)" in message
    assert "SSH 公钥未通过认证" in message
    assert "SSH 公钥" in message


# ---------------------------------------------------------------------------
# 真实本地仓库链路
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not (Path("git.exe").exists() or __import__("shutil").which("git")), reason="需要 git")
def test_desktop_bootstrap_asset_sync_and_materialize_flow(
    app_home: Path,
    remote_repo: Path,
    vault_root: Path,
    fake_memory_root: Path,
    tmp_path: Path,
) -> None:
    # 远端先有一个初始提交，避免空仓库克隆的边界差异
    seed_repo = make_clone(remote_repo, tmp_path / "seed", name="seed")
    seed_commit(
        seed_repo,
        {"harness/memory/M000.md": "---\ntitle: 初始档案\ncategory: profile\n---\n初始档案\n"},
        message="seed",
    )
    from server.vault import git_ops

    assert git_ops.push(seed_repo, set_upstream=True) is True

    config = desktop.save_config(_client_config(
        account="alice",
        vault_url=str(remote_repo),
        local_root=str(vault_root),
        softwares=["trae"],
    ))

    boot = desktop.bootstrap_from_config(config)
    assert boot["ok"] is True, boot
    assert (vault_root / CURATION_SKILL_RELPATH).is_file()
    assert (vault_root / "harness/memory/M000.md").is_file()
    assert (fake_memory_root / TARGET_SUBDIR / "skills" / "vault-curation" / "SKILL.md").is_file()

    # 写入资产两次（规则 + 档案），同步两次都能推送到远端
    first = add_asset(vault_root, "rule", "发版前必须跑全量回归", tags=["release"])
    second = add_asset(
        vault_root, "memory", "用户偏好列表汇报", category="preference", tags=["沟通"]
    )
    assert first["qualified_id"] == "R001"
    assert second["qualified_id"] == "M001"

    sync1 = desktop.sync_now(config)
    assert sync1["ok"] is True, sync1
    head_after_1 = git_ops.head_sha(remote_repo)
    assert head_after_1
    sync2 = desktop.sync_now(config)
    assert sync2["ok"] is True, sync2
    assert git_ops.head_sha(remote_repo) == head_after_1

    # 物化两次：第一次写入新资产，第二次全部跳过
    mat1 = desktop.materialize_from_config(config)
    assert not mat1["errors"], mat1["errors"]
    counts1 = mat1["counts"]
    assert counts1[ACTION_COPIED] >= 2
    rule_target = fake_memory_root / TARGET_SUBDIR / "rules" / "R001.md"
    assert rule_target.is_file()
    assert "全量回归" in rule_target.read_text(encoding="utf-8")
    mat2 = desktop.materialize_from_config(config)
    assert not mat2["errors"], mat2["errors"]
    assert mat2["counts"][ACTION_SKIPPED] == sum(mat1["counts"].values())
    assert mat2["counts"][ACTION_COPIED] == 0

    # 状态快照能读出资产及最近运行记录（同步会写 last-run）
    snap = desktop.status_snapshot(config, query_tasks=False)
    assert snap["vault_ready"] is True
    assert snap["mode"] == "client"
    assert snap["vault_summary"]["rules_total"] >= 1
    assert snap["last_run"] is not None
    assert snap["last_run"]["mode"] == "sync"

    # 服务端模式才允许夜间整理：这里未配置模型时只跑确定性整理也不应崩
    server_cfg = desktop.save_config(_server_config(
        account="alice",
        vault_url=str(remote_repo),
        local_root=str(vault_root),
        env_file=str(tmp_path / "no-model.env"),
        softwares=["trae"],
    ))
    result = desktop.nightly_now(server_cfg, use_llm=False, force=True)
    assert result["mode"] == "nightly"
    assert "message" in result


# ---------------------------------------------------------------------------
# GUI 最小冒烟
# ---------------------------------------------------------------------------


def test_desktop_gui_tabs_back_entry_and_mode_switch(
    app_home: Path,
    vault_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    isolated_platform_env: Any,
) -> None:
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except Exception as exc:  # noqa: BLE001 - 无显示环境跳过
        pytest.skip(f"当前环境无法创建 Tk 窗口：{exc}")
    root.withdraw()
    from server.vault import desktop_ui
    from server.vault.desktop_ui import DesktopApp

    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(desktop_ui.messagebox, "showerror", lambda title, msg: errors.append((title, str(msg))))
    default_name = desktop.default_account()

    def collect_texts(widget: tk.Widget) -> list[str]:
        texts: list[str] = []
        for child in widget.winfo_children():
            try:
                if "text" in child.keys():
                    texts.append(str(child.cget("text")))
            except tk.TclError:
                pass
            texts.extend(collect_texts(child))
        return texts

    def find_button(widget: tk.Widget, label: str) -> Any:
        for child in widget.winfo_children():
            try:
                if child.winfo_class() == "TButton" and str(child.cget("text")) == label:
                    return child
            except tk.TclError:
                pass
            found = find_button(child, label)
            if found is not None:
                return found
        return None

    try:
        # 首次启动：进入分步引导第 1 步
        app = DesktopApp(root, config=None)
        texts = collect_texts(app._container)
        assert "首次使用引导 · 第 1 步，共 4 步" in texts
        assert "选择使用方式" in texts
        assert "个人金库 · 客户端模式" not in texts

        # 第 1→2 步：回填默认档案名
        app.wizard_mode_var.set("client")
        find_button(app._container, "下一步").invoke()
        assert "首次使用引导 · 第 2 步，共 4 步" in collect_texts(app._container)
        assert "配置金库" in collect_texts(app._container)
        assert "贡献方式" in collect_texts(app._container)
        assert app.wizard_contribution_var.get() == "direct_request"
        assert app.wizard_account_var.get() == default_name
        app.wizard_account_var.set("alice")
        app.wizard_url_var.set("")
        app.wizard_local_root_var.set(str(vault_root))
        app.wizard_contribution_var.set("fork_pr")
        app.wizard_fork_url_var.set("https://github.com/friend/repo.git")
        app.wizard_contributor_var.set("friend")
        find_button(app._container, "下一步").invoke()
        assert "首次使用引导 · 第 3 步，共 4 步" in collect_texts(app._container)
        saved_mid = desktop.load_config()
        assert saved_mid is not None
        assert saved_mid.onboarding_completed is False
        assert saved_mid.contribution_mode == "fork_pr"
        assert saved_mid.fork_url == "https://github.com/friend/repo.git"
        assert saved_mid.contributor_account == "friend"

        # 第 3 步：真实执行初始化，异步完成后才能进入第 4 步
        find_button(app._container, "开始初始化").invoke()
        deadline = time.monotonic() + 30
        while "正在初始化" in app.wizard_status_var.get() and time.monotonic() < deadline:
            root.update()
        assert "初始化成功" in app.wizard_status_var.get()
        assert find_button(app._container, "下一步") is not None
        find_button(app._container, "下一步").invoke()
        assert "首次使用引导 · 第 4 步，共 4 步" in collect_texts(app._container)
        assert any("程序运行时生效" in text for text in collect_texts(app._container))
        assert not any("安装自动任务" in text for text in collect_texts(app._container))
        legacy_cleanups: list[bool] = []
        monkeypatch.setattr(
            desktop,
            "cleanup_legacy_schedules",
            lambda: (
                legacy_cleanups.append(True),
                {
                    "ok": True,
                    "removed": [],
                    "failures": [],
                    "message": "未发现旧版计划任务",
                },
            )[1],
        )
        find_button(app._container, "完成并进入主界面").invoke()
        assert legacy_cleanups
        assert app.config.onboarding_completed is True
        loaded = desktop.load_config()
        assert loaded is not None and loaded.onboarding_completed is True

        tab_titles = [app.notebook.tab(i, "text") for i in range(app.notebook.index("end"))]
        assert tab_titles == ["基本配置", "同步与计划", "状态与日志"]
        assert "模型配置" not in tab_titles
        assert app.account_var.get() == "alice"
        app.gitee_token_var.set("ui-gitee-token")
        app._on_save()
        assert platform_tokens.read_platform_tokens()["GITEE_TOKEN"] == "ui-gitee-token"
        assert os.environ.get("GITEE_TOKEN") == "ui-gitee-token"
        assert "已配置" in app.token_status_var.get()
        monkeypatch.setattr(desktop_ui.messagebox, "askyesno", lambda *args, **kwargs: True)
        desktop_config_ui._clear_tokens(app)
        assert platform_tokens.read_platform_tokens()["GITEE_TOKEN"] == ""
        assert "GITEE_TOKEN" not in os.environ
        assert "未配置" in app.token_status_var.get()
        assert len(app.ready_frame.winfo_children()) >= 1
        top = app._container.winfo_children()[0]
        top_buttons = [
            child.cget("text") for child in top.winfo_children()
            if hasattr(child, "cget") and child.winfo_class() == "TButton"
        ]
        assert "使用引导" in top_buttons
        assert "隐藏到托盘" in top_buttons
        assert "返回模式选择" not in top_buttons
        assert find_button(app._container, "清理旧版计划任务") is not None
        assert find_button(app._container, "安装计划任务") is None

        # 已完成引导后重启：直接进入主界面
        restart = tk.Toplevel(root)
        restart.withdraw()
        app2 = DesktopApp(restart, config=loaded)
        restart_texts = collect_texts(app2._container)
        assert "个人金库 · 客户端模式" in restart_texts
        assert "选择使用方式" not in restart_texts
        restart.destroy()

        # 主界面重新打开引导并返回：保留原配置
        find_button(top, "使用引导").invoke()
        reopen_texts = collect_texts(app._container)
        assert "首次使用引导 · 第 1 步，共 4 步" in reopen_texts
        assert "返回主界面" in reopen_texts
        assert app.wizard_account_var.get() == "alice"
        app.wizard_account_var.set("changed-not-saved")
        find_button(app._container, "返回主界面").invoke()
        assert app.account_var.get() == "alice"
        assert desktop.load_config().account == "alice"

        # 通过引导切换服务端：出现模型配置页
        top = app._container.winfo_children()[0]
        find_button(top, "使用引导").invoke()
        app.wizard_mode_var.set("server")
        find_button(app._container, "下一步").invoke()
        find_button(app._container, "下一步").invoke()
        assert "首次使用引导 · 第 3 步，共 4 步" in collect_texts(app._container)
        find_button(app._container, "跳过，稍后处理").invoke()
        assert "首次使用引导 · 第 4 步，共 4 步" in collect_texts(app._container)
        find_button(app._container, "完成并进入主界面").invoke()
        server_titles = [app.notebook.tab(i, "text") for i in range(app.notebook.index("end"))]
        assert server_titles == ["基本配置", "同步与计划", "模型配置", "状态与日志"]
        assert app.account_var.get() == "alice"
        app.notebook.select(2)
        assert app.notebook.tab(app.notebook.select(), "text") == "模型配置"
        assert app.provider_var.get() == "OpenAI 兼容服务"
        app.provider_var.set("DeepSeek")
        app._on_preset_changed()
        assert app._provider_value() == "openai"
        assert app.base_url_var.get() == "https://api.deepseek.com/v1"
        assert app.model_var.get() == "deepseek-chat"

        # 运行失败要显示具体原因并写入失败观测页，不再弹阻塞错误框
        errors_before = len(errors)
        app._finish_task("ok", "立即同步", {"ok": False, "message": "不是 Git 仓库：C:/vault"})
        assert len(errors) == errors_before
        result_text = app.result_box.get("1.0", "end")
        assert "立即同步：失败" in result_text and "不是 Git 仓库：C:/vault" in result_text
        assert "不是 Git 仓库：C:/vault" in app.failure_box.get("1.0", "end")

        # 异常也要带异常类型和具体文本，并保留在失败收件箱页
        app._finish_task("err", "物化到本机", ("DesktopError: vault 目录不存在：C:/x", "trace"))
        assert len(errors) == errors_before
        assert "vault 目录不存在" in app.failure_box.get("1.0", "end")

        # SSH 公钥入口与公钥弹窗
        assert app.ssh_button.cget("text") == "SSH 公钥"
        ssh_home = app_home / "ssh"
        ssh_home.mkdir(parents=True, exist_ok=True)
        (ssh_home / "id_ed25519.pub").write_text(
            "ssh-ed25519 AAAAGUIOUTKEY pc@test\n", encoding="utf-8"
        )
        monkeypatch.setenv("HARNESS_SSH_DIR", str(ssh_home))
        app._show_ssh_key_dialog(None, "git@gitee.com:minsame/th_-rep.git")
        dialogs = [child for child in root.winfo_children() if isinstance(child, tk.Toplevel)]
        assert dialogs and dialogs[-1].title() == "SSH 公钥"
        texts = [
            child.get("1.0", "end").strip()
            for child in dialogs[-1].winfo_children()
            if isinstance(child, tk.Text)
        ]
        assert any("AAAAGUIOUTKEY" in text for text in texts)
        dialogs[-1].destroy()

        # 首次填入 SSH 仓库地址保存时主动弹出公钥窗口
        opened: list[str] = []
        monkeypatch.setattr(
            app, "_show_ssh_key_dialog", lambda info=None, url="": opened.append(url)
        )
        app.vault_url_var.set("git@gitee.com:minsame/th_-rep.git")
        app._on_save()
        assert opened and "gitee.com" in opened[-1]

        # 执行后台任务期间动作按钮禁用，结束后恢复
        assert app._action_buttons
        app._set_actions_enabled(False)
        assert all(str(button.cget("state")) == "disabled" for button in app._action_buttons)
        app._set_actions_enabled(True)
        assert all(str(button.cget("state")) == "normal" for button in app._action_buttons)
    finally:
        root.destroy()


def test_desktop_gui_legacy_config_prefills_onboarding(app_home: Path) -> None:
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except Exception as exc:  # noqa: BLE001 - 无显示环境跳过
        pytest.skip(f"当前环境无法创建 Tk 窗口：{exc}")
    root.withdraw()
    from server.vault.desktop_ui import DesktopApp

    def collect_texts(widget: tk.Widget) -> list[str]:
        texts: list[str] = []
        for child in widget.winfo_children():
            try:
                if "text" in child.keys():
                    texts.append(str(child.cget("text")))
            except tk.TclError:
                pass
            texts.extend(collect_texts(child))
        return texts

    def find_button(widget: tk.Widget, label: str) -> Any:
        for child in widget.winfo_children():
            try:
                if child.winfo_class() == "TButton" and str(child.cget("text")) == label:
                    return child
            except tk.TclError:
                pass
            found = find_button(child, label)
            if found is not None:
                return found
        return None

    try:
        path = desktop.config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "mode: client\n"
            "account: legacy-user\n"
            "vault_url: git@gitee.com:minsame/th_-rep.git\n"
            "local_root: C:/vault-legacy\n",
            encoding="utf-8",
        )
        legacy = desktop.load_config()
        assert legacy is not None and legacy.onboarding_completed is False

        app = DesktopApp(root, config=legacy)
        legacy_texts = collect_texts(app._container)
        assert "首次使用引导 · 第 1 步，共 4 步" in legacy_texts
        assert app.wizard_mode_var.get() == "client"
        assert app.wizard_account_var.get() == "legacy-user"
        find_button(app._container, "下一步").invoke()
        assert "首次使用引导 · 第 2 步，共 4 步" in collect_texts(app._container)
        assert app.wizard_url_var.get() == "git@gitee.com:minsame/th_-rep.git"
        assert app.wizard_local_root_var.get() == "C:/vault-legacy"

        legacy.onboarding_completed = True
        saved = desktop.save_config(legacy)
        top = tk.Toplevel(root)
        top.withdraw()
        try:
            app2 = DesktopApp(top, config=saved)
            texts2 = collect_texts(app2._container)
            assert "个人金库 · 客户端模式" in texts2
            assert "选择使用方式" not in texts2
        finally:
            top.destroy()

        desktop.config_path().unlink()
        fresh = tk.Toplevel(root)
        fresh.withdraw()
        try:
            app3 = DesktopApp(fresh, config=None)
            find_button(app3._container, "稍后设置").invoke()
            assert "个人金库 · 客户端模式" in collect_texts(app3._container)
            skipped = desktop.load_config()
            assert skipped is not None and skipped.onboarding_completed is False
        finally:
            fresh.destroy()
    finally:
        root.destroy()