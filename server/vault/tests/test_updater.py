"""自更新模块测试。

所有网络访问通过注入 opener 模拟；不读取真实 GitHub，不替换真实安装目录。
"""

from __future__ import annotations

import io
import json
import os
import sys
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

import pytest

from server.vault import desktop, updater


class FakeResponse:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0

    def read(self, n: int = -1) -> bytes:
        if n < 0:
            result = self._data[self._pos :]
            self._pos = len(self._data)
        else:
            result = self._data[self._pos : self._pos + n]
            self._pos += len(result)
        return result

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


def make_opener(payloads: dict[str, bytes]) -> Any:
    def opener(req: Any, timeout: int = 30) -> FakeResponse:
        url = req.full_url
        if url not in payloads:
            raise AssertionError(f"unexpected request: {url}")
        return FakeResponse(payloads[url])

    return opener


def sample_zip(*, include_cli: bool = True) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("personal-vault.exe", b"new-exe")
        if include_cli:
            archive.writestr("harness.exe", b"new-cli")
        archive.writestr("_internal/runtime.txt", b"runtime")
    return buffer.getvalue()


class FakeUserPath:
    """记录用户 PATH 读写与广播调用，避免测试改真实注册表。"""

    def __init__(self, raw: str = "", value_type: int = 2) -> None:
        self.raw = raw
        self.value_type = value_type
        self.writes: list[tuple[str, int]] = []
        self.broadcasts = 0

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(updater, "_read_user_path", lambda: (self.raw, self.value_type))
        monkeypatch.setattr(updater, "_write_user_path", self.write)
        monkeypatch.setattr(updater, "_broadcast_environment_change", self.broadcast)

    def write(self, value: str, value_type: int) -> None:
        self.writes.append((value, value_type))
        self.raw = value
        self.value_type = value_type

    def broadcast(self) -> None:
        self.broadcasts += 1


def manifest_dict(version: str = "0.2.0", *, sha256: str = "", size: int = 0) -> dict[str, Any]:
    return {
        "version": version,
        "release_tag": f"v{version}",
        "min_client": "0.1.0",
        "asset": {
            "name": updater.ASSET_NAME,
            "size": size,
            "sha256": sha256,
            "url": "https://example.local/latest.zip",
        },
        "notes": "测试更新",
    }


def test_parse_version_and_compare() -> None:
    assert updater.parse_version("v0.1.10") == (0, 1, 10)
    assert updater.is_newer("0.2.0", "0.1.9")
    assert not updater.is_newer("0.1.9", "0.1.10")
    with pytest.raises(updater.UpdaterError):
        updater.parse_version("bad")


def test_update_repo_env_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HARNESS_UPDATE_REPO", "owner/name")
    assert updater.update_repo() == ("owner", "name")
    monkeypatch.setenv("HARNESS_UPDATE_REPO", "bad repo")
    with pytest.raises(updater.UpdaterError):
        updater.update_repo()


def test_system_proxies_falls_back_to_registry_when_env_has_unrelated_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        urllib.request,
        "getproxies_environment",
        lambda: {"doubao_office_forward": "https://example.local/proxy"},
    )
    monkeypatch.setattr(
        urllib.request,
        "getproxies_registry",
        lambda: {"http": "http://127.0.0.1:7897", "https": "http://127.0.0.1:7897", "ftp": "ftp://x"},
        raising=False,
    )
    assert updater._system_proxies() == {
        "http": "http://127.0.0.1:7897",
        "https": "http://127.0.0.1:7897",
    }


def test_system_proxies_prefers_standard_env_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(urllib.request, "getproxies_environment", lambda: {"https": "http://env-proxy:8080"})
    monkeypatch.setattr(sys, "platform", "win32")
    assert updater._system_proxies() == {"https": "http://env-proxy:8080"}


def test_disabled_and_dev_environment_skip_network() -> None:
    result = updater.check_for_update(enabled=False)
    assert result["status"] == "disabled"
    result = updater.check_for_update(enabled=True)
    assert result["status"] == "skipped"


