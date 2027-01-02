"""Windows 桌面客户端自更新。

职责：查询公开 GitHub Release 清单、校验下载包、暂存新版本、备份旧版本，
并交由隐藏的临时 PowerShell 脚本在当前进程退出后替换程序文件。

边界：
- 只更新 `personal-vault.exe`、`harness.exe` 与 `_internal`，不碰金库目录、profile、缓存。
- 启动时维护 `%USERPROFILE%\\.local\\bin\\harness.cmd`，并将该目录自动写入用户 PATH 与当前进程 PATH。
- 不注册系统计划任务或服务；检查由桌面端应用内调度器触发。
- 不保存私有仓库凭据；公开 Release 使用匿名读取。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from urllib.parse import urlparse
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from server.vault.paths import app_home

APP_VERSION = "0.1.8"
DEFAULT_REPO = "Minsame/TeamHarness"
ASSET_NAME = "personal-vault-windows.zip"
MANIFEST_NAME = "latest.json"
UPDATE_DIRNAME = "update"
EXPECTED_EXE = "personal-vault.exe"
CLI_EXE = "harness.exe"
CLI_SHIM_NAME = "harness.cmd"
CLI_SHIM_DIR = Path.home() / ".local" / "bin"
USER_PATH_KEY = r"Environment"
USER_PATH_VALUE = "Path"
WM_SETTINGCHANGE = 0x001A
HWND_BROADCAST = 0xFFFF
SMTO_ABORTIFHUNG = 0x0002
REQUEST_TIMEOUT = 30
DOWNLOAD_CHUNK = 64 * 1024
MAX_BACKUPS = 2

Opener = Callable[..., Any]
Launcher = Callable[..., subprocess.Popen[Any]]


class UpdaterError(RuntimeError):
    """更新配置、清单、校验或暂存失败。"""


@dataclass(frozen=True)
class ReleaseManifest:
    """Release 清单中可信任的产物描述。"""

    version: str
    release_tag: str
    min_client: str
    asset_name: str
    asset_size: int
    asset_sha256: str
    asset_url: str
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "release_tag": self.release_tag,
            "min_client": self.min_client,
            "asset": {
                "name": self.asset_name,
                "size": self.asset_size,
                "sha256": self.asset_sha256,
                "url": self.asset_url,
            },
            "notes": self.notes,
        }


def eligible_for_update() -> bool:
    """判断当前进程是否可以执行自更新。

    开发环境、`--mcp` stdio 子进程、非 Windows 冻结包不替换自身。
    """

    if os.name != "nt" or not getattr(sys, "frozen", False):
        return False
    return "--mcp" not in sys.argv[1:]


def current_version() -> str:
    """读取当前打包版本；元数据缺失时回退到内置版本。"""

    try:
        from importlib.metadata import version

        value = version("teamharness")
        if value:
            return value
    except Exception:  # noqa: BLE001 - 冻结包可能不含发行元数据
        pass
    return APP_VERSION


def update_repo() -> tuple[str, str]:
    """解析更新仓库 `owner/name`，允许环境变量覆盖默认值。"""

    raw = os.environ.get("HARNESS_UPDATE_REPO", DEFAULT_REPO).strip().rstrip("/")
    match = re.match(r"^([^/\s]+)/([^/\s]+)$", raw)
    if not match:
        raise UpdaterError(f"更新仓库地址不合法：{raw!r}")
    return match.group(1), match.group(2)


def parse_version(text: str) -> tuple[int, int, int]:
    """把语义化版本折成可比较的三元组；预发布后缀不参与主版本比较。"""

    raw = str(text or "").strip().lstrip("vV")
    match = re.search(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?", raw)
    if not match:
        raise UpdaterError(f"版本号不合法：{text!r}")
    major = int(match.group(1))
    minor = int(match.group(2) or 0)
    patch = int(match.group(3) or 0)
    return major, minor, patch


def is_newer(candidate: str, baseline: str) -> bool:
    """候选版本严格高于基线版本。"""

    return parse_version(candidate) > parse_version(baseline)


def _manifest_url() -> str:
    """使用 Release 资产直链读取清单，避免匿名 API 的每小时限流。"""

    owner, name = update_repo()
    return f"https://github.com/{owner}/{name}/releases/latest/download/{MANIFEST_NAME}"


def _system_proxies() -> dict[str, str]:
    """读取标准代理环境变量；被无关变量占用或未设置时回退 Windows 系统代理。"""

    env = urllib.request.getproxies_environment()
    usable = {key: str(env[key]) for key in ("http", "https") if env.get(key)}
    if usable:
        return usable
    if sys.platform == "win32":
        getter = getattr(urllib.request, "getproxies_registry", None)
        if getter is not None:
            registry = getter()
            return {key: str(registry[key]) for key in ("http", "https") if registry.get(key)}
    return {}


def _urlopen(req: urllib.request.Request, timeout: int = REQUEST_TIMEOUT) -> Any:
    proxies = _system_proxies()
    if proxies:
        return urllib.request.build_opener(urllib.request.ProxyHandler(proxies)).open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _request_json(url: str, *, opener: Opener | None = None) -> Any:
    opener = opener or _urlopen
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "TeamHarness-Updater",
        },
        method="GET",
    )
    try:
        with opener(req, timeout=REQUEST_TIMEOUT) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise UpdaterError(f"HTTP {exc.code} 查询更新失败：{detail}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UpdaterError(f"网络查询更新失败：{exc}") from None
    return json.loads(raw) if raw else None


def _manifest_from_data(data: dict[str, Any]) -> ReleaseManifest:
    if not isinstance(data, dict):
        raise UpdaterError("更新清单不是 JSON 对象")
    asset = data.get("asset")
    if not isinstance(asset, dict):
        raise UpdaterError("更新清单缺少 asset 段")
    version = str(data.get("version") or "").strip()
    asset_name = str(asset.get("name") or "").strip()
    asset_size = asset.get("size")
    asset_sha256 = str(asset.get("sha256") or "").strip().lower()
    asset_url = str(asset.get("url") or data.get("asset_url") or "").strip()
    if not version or not asset_name or not asset_url:
        raise UpdaterError("更新清单缺少 version、asset.name 或 asset.url")
    parsed_url = urlparse(asset_url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        raise UpdaterError("更新清单 asset.url 必须是 http/https 链接")
    if not isinstance(asset_size, int) or asset_size <= 0:
        raise UpdaterError("更新清单 asset.size 不合法")
    if not re.fullmatch(r"[0-9a-f]{64}", asset_sha256):
        raise UpdaterError("更新清单 asset.sha256 不是 64 位 SHA256")
    min_client = str(data.get("min_client") or APP_VERSION).strip()
    try:
        parse_version(min_client)
    except UpdaterError:
        raise
    return ReleaseManifest(
        version=version,
        release_tag=str(data.get("release_tag") or "").strip(),
        min_client=min_client,
        asset_name=asset_name,
        asset_size=asset_size,
        asset_sha256=asset_sha256,
        asset_url=asset_url,
        notes=str(data.get("notes") or "").strip(),
    )


def _download(url: str, dest: Path, *, opener: Opener | None = None) -> None:
    opener = opener or _urlopen
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "TeamHarness-Updater", "Accept": "application/octet-stream"},
        method="GET",
    )
    try:
        with opener(req, timeout=REQUEST_TIMEOUT) as resp, dest.open("wb") as out:
            while True:
                chunk = resp.read(DOWNLOAD_CHUNK)
                if not chunk:
                    break
                out.write(chunk)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UpdaterError(f"下载更新包失败：{exc}") from None


def check_for_update(*, enabled: bool, opener: Opener | None = None) -> dict[str, Any]:
    """查询是否存在可更新版本；本函数不下载、不替换文件。"""

    current = current_version()
    if not enabled:
        return {"ok": True, "status": "disabled", "current_version": current, "message": "自动更新已关闭"}
    if not eligible_for_update():
        return {"ok": True, "status": "skipped", "current_version": current, "message": "当前环境不执行自更新"}

    manifest_data = _request_json(_manifest_url(), opener=opener)
    if not isinstance(manifest_data, dict):
        return {"ok": True, "status": "up-to-date", "current_version": current, "message": "暂无公开 Release"}
    manifest = _manifest_from_data(manifest_data)

    if not is_newer(manifest.version, current):
        return {"ok": True, "status": "up-to-date", "current_version": current, "latest_version": manifest.version,
                "message": "当前已是最新版本"}
    if is_newer(manifest.min_client, current):
        return {"ok": True, "status": "incompatible", "current_version": current,
                "latest_version": manifest.version, "message": f"新版本要求客户端不低于 {manifest.min_client}"}

    return {
        "ok": True,
        "status": "update-available",
        "current_version": current,
        "latest_version": manifest.version,
        "manifest": manifest.to_dict(),
        "message": f"发现新版本 {manifest.version}",
    }


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(DOWNLOAD_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _extract_verified(zip_path: Path, dest: Path) -> None:
    with zipfile.ZipFile(zip_path) as archive:
        for entry in archive.infolist():
            name = entry.filename.replace("\\", "/")
            if name.startswith("/") or ".." in Path(name).parts:
                raise UpdaterError(f"更新包包含非法路径：{entry.filename}")
        archive.extractall(dest)
    if not (dest / EXPECTED_EXE).is_file():
        raise UpdaterError("更新包缺少顶层 personal-vault.exe")
    if not (dest / CLI_EXE).is_file():
        raise UpdaterError("更新包缺少顶层 harness.exe")
    if not (dest / "_internal").is_dir():
        raise UpdaterError("更新包缺少顶层 _internal 目录")


def _prune_backups(backup_root: Path) -> None:
    backups = [path for path in backup_root.iterdir() if path.is_dir()] if backup_root.exists() else []
    backups.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    for old in backups[MAX_BACKUPS:]:
        shutil.rmtree(old, ignore_errors=True)


def _backup_current(install_dir: Path, backup_root: Path) -> Path:
    backup_dir = backup_root / datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    backup_dir.mkdir(parents=True, exist_ok=True)
    for name in (EXPECTED_EXE, CLI_EXE, "_internal"):
        source = install_dir / name
        if source.exists():
            shutil.copytree(source, backup_dir / name) if source.is_dir() else shutil.copy2(source, backup_dir / name)
    _prune_backups(backup_root)
    return backup_dir


def _normalize_path_entry(entry: str) -> str:
    value = entry.strip().strip('"')
    if not value:
        return ""
    return os.path.normcase(os.path.normpath(os.path.expandvars(value)))


def _path_contains(raw_path: str, target: Path | str) -> bool:
    wanted = _normalize_path_entry(str(target))
    return any(_normalize_path_entry(part) == wanted for part in raw_path.split(os.pathsep) if part.strip())


def _append_path_entry(raw_path: str, target: Path | str) -> str:
    base = raw_path.rstrip(";")
    return f"{base};{target}" if base.strip() else str(target)


def _read_user_path() -> tuple[str, int]:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, USER_PATH_KEY, 0, winreg.KEY_READ) as key:
            value, value_type = winreg.QueryValueEx(key, USER_PATH_VALUE)
            return str(value), int(value_type)
    except FileNotFoundError:
        return "", winreg.REG_EXPAND_SZ


def _write_user_path(value: str, value_type: int) -> None:
    import winreg

    reg_type = value_type if value_type in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) else winreg.REG_EXPAND_SZ
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, USER_PATH_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, USER_PATH_VALUE, 0, reg_type, value)


def _broadcast_environment_change() -> None:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    result = ctypes.c_size_t()
    user32.SendMessageTimeoutW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPCWSTR,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    user32.SendMessageTimeoutW.restype = ctypes.c_size_t
    sent = user32.SendMessageTimeoutW(
        HWND_BROADCAST,
        WM_SETTINGCHANGE,
        0,
        "Environment",
        SMTO_ABORTIFHUNG,
        5000,
        ctypes.byref(result),
    )
    if not sent:
        raise OSError("SendMessageTimeoutW 广播失败")


def _ensure_user_path(target_dir: Path) -> dict[str, Any]:
    target = str(target_dir)
    updated = False
    configured = False
    error = ""
    try:
        raw, value_type = _read_user_path()
    except OSError as exc:
        error = f"读取用户 PATH 失败：{exc}"
    else:
        configured = _path_contains(raw, target)
        if not configured:
            try:
                raw = _append_path_entry(raw, target)
                _write_user_path(raw, value_type)
                updated = True
                configured = True
            except OSError as exc:
                error = f"写入用户 PATH 失败：{exc}"
        if updated:
            try:
                _broadcast_environment_change()
            except Exception as exc:  # noqa: BLE001 - 注册表已写入，广播失败不撤销
                error = f"广播 PATH 变更失败：{exc}"
    current = os.environ.get("PATH", "")
    process_updated = False
    if not _path_contains(current, target):
        os.environ["PATH"] = _append_path_entry(current, target)
        process_updated = True
    return {
        "user_path_updated": updated,
        "user_path_configured": configured,
        "process_path_updated": process_updated,
        "on_path": _path_contains(os.environ.get("PATH", ""), target),
        "path_error": error,
    }


def ensure_cli_shim(shim_dir: Path | None = None) -> dict[str, Any]:
    """维护 harness.cmd，并把其目录自动写入用户 PATH 与当前进程 PATH。"""
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return {"ok": True, "status": "skipped", "message": "仅 Windows 冻结包需要 CLI 入口"}
    install_dir = Path(sys.executable).resolve().parent
    harness_exe = install_dir / CLI_EXE
    if not harness_exe.is_file():
        return {"ok": True, "status": "missing-cli", "message": f"未找到 {harness_exe}"}
    target_dir = shim_dir or CLI_SHIM_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    shim_path = target_dir / CLI_SHIM_NAME
    content = f'@echo off\r\n"{harness_exe}" %*\r\n'
    previous = (
        shim_path.read_bytes().decode("utf-8", errors="replace")
        if shim_path.is_file()
        else ""
    )
    status = "unchanged" if previous == content else ("updated" if previous else "created")
    if status != "unchanged":
        shim_path.write_text(content, encoding="utf-8", newline="")
    path_state = _ensure_user_path(target_dir)
    return {"ok": True, "status": status, "path": str(shim_path), **path_state}


def _write_pending(update_root: Path, payload: dict[str, Any]) -> Path:
    pending_path = update_root / "pending.json"
    tmp_path = pending_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(pending_path)
    return pending_path


def prepare_update(manifest: ReleaseManifest, *, opener: Opener | None = None, launcher: Launcher | None = None) -> dict[str, Any]:
    """下载并暂存新版本，备份旧版本，生成待执行的替换脚本。"""

    if not eligible_for_update():
        raise UpdaterError("当前环境不允许准备更新包")
    install_dir = Path(sys.executable).resolve().parent
    update_root = app_home() / UPDATE_DIRNAME
    staging_root = update_root / "staging" / manifest.version
    if staging_root.exists():
        shutil.rmtree(staging_root)
    staging_root.mkdir(parents=True, exist_ok=True)

    zip_path = staging_root / ASSET_NAME
    _download(manifest.asset_url, zip_path, opener=opener)
    actual_size = zip_path.stat().st_size
    if actual_size != manifest.asset_size:
        raise UpdaterError(f"更新包大小不匹配：期望 {manifest.asset_size}，实际 {actual_size}")
    if _sha256_file(zip_path) != manifest.asset_sha256:
        raise UpdaterError("更新包 SHA256 校验不通过")

    extracted = staging_root / "extracted"
    _extract_verified(zip_path, extracted)

    backup_root = update_root / "backup"
    backup_dir = _backup_current(install_dir, backup_root)
    payload = {
        "status": "prepared",
        "pid": os.getpid(),
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "install_dir": str(install_dir),
        "backup_dir": str(backup_dir),
        "staging_dir": str(extracted),
        "target_version": manifest.version,
        "current_version": current_version(),
    }
    pending_path = _write_pending(update_root, payload)
    apply_script = update_root / "apply.ps1"
    apply_script.write_text(_apply_script_text(), encoding="utf-8")

    return {
        "ok": True,
        "status": "ready-to-restart",
        "install_dir": str(install_dir),
        "backup_dir": str(backup_dir),
        "apply_script": str(apply_script),
        "pending_path": str(pending_path),
        "target_version": manifest.version,
    }


def _apply_script_text() -> str:
    return """$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$pendingPath = Join-Path $root 'pending.json'
