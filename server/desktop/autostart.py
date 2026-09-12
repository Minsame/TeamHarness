"""Windows 开机自启动管理（注册表 HKCU\\...\\Run）。

对应阶段5：Windows 托盘 GUI 完整版，用户勾选"开机自启动"后写入注册表。

实现：
- HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run\\TeamHarness
- 值为可执行文件完整路径 + 启动参数
- 仅 Windows 平台可用，其他平台返回 unsupported=False 但不抛异常

跨平台兼容：
- winreg 是 Windows 标准库，Linux/macOS 无法 import
- 非运行时探测：用 sys.platform 判定，非 Windows 不尝试 import winreg
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


# 注册表 Run 键路径（HKCU 当前用户，无需管理员权限）
_AUTOSTART_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_AUTOSTART_VALUE_NAME = "TeamHarness"


@dataclass
class AutostartResult:
    """自启动操作结果。"""

    ok: bool
    enabled: bool  # 操作后状态（True=已启用 / False=已禁用）
    supported: bool = True  # 平台是否支持
    error: str = ""


def is_supported() -> bool:
    """当前平台是否支持开机自启动管理。"""
    return sys.platform == "win32"


def is_autostart_enabled() -> AutostartResult:
    """查询开机自启动是否已启用。

    返回 AutostartResult：
    - supported=False：非 Windows 平台
    - ok=True, enabled=True：已启用，值存在且指向可执行文件
    - ok=True, enabled=False：未启用（值不存在）
    - ok=False：查询异常（如权限不足），error 字段含错误信息
    """
    if not is_supported():
        return AutostartResult(ok=True, enabled=False, supported=False)

    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, _AUTOSTART_KEY, 0, winreg.KEY_READ
        ) as key:
            value, _ = winreg.QueryValueEx(key, _AUTOSTART_VALUE_NAME)
            return AutostartResult(ok=True, enabled=bool(value))
    except FileNotFoundError:
        return AutostartResult(ok=True, enabled=False)
    except OSError as exc:
        logger.warning("查询开机自启动状态失败: %s", exc)
        return AutostartResult(ok=False, enabled=False, error=str(exc))


def enable_autostart(executable: str | os.PathLike[str], *args: str) -> AutostartResult:
    """启用开机自启动。

    executable：可执行文件完整路径
    args：启动参数（如 --headless）

    返回 AutostartResult：
    - supported=False：非 Windows
    - ok=True, enabled=True：写入成功
    - ok=False, error=...：写入失败
    """
    if not is_supported():
        return AutostartResult(ok=False, enabled=False, supported=False)

    exe_path = str(Path(executable).resolve())
    # 路径含空格时必须用引号包裹
    if " " in exe_path:
        exe_path = f'"{exe_path}"'
    cmd = " ".join([exe_path, *args]) if args else exe_path

    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            _AUTOSTART_KEY,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.SetValueEx(key, _AUTOSTART_VALUE_NAME, 0, winreg.REG_SZ, cmd)
        logger.info("开机自启动已启用: %s", cmd)
        return AutostartResult(ok=True, enabled=True)
    except OSError as exc:
        logger.warning("启用开机自启动失败: %s", exc)
        return AutostartResult(ok=False, enabled=False, error=str(exc))


def disable_autostart() -> AutostartResult:
    """禁用开机自启动（删除注册表值）。"""
    if not is_supported():
        return AutostartResult(ok=True, enabled=False, supported=False)

    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            _AUTOSTART_KEY,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.DeleteValue(key, _AUTOSTART_VALUE_NAME)
        logger.info("开机自启动已禁用")
        return AutostartResult(ok=True, enabled=False)
    except FileNotFoundError:
        # 值不存在视为已禁用
        return AutostartResult(ok=True, enabled=False)
    except OSError as exc:
        logger.warning("禁用开机自启动失败: %s", exc)
        return AutostartResult(ok=False, enabled=True, error=str(exc))


def toggle_autostart(executable: str | os.PathLike[str], *args: str) -> AutostartResult:
    """切换开机自启动状态（已启用→禁用，未启用→启用）。"""
    current = is_autostart_enabled()
    if not current.supported:
        return current
    if current.enabled:
        return disable_autostart()
    return enable_autostart(executable, *args)


def get_autostart_command() -> str | None:
    """读取已注册的自启动命令字符串（调试用）。

    返回注册表 Run\\TeamHarness 的原始值；未启用或非 Windows 返回 None。
    """
    if not is_supported():
        return None
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, _AUTOSTART_KEY, 0, winreg.KEY_READ
        ) as key:
            value, _ = winreg.QueryValueEx(key, _AUTOSTART_VALUE_NAME)
            return str(value)
    except (FileNotFoundError, OSError):
        return None


# ---------------------------------------------------------------------------
# Stub：非 Windows 平台调用不抛异常
# ---------------------------------------------------------------------------


class _UnsupportedAutostartStub:
    """非 Windows 平台的占位实现，所有方法返回 supported=False。"""

    def is_supported(self) -> bool:
        return False

    def is_autostart_enabled(self) -> AutostartResult:
        return AutostartResult(ok=True, enabled=False, supported=False)

    def enable_autostart(self, *args: Any, **kwargs: Any) -> AutostartResult:
        return AutostartResult(ok=False, enabled=False, supported=False)

    def disable_autostart(self) -> AutostartResult:
        return AutostartResult(ok=True, enabled=False, supported=False)

    def get_autostart_command(self) -> None:
        return None