def test_check_newer_release_with_injected_opener(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "argv", ["personal-vault.exe"])
    manifest = manifest_dict(sha256="0" * 64, size=1)
    opener = make_opener({
        updater._manifest_url(): json.dumps(manifest).encode(),
    })

    result = updater.check_for_update(enabled=True, opener=opener)
    assert result["ok"] is True
    assert result["status"] == "update-available"
    assert result["latest_version"] == "0.2.0"


def test_check_uses_direct_manifest_without_rate_limited_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "argv", ["personal-vault.exe"])
    manifest = manifest_dict(sha256="0" * 64, size=1)

    def opener(req: Any, timeout: int = 30) -> FakeResponse:
        if "api.github.com" in req.full_url:
            raise AssertionError("更新检查不应访问受限流影响的 GitHub API")
        assert req.full_url == updater._manifest_url()
        return FakeResponse(json.dumps(manifest).encode())

    result = updater.check_for_update(enabled=True, opener=opener)
    assert result["status"] == "update-available"
    assert result["latest_version"] == "0.2.0"


def test_incompatible_remote_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    manifest = manifest_dict(sha256="0" * 64, size=1)
    manifest["min_client"] = "0.9.0"
    opener = make_opener({
        updater._manifest_url(): json.dumps(manifest).encode(),
    })

    result = updater.check_for_update(enabled=True, opener=opener)
    assert result["status"] == "incompatible"


def test_prepare_update_backs_up_and_preserves_data(
    tmp_path: Path, app_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_dir = tmp_path / "install"
    internal = install_dir / "_internal"
    vault = install_dir / "vault"
    internal.mkdir(parents=True)
    vault.mkdir(parents=True)
    (install_dir / "personal-vault.exe").write_bytes(b"old-exe")
    (install_dir / "harness.exe").write_bytes(b"old-cli")
    (internal / "old.txt").write_text("old runtime", encoding="utf-8")
    (vault / "data.md").write_text("keep", encoding="utf-8")

    zip_bytes = sample_zip()
    import hashlib

    digest = hashlib.sha256(zip_bytes).hexdigest()
    manifest = updater.ReleaseManifest(
        version="0.2.0",
        release_tag="v0.2.0",
        min_client="0.1.0",
        asset_name=updater.ASSET_NAME,
        asset_size=len(zip_bytes),
        asset_sha256=digest,
        asset_url="https://example.local/latest.zip",
    )
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "argv", ["personal-vault.exe"])
    monkeypatch.setattr(sys, "executable", str(install_dir / "personal-vault.exe"))
    opener = make_opener({"https://example.local/latest.zip": zip_bytes})

    result = updater.prepare_update(manifest, opener=opener)
    assert result["status"] == "ready-to-restart"
    pending = json.loads((app_home / "update" / "pending.json").read_text(encoding="utf-8"))
    assert Path(pending["backup_dir"]).is_dir()
    assert (Path(pending["backup_dir"]) / "personal-vault.exe").is_file()
    assert (Path(pending["backup_dir"]) / "harness.exe").is_file()
    assert (vault / "data.md").read_text(encoding="utf-8") == "keep"
    assert (Path(pending["staging_dir"]) / "_internal" / "runtime.txt").is_file()
    assert (Path(pending["staging_dir"]) / "harness.exe").is_file()
    apply_script = (app_home / "update" / "apply.ps1").read_text(encoding="utf-8")
    assert "harness.exe" in apply_script


def test_package_missing_cli_is_rejected(tmp_path: Path) -> None:
    archive = tmp_path / "missing-cli.zip"
    archive.write_bytes(sample_zip(include_cli=False))
    with pytest.raises(updater.UpdaterError, match="harness.exe"):
        updater._extract_verified(archive, tmp_path / "out")