$pending = Get-Content $pendingPath -Raw -Encoding UTF8 | ConvertFrom-Json

$procId = [int]$pending.pid
$deadline = (Get-Date).AddSeconds(30)
while ((Get-Process -Id $procId -ErrorAction SilentlyContinue) -and (Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 200
}

$install = [string]$pending.install_dir
$backup = [string]$pending.backup_dir
$staged = [string]$pending.staging_dir
$exe = Join-Path $install 'personal-vault.exe'
$cli = Join-Path $install 'harness.exe'
$internal = Join-Path $install '_internal'

try {
    Remove-Item $exe -Force -ErrorAction SilentlyContinue
    Remove-Item $cli -Force -ErrorAction SilentlyContinue
    Remove-Item $internal -Recurse -Force -ErrorAction SilentlyContinue
    Copy-Item (Join-Path $staged 'personal-vault.exe') $install -Force
    Copy-Item (Join-Path $staged 'harness.exe') $install -Force
    Copy-Item (Join-Path $staged '_internal') $install -Recurse -Force
    @{ status = 'applied'; applied_at = (Get-Date).ToString('o') } | ConvertTo-Json |
        Set-Content (Join-Path $root 'applied.json') -Encoding UTF8
    Start-Process -FilePath $exe -WorkingDirectory $install
} catch {
    if (Test-Path (Join-Path $backup 'personal-vault.exe')) {
        Remove-Item $exe -Force -ErrorAction SilentlyContinue
        Remove-Item $cli -Force -ErrorAction SilentlyContinue
        Remove-Item $internal -Recurse -Force -ErrorAction SilentlyContinue
        Copy-Item (Join-Path $backup 'personal-vault.exe') $install -Force
        if (Test-Path (Join-Path $backup 'harness.exe')) {
            Copy-Item (Join-Path $backup 'harness.exe') $install -Force
        }
        Copy-Item (Join-Path $backup '_internal') $install -Recurse -Force
    }
    @{ status = 'failed'; error = $_.Exception.Message } | ConvertTo-Json |
        Set-Content (Join-Path $root 'failed.json') -Encoding UTF8
    if (Test-Path $exe) { Start-Process -FilePath $exe -WorkingDirectory $install }
    exit 1
}
"""


def launch_apply(apply_script: str, *, launcher: Launcher | None = None) -> None:
    """以隐藏窗口启动替换脚本；测试可注入 launcher 避免真实进程。"""

    launcher = launcher or subprocess.Popen
    launcher(
        [
            "powershell",
            "-NoProfile",
            "-WindowStyle",
            "Hidden",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            apply_script,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )


def reconcile_startup() -> dict[str, Any]:
    """新进程启动后收口上一次更新；保留备份供人工或回滚使用。"""

    update_root = app_home() / UPDATE_DIRNAME
    pending_path = update_root / "pending.json"
    if not pending_path.is_file():
        return {"ok": True, "status": "no-pending"}
    try:
        pending = json.loads(pending_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "status": "pending-corrupt", "message": str(exc)}

    current = current_version()
    target = str(pending.get("target_version") or "")
    if target and current == target:
        staging = pending.get("staging_dir")
        if staging and Path(staging).is_dir():
            shutil.rmtree(staging, ignore_errors=True)
        pending_path.unlink(missing_ok=True)
        for marker in ("applied.json", "failed.json"):
            (update_root / marker).unlink(missing_ok=True)
        return {"ok": True, "status": "applied", "target_version": target}

    return {"ok": False, "status": "pending-rollback-needed", "current_version": current,
            "target_version": target, "backup_dir": str(pending.get("backup_dir") or "")}


def run_auto_update(config: Any, *, opener: Opener | None = None, launcher: Launcher | None = None) -> dict[str, Any]:
    """调度器调用入口：检查、下载校验、备份并触发替换重启。"""

    enabled = bool(getattr(config, "auto_update_enabled", True))
    checked = check_for_update(enabled=enabled, opener=opener)
    if checked.get("status") != "update-available":
        return checked

    manifest = _manifest_from_data(checked["manifest"])
    prepared = prepare_update(manifest, opener=opener, launcher=launcher)
    launch_apply(prepared["apply_script"], launcher=launcher)
    return {
        "ok": True,
        "status": "restarting",
        "current_version": checked["current_version"],
        "latest_version": checked["latest_version"],
        "message": f"已准备新版本 {checked['latest_version']}，正在退出并重启",
        **prepared,
    }


__all__ = [
    "APP_VERSION",
    "ASSET_NAME",
    "CLI_EXE",
    "CLI_SHIM_NAME",
    "ReleaseManifest",
    "UpdaterError",
    "check_for_update",
    "current_version",
    "eligible_for_update",
    "ensure_cli_shim",
    "is_newer",
    "prepare_update",
    "reconcile_startup",
    "run_auto_update",
]
