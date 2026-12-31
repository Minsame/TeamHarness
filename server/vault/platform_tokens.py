"""本机平台令牌（Gitee/GitHub）的读写与进程环境注入。

职责：维护 %APPDATA%\\harness\\platform.env，提供读取、保存、清除与加载到 os.environ。
导出：PLATFORM_TOKEN_KEYS、PLATFORM_TOKEN_LABELS、platform_env_file、read_platform_tokens、
      save_platform_tokens、clear_platform_tokens、apply_platform_tokens、apply_startup_tokens。
依赖：server.vault.service（路径与环境文件解析）；不负责生成令牌、不写入金库或 desktop.yaml。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from server.vault import service

LOGGER = logging.getLogger(__name__)
PLATFORM_TOKEN_KEYS = service.PLATFORM_TOKEN_KEYS
PLATFORM_TOKEN_LABELS = {"GITEE_TOKEN": "Gitee 令牌", "GITHUB_TOKEN": "GitHub 令牌"}


def _error(message: str) -> Exception:
    from server.vault.desktop import DesktopError

    return DesktopError(message)


def platform_env_file() -> Path:
    """平台令牌本地环境文件路径，与金库和 desktop.yaml 隔离。"""
    return service.platform_env_path()


def read_platform_tokens() -> dict[str, str]:
    """读取已保存的平台令牌（界面遮罩回填用）。"""
    target = platform_env_file()
    values = {key: "" for key in PLATFORM_TOKEN_KEYS}
    try:
        text = target.read_text(encoding="utf-8").lstrip("\ufeff")
    except FileNotFoundError:
        return values
    except OSError as exc:
        raise _error(f"平台令牌读取失败：{target}：{exc}") from exc
    for line in text.splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#") or "=" not in raw:
            continue
        key, value = raw.split("=", 1)
        key = key.strip()
        if key in values:
            values[key] = value.strip()
    return values


def _validate_platform_token(value: str, *, label: str) -> str:
    token = value.strip()
    if any(ch.isspace() or ord(ch) < 32 for ch in token):
        raise _error(f"{label}不能包含空白或控制字符")
    return token


def validate_platform_tokens(
    *, gitee_token: str = "", github_token: str = ""
) -> tuple[str, str]:
    """校验界面输入的令牌，返回去除首尾空白后的值；空串表示留空沿用已有。"""
    gitee = _validate_platform_token(str(gitee_token or ""), label=PLATFORM_TOKEN_LABELS["GITEE_TOKEN"])
    github = _validate_platform_token(str(github_token or ""), label=PLATFORM_TOKEN_LABELS["GITHUB_TOKEN"])
    return gitee, github


def save_platform_tokens(
    *,
    gitee_token: str = "",
    github_token: str = "",
) -> Path | None:
    """保存平台令牌到本机 platform.env；留空沿用已有值，保存后立即注入进程环境。"""
    next_values = read_platform_tokens()
    gitee, github = validate_platform_tokens(gitee_token=gitee_token, github_token=github_token)
    for key, value in (("GITEE_TOKEN", gitee), ("GITHUB_TOKEN", github)):
        if value:
            next_values[key] = value
    if not any(next_values.get(key, "").strip() for key in PLATFORM_TOKEN_KEYS):
        return None
    target = platform_env_file()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        lines = [f"{key}={next_values[key]}" for key in PLATFORM_TOKEN_KEYS if next_values.get(key, "").strip()]
        tmp = target.with_suffix(".env.tmp")
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        tmp.replace(target)
        try:
            os.chmod(target, 0o600)
        except OSError as exc:
            LOGGER.debug("chmod platform.env failed: %s", exc)
    except OSError as exc:
        raise _error(f"平台令牌写入失败：{target}：{exc}") from exc
    try:
        service.apply_platform_env(target)
    except service.ServiceError as exc:
        raise _error(f"平台令牌加载失败：{exc}") from exc
    return target


def clear_platform_tokens() -> bool:
    """删除本机保存的平台令牌，并清除当前进程中的令牌变量。"""
    target = platform_env_file()
    removed = False
    try:
        target.unlink()
        removed = True
    except FileNotFoundError:
        removed = False
    except OSError as exc:
        raise _error(f"平台令牌清除失败：{target}：{exc}") from exc
    for key in PLATFORM_TOKEN_KEYS:
        os.environ.pop(key, None)
    return removed


def apply_platform_tokens() -> int:
    """启动或运行前加载已保存的平台令牌到进程环境。"""
    try:
        return service.apply_platform_env()
    except service.ServiceError as exc:
        raise _error(str(exc)) from exc


def apply_startup_tokens() -> None:
    """桌面入口启动时加载已保存令牌，失败只记日志不阻断启动。"""
    from server.vault.desktop import DesktopError

    try:
        apply_platform_tokens()
    except DesktopError as exc:
        service._append_log(f"[startup] platform_tokens_failed {exc}")