def test_ensure_cli_shim_creates_and_updates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_dir = tmp_path / "install"
    install_dir.mkdir()
    (install_dir / "harness.exe").write_bytes(b"cli")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(install_dir / "personal-vault.exe"))
    monkeypatch.setenv("PATH", r"C:\Windows")
    shim_dir = tmp_path / "bin"
    store = FakeUserPath(r"C:\Existing;", value_type=1)
    store.install(monkeypatch)

    first = updater.ensure_cli_shim(shim_dir)
    content = (shim_dir / "harness.cmd").read_text(encoding="utf-8")
    assert first["status"] == "created"
    assert str(install_dir / "harness.exe") in content
    assert "%*" in content
    assert first["user_path_updated"] is True
    assert first["user_path_configured"] is True
    assert first["on_path"] is True
    assert first["path_error"] == ""
    assert store.writes == [(rf"C:\Existing;{shim_dir}", 1)]
    assert store.broadcasts == 1
    assert str(shim_dir).lower() in os.environ["PATH"].lower().split(os.pathsep)

    second = updater.ensure_cli_shim(shim_dir)
    assert second["status"] == "unchanged"
    assert second["user_path_updated"] is False
    assert second["user_path_configured"] is True
    assert len(store.writes) == 1
    assert store.broadcasts == 1


def test_ensure_cli_shim_recognizes_expanded_and_quoted_user_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_dir = tmp_path / "install"
    install_dir.mkdir()
    (install_dir / "harness.exe").write_bytes(b"cli")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(install_dir / "personal-vault.exe"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("PATH", r"C:\Windows")
    shim_dir = tmp_path / ".local" / "bin"
    store = FakeUserPath('"%USERPROFILE%\\.LOCAL\\bin\\";C:\\Other')
    store.install(monkeypatch)

    result = updater.ensure_cli_shim(shim_dir)
    assert result["user_path_updated"] is False
    assert result["user_path_configured"] is True
    assert result["on_path"] is True
    assert store.writes == []
    assert store.broadcasts == 0
    assert str(shim_dir).lower() in os.environ["PATH"].lower().split(os.pathsep)


def test_ensure_cli_shim_reports_user_path_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_dir = tmp_path / "install"
    install_dir.mkdir()
    (install_dir / "harness.exe").write_bytes(b"cli")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(install_dir / "personal-vault.exe"))
    monkeypatch.setenv("PATH", r"C:\Windows")
    shim_dir = tmp_path / "bin"
    store = FakeUserPath(r"C:\Existing")
    store.install(monkeypatch)

    def fail_write(_value: str, _value_type: int) -> None:
        raise OSError("registry denied")

    monkeypatch.setattr(updater, "_write_user_path", fail_write)
    result = updater.ensure_cli_shim(shim_dir)
    assert result["status"] == "created"
    assert (shim_dir / "harness.cmd").is_file()
    assert result["user_path_updated"] is False
    assert result["user_path_configured"] is False
    assert "registry denied" in result["path_error"]
    assert store.broadcasts == 0
    assert str(shim_dir).lower() in os.environ["PATH"].lower().split(os.pathsep)


def test_ensure_cli_shim_reports_user_path_read_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_dir = tmp_path / "install"
    install_dir.mkdir()
    (install_dir / "harness.exe").write_bytes(b"cli")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(install_dir / "personal-vault.exe"))
    monkeypatch.setenv("PATH", r"C:\Windows")
    shim_dir = tmp_path / "bin"
    store = FakeUserPath(r"C:\Existing")
    store.install(monkeypatch)

    def fail_read() -> tuple[str, int]:
        raise OSError("registry unreadable")

    monkeypatch.setattr(updater, "_read_user_path", fail_read)
    result = updater.ensure_cli_shim(shim_dir)
    assert result["status"] == "created"
    assert result["user_path_updated"] is False
    assert "registry unreadable" in result["path_error"]
    assert store.writes == []
    assert str(shim_dir).lower() in os.environ["PATH"].lower().split(os.pathsep)


def test_ensure_cli_shim_reports_broadcast_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_dir = tmp_path / "install"
    install_dir.mkdir()
    (install_dir / "harness.exe").write_bytes(b"cli")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(install_dir / "personal-vault.exe"))
    monkeypatch.setenv("PATH", r"C:\Windows")
    shim_dir = tmp_path / "bin"
    store = FakeUserPath(r"C:\Existing")
    store.install(monkeypatch)

    def fail_broadcast() -> None:
        raise OSError("broadcast failed")

    monkeypatch.setattr(updater, "_broadcast_environment_change", fail_broadcast)
    result = updater.ensure_cli_shim(shim_dir)
    assert result["user_path_updated"] is True
    assert result["user_path_configured"] is True
    assert "广播 PATH 变更失败" in result["path_error"]
    assert store.writes == [(rf"C:\Existing;{shim_dir}", 2)]
    assert str(shim_dir).lower() in os.environ["PATH"].lower().split(os.pathsep)


def test_hash_mismatch_rejects_package(tmp_path: Path, app_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install_dir = tmp_path / "install"
    install_dir.mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "argv", ["personal-vault.exe"])
    monkeypatch.setattr(sys, "executable", str(install_dir / "personal-vault.exe"))
    zip_bytes = sample_zip()
    manifest = updater.ReleaseManifest(
        version="0.2.0",
        release_tag="v0.2.0",
        min_client="0.1.0",
        asset_name=updater.ASSET_NAME,
        asset_size=len(zip_bytes),
        asset_sha256="0" * 64,
        asset_url="https://example.local/latest.zip",
    )
    opener = make_opener({"https://example.local/latest.zip": zip_bytes})
    with pytest.raises(updater.UpdaterError, match="SHA256"):
        updater.prepare_update(manifest, opener=opener)


def test_launch_apply_uses_hidden_powershell() -> None:
    calls: list[dict[str, Any]] = []

    def launcher(args: list[str], **kwargs: Any) -> Any:
        calls.append({"args": args, "kwargs": kwargs})
        return object()

    updater.launch_apply("C:/temp/apply.ps1", launcher=launcher)
    assert calls[0]["args"][0] == "powershell"
    assert "Hidden" in calls[0]["args"]
    assert calls[0]["kwargs"]["stdin"] is not None


def test_desktop_config_roundtrip_auto_update(app_home: Path) -> None:
    cfg = desktop.DesktopConfig(mode=desktop.MODE_CLIENT, account="alice", auto_update_enabled=False)
    desktop.save_config(cfg)
    loaded = desktop.load_config()
    assert loaded is not None
    assert loaded.auto_update_enabled is False


def test_manifest_rejects_non_http_url() -> None:
    manifest = manifest_dict(sha256="0" * 64, size=1)
    manifest["asset"]["url"] = "file:///C:/tmp/package.zip"
    with pytest.raises(updater.UpdaterError, match="http/https"):
        updater._manifest_from_data(manifest)


def test_desktop_startup_logs_cli_path_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.util

    from server.vault import service

    entry_path = Path(__file__).resolve().parents[3] / "deploy" / "vault_desktop_entry.py"
    spec = importlib.util.spec_from_file_location("vault_desktop_entry_test", entry_path)
    assert spec is not None and spec.loader is not None
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)

    logs: list[str] = []
    monkeypatch.setattr(desktop, "load_config", lambda: None)
    monkeypatch.setattr(service, "_append_log", logs.append)
    monkeypatch.setattr(updater, "ensure_cli_shim", lambda: {"ok": True, "path_error": "registry denied"})
    entry._desktop_startup()
    assert logs == ["[startup] cli_path_failed registry denied"]

    logs.clear()
    monkeypatch.setattr(updater, "ensure_cli_shim", lambda: {"ok": True, "path_error": ""})
    entry._desktop_startup()
    assert logs == []


def _load_desktop_entry():
    import importlib.util

    entry_path = Path(__file__).resolve().parents[3] / "deploy" / "vault_desktop_entry.py"
    spec = importlib.util.spec_from_file_location("vault_desktop_entry_test", entry_path)
    assert spec is not None and spec.loader is not None
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    return entry


def test_desktop_startup_logs_cli_shim_exception_and_continues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from server.vault import layout, service
    from server.vault.git_ops import init_repo

    entry = _load_desktop_entry()
    logs: list[str] = []
    vault = tmp_path / "vault"
    init_repo(vault)

    def fail_shim() -> dict[str, str]:
        raise OSError("shim boom")

    monkeypatch.setattr(updater, "ensure_cli_shim", fail_shim)
    monkeypatch.setattr(desktop, "load_config", lambda: {"vault_url": "x"})
    monkeypatch.setattr(desktop, "vault_root_of", lambda _config: vault)
    monkeypatch.setattr(layout, "repair_core_files", lambda _root: ["AGENTS.md"])
    monkeypatch.setattr(service, "_append_log", logs.append)

    entry._desktop_startup()
    assert logs == ["[startup] cli_shim_failed shim boom", "[startup] repaired_core_files AGENTS.md"]


def test_desktop_startup_repairs_missing_core_file_in_real_repo(
    app_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from server.vault import service
    from server.vault.git_ops import init_repo

    entry = _load_desktop_entry()
    vault = tmp_path / "vault"
    init_repo(vault)
    cfg = desktop.DesktopConfig(
        mode=desktop.MODE_CLIENT,
        account="alice",
        local_root=str(vault),
    )
    desktop.save_config(cfg)
    assert not (vault / "AGENTS.md").exists()
    logs: list[str] = []
    monkeypatch.setattr(updater, "ensure_cli_shim", lambda: {"ok": True, "path_error": ""})
    monkeypatch.setattr(service, "_append_log", logs.append)

    entry._desktop_startup()

    assert (vault / "AGENTS.md").is_file()
    assert (vault / "AGENTS.md").read_text(encoding="utf-8").strip()
    assert any(line.startswith("[startup] repaired_core_files ") for line in logs)


def test_desktop_startup_migrates_legacy_skills_and_keeps_ontology(
    app_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """实机启动入口把旧平铺技能迁成目录式并升级入口文档，用户本体文档保留。"""
    import shutil

    from server.vault import service
    from server.vault.git_ops import init_repo

    entry = _load_desktop_entry()
    vault = tmp_path / "vault"
    init_repo(vault)
    fixture = Path(__file__).parent / "fixtures" / "legacy_v0_1_7"
    shutil.copytree(fixture, vault, dirs_exist_ok=True)
    ontology = vault / "harness" / "references" / "personal-ontology.md"
    ontology.parent.mkdir(parents=True, exist_ok=True)
    ontology.write_text("# 用户自定义本体\n", encoding="utf-8")
    cfg = desktop.DesktopConfig(
        mode=desktop.MODE_CLIENT,
        account="alice",
        local_root=str(vault),
    )
    desktop.save_config(cfg)
    logs: list[str] = []
    monkeypatch.setattr(updater, "ensure_cli_shim", lambda: {"ok": True, "path_error": ""})
    monkeypatch.setattr(service, "_append_log", logs.append)

    entry._desktop_startup()

    assert not (vault / "harness/skills/vault-recording.md").exists()
    assert not (vault / "harness/skills/vault-curation.md").exists()
    assert (vault / "harness/skills/vault-recording/SKILL.md").is_file()
    assert (vault / "harness/skills/vault-curation/references/self-check.md").is_file()
    assert "默认只读写本机金库" in (vault / "AGENTS.md").read_text(encoding="utf-8")
    assert ontology.read_text(encoding="utf-8") == "# 用户自定义本体\n"
    assert any(line.startswith("[startup] repaired_core_files ") for line in logs)


def test_desktop_startup_does_not_poison_uninitialized_vault(
    app_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from server.vault import service

    entry = _load_desktop_entry()
    vault = tmp_path / "vault"
    cfg = desktop.DesktopConfig(
        mode=desktop.MODE_CLIENT,
        account="alice",
        local_root=str(vault),
    )
    desktop.save_config(cfg)
    monkeypatch.setattr(updater, "ensure_cli_shim", lambda: {"ok": True, "path_error": ""})
    monkeypatch.setattr(service, "_append_log", lambda _message: None)

    entry._desktop_startup()

    assert not vault.exists()
    result = desktop.bootstrap_from_config(cfg, softwares=[])
    assert result["ok"] is True
    assert (vault / ".git").exists()


def test_desktop_startup_leaves_non_repo_directory_untouched(
    app_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from server.vault import service

    entry = _load_desktop_entry()
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "existing.txt").write_text("keep me", encoding="utf-8")
    cfg = desktop.DesktopConfig(
        mode=desktop.MODE_CLIENT,
        account="alice",
        local_root=str(vault),
    )
    desktop.save_config(cfg)
    monkeypatch.setattr(updater, "ensure_cli_shim", lambda: {"ok": True, "path_error": ""})
    monkeypatch.setattr(service, "_append_log", lambda _message: None)

    entry._desktop_startup()

    assert [p.name for p in vault.iterdir()] == ["existing.txt"]
    assert (vault / "existing.txt").read_text(encoding="utf-8") == "keep me"


def test_run_dispatches_desktop_startup_only_for_desktop_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import types

    entry = _load_desktop_entry()
    calls: list[str] = []
    monkeypatch.setattr(entry, "_desktop_startup", lambda: calls.append("startup"))
    monkeypatch.setattr(
        "server.vault.desktop.main",
        lambda args: calls.append(f"desktop:{','.join(args)}") or 0,
    )

    assert entry._run([], executable="C:/install/personal-vault.exe") == 0
    assert entry._run(["--headless-status"], executable="C:/install/personal-vault.exe") == 0
    assert calls == ["startup", "desktop:", "startup", "desktop:--headless-status"]

    calls.clear()
    assert entry._run(["--version"], executable="C:/install/harness.exe") == 0
    assert entry._run(["--version"], executable="C:/install/personal-vault.exe") == 0
    assert calls == []

    fake_mcp = types.ModuleType("server.mcp_server.__main__")
    fake_mcp.main = lambda: calls.append("mcp")  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "server.mcp_server.__main__", fake_mcp)
    assert entry._run(["--mcp"], executable="C:/install/personal-vault.exe") == 0
    assert calls == ["mcp"]


def test_user_path_registry_round_trip_in_temp_key(monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name != "nt":
        pytest.skip("仅 Windows 注册表适用")
    import winreg
    import uuid

    key_path = rf"Software\TeamHarnessPathTest-{uuid.uuid4().hex}"
    monkeypatch.setattr(updater, "USER_PATH_KEY", key_path)
    assert updater._read_user_path() == ("", winreg.REG_EXPAND_SZ)

    handle = winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path)
    winreg.CloseKey(handle)
    try:
        updater._write_user_path(r"C:\Existing", winreg.REG_SZ)
        assert updater._read_user_path() == (r"C:\Existing", winreg.REG_SZ)
        updater._write_user_path(r"C:\Existing", winreg.REG_DWORD)
        assert updater._read_user_path() == (r"C:\Existing", winreg.REG_EXPAND_SZ)
    finally:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key_path)


def test_broadcast_environment_change_checks_return_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ctypes
    import types

    sent: list[int] = []

    def fake_send(*_args):
        return sent.pop(0)

    user32 = types.SimpleNamespace(SendMessageTimeoutW=fake_send)
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(user32=user32), raising=False)

    sent[:] = [1]
    updater._broadcast_environment_change()

    sent[:] = [0]
    with pytest.raises(OSError, match="广播失败"):
        updater._broadcast_environment_change()
