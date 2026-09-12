"""Windows 系统托盘 GUI（pystray + Pillow）。

对应阶段5：Windows 托盘 GUI 完整版，启动后显示托盘图标 + 右键菜单。

菜单结构：
- 打开 Web UI      → 浏览器打开 http://localhost:PORT
- 启动服务          → DesktopRuntime.start()
- 停止服务          → DesktopRuntime.stop()
- ──────────────
- 开机自启动 [✓]   → 切换注册表 Run\\TeamHarness
- 服务状态：运行中  → 显示当前状态（只读）
- ──────────────
- 关于              → 弹窗显示版本信息
- 退出              → 停止服务 + 退出托盘

依赖：
- pystray：系统托盘库（跨平台，Windows 用 Win32 API）
- Pillow：图标生成
- 缺失时降级为 headless 模式（仅 runtime，无托盘，CI/调试用）
"""

from __future__ import annotations

import logging
import threading
import time
import webbrowser
from dataclasses import dataclass
from typing import Any

from server.desktop.autostart import (
    is_autostart_enabled,
    is_supported as autostart_supported,
    toggle_autostart,
)
from server.desktop.icon import make_icon
from server.desktop.runtime import DesktopRuntime, DesktopRuntimeConfig, RuntimeStatus

logger = logging.getLogger(__name__)


# 服务状态 → 托盘图标状态映射
def _map_status_to_icon_state(status: RuntimeStatus) -> str:
    if status.error:
        return "error"
    if status.starting:
        return "starting"
    if status.started:
        return "running"
    return "stopped"


# 服务状态 → 中文描述
def _status_text(status: RuntimeStatus) -> str:
    if status.error:
        return f"错误：{status.error}"
    if status.starting:
        return "启动中…"
    if status.started:
        uptime = int(status.uptime_seconds)
        return f"运行中（{uptime}s）"
    return "已停止"


# ---------------------------------------------------------------------------
# 菜单项
# ---------------------------------------------------------------------------


@dataclass
class TrayMenuConfig:
    """托盘菜单配置（便于测试断言菜单结构）。"""

    show_open_browser: bool = True
    show_start: bool = True
    show_stop: bool = True
    show_autostart: bool = True
    show_auto_connect: bool = True
    show_about: bool = True
    show_quit: bool = True


# ---------------------------------------------------------------------------
# TrayGUI
# ---------------------------------------------------------------------------


class TrayGUI:
    """系统托盘 GUI。

    使用：
        gui = TrayGUI()  # 默认配置
        gui.run()        # 阻塞主线程，直到用户点击退出

    或非阻塞：
        gui = TrayGUI()
        gui.start()      # 后台线程运行托盘
        ...
        gui.stop()       # 优雅退出
    """

    def __init__(
        self,
        runtime: DesktopRuntime | None = None,
        *,
        config: DesktopRuntimeConfig | None = None,
        menu_config: TrayMenuConfig | None = None,
    ) -> None:
        self.runtime = runtime or DesktopRuntime(config)
        self.menu_config = menu_config or TrayMenuConfig()
        self._icon: Any = None  # pystray.Icon 实例
        self._status_thread: threading.Thread | None = None
        self._running = False
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    def run(self) -> None:
        """阻塞运行托盘（主线程）。"""
        self._setup_icon()
        if self._icon is None:
            # pystray 缺失，降级为 headless 模式
            logger.warning("pystray 未安装，降级为 headless 模式（无托盘）")
            self.runtime.start()
            try:
                while self._running or True:
                    time.sleep(60)
            except KeyboardInterrupt:
                self.runtime.stop()
            return

        # 启动服务（托盘显示后立即启动）
        self.runtime.start()

        # 启动状态轮询线程
        self._start_status_thread()

        # 阻塞主线程运行托盘
        self._running = True
        try:
            self._icon.run()
        finally:
            self._running = False
            self.runtime.stop()
            if self._status_thread and self._status_thread.is_alive():
                self._status_thread.join(timeout=2.0)

    def start(self) -> None:
        """非阻塞运行托盘（后台线程）。

        适用于测试场景，生产建议用 run() 阻塞主线程。
        """
        self._setup_icon()
        if self._icon is None:
            logger.warning("pystray 未安装，headless 模式启动 runtime")
            self.runtime.start()
            return

        self.runtime.start()
        self._start_status_thread()
        self._running = True
        # pystray.Icon.run 是阻塞调用，放到后台线程
        self._icon_thread = threading.Thread(
            target=self._icon.run,
            name="teamharness-tray-icon",
            daemon=True,
        )
        self._icon_thread.start()

    def stop(self) -> None:
        """停止托盘 + 停止服务。"""
        self._running = False
        self.runtime.stop()
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:  # noqa: BLE001
                pass
        if self._status_thread and self._status_thread.is_alive():
            self._status_thread.join(timeout=2.0)

    # ------------------------------------------------------------------
    # 菜单构建
    # ------------------------------------------------------------------

    def build_menu(self) -> list[Any]:
        """构建托盘右键菜单（pystray.MenuItem 列表）。

        便于测试：返回 MenuItem 列表，可断言菜单项文本与回调。
        """
        MenuItem = _import_menu_item()
        if MenuItem is None:
            return []

        items: list[Any] = []
        status = self.runtime.get_status()

        # 打开 Web UI
        if self.menu_config.show_open_browser:
            items.append(
                MenuItem("打开 Web UI", self._on_open_browser, default=True)
            )

        # 启动服务
        if self.menu_config.show_start:
            items.append(
                MenuItem(
                    "启动服务",
                    self._on_start,
                    enabled=not status.started and not status.starting,
                )
            )

        # 停止服务
        if self.menu_config.show_stop:
            items.append(
                MenuItem(
                    "停止服务",
                    self._on_stop,
                    enabled=status.started,
                )
            )

        # 分隔符
        if any([self.menu_config.show_start, self.menu_config.show_stop,
                self.menu_config.show_open_browser]) and any([
            self.menu_config.show_autostart, self.menu_config.show_about,
            self.menu_config.show_quit
        ]):
            items.append(_make_separator())

        # 开机自启动
        if self.menu_config.show_autostart:
            autostart_enabled = is_autostart_enabled().enabled if autostart_supported() else False
            items.append(
                MenuItem(
                    "开机自启动",
                    self._on_toggle_autostart,
                    checked=lambda _: autostart_enabled,
                )
            )

        # 自动接入 Agent 软件
        if self.menu_config.show_auto_connect:
            items.append(
                MenuItem("自动接入 Agent", self._on_auto_connect)
            )

        # 服务状态（只读显示）
        items.append(
            MenuItem(f"服务状态：{_status_text(status)}", None, enabled=False)
        )

        # 分隔符
        if self.menu_config.show_about or self.menu_config.show_quit:
            items.append(_make_separator())

        # 关于
        if self.menu_config.show_about:
            items.append(MenuItem("关于 TeamHarness", self._on_about))

        # 退出
        if self.menu_config.show_quit:
            items.append(MenuItem("退出", self._on_quit))

        return items

    # ------------------------------------------------------------------
    # 菜单回调
    # ------------------------------------------------------------------

    def _on_open_browser(self, _icon=None, _item=None) -> None:
        """打开 Web UI 浏览器。"""
        status = self.runtime.get_status()
        if status.started:
            webbrowser.open(status.url)
        else:
            logger.warning("服务未启动，无法打开 Web UI")

    def _on_start(self, _icon=None, _item=None) -> None:
        """启动服务。"""
        self.runtime.start()

    def _on_stop(self, _icon=None, _item=None) -> None:
        """停止服务。"""
        self.runtime.stop()

    def _on_toggle_autostart(self, _icon=None, _item=None) -> None:
        """切换开机自启动开关。"""
        if not autostart_supported():
            logger.warning("当前平台不支持开机自启动")
            return

        import sys

        # 用 sys.executable 作为可执行路径（打包后是 .exe，开发环境是 python.exe）
        # 开发环境下应额外传 __main__ 模块路径
        executable = sys.executable
        args: tuple[str, ...] = ()
        if not executable.endswith(".exe"):
            # 开发环境：python.exe -m server.desktop.tray
            args = ("-m", "server.desktop.tray")

        result = toggle_autostart(executable, *args)
        if not result.ok:
            logger.error("切换开机自启动失败: %s", result.error)

    def _on_auto_connect(self, _icon=None, _item=None) -> None:
        """自动探测本机 agent 软件并写入 MCP 配置。"""
        from server.desktop.auto_connect import auto_connect_agents

        status = self.runtime.get_status()
        server_url = status.url if status.started else f"http://{self.runtime.config.host}:{self.runtime.config.port}"

        import sys
        results = auto_connect_agents(
            server_url=server_url,
            exe_path=sys.executable,
        )

        if not results:
            _show_message_box(
                "自动接入 Agent",
                "未检测到本机已安装的 AI coding 软件。\n"
                "支持自动接入：Trae / Claude Code / Cursor / Windsurf",
            )
            return

        ok_list = [r for r in results if r.ok]
        skip_list = [r for r in results if r.skipped]
        lines = [f"检测到 {len(results)} 个软件：\n"]
        for r in results:
            mark = "✓" if r.ok else ("−" if r.skipped else "✗")
            lines.append(f"  {mark} {r.software_name}: {r.message}")
        lines.append(f"\n成功接入 {len(ok_list)} 个，跳过 {len(skip_list)} 个")
        _show_message_box("自动接入 Agent", "\n".join(lines))

    def _on_about(self, _icon=None, _item=None) -> None:
        """关于对话框。"""
        try:
            from server.deploy.config import CURRENT_VERSION

            version = CURRENT_VERSION
        except ImportError:
            version = "unknown"

        message = (
            f"TeamHarness 桌面端\\n"
            f"版本：{version}\\n"
            f"项目：https://github.com/Minsame/TeamHarness\\n"
            f"\\n"
            f"内嵌 FastAPI + All-in-One 运行时\\n"
            f"Web UI：http://{self.runtime.config.host}:{self.runtime.config.port}"
        )
        _show_message_box("关于 TeamHarness", message)

    def _on_quit(self, _icon=None, _item=None) -> None:
        """退出：停止服务 + 停止托盘。"""
        self.stop()

    # ------------------------------------------------------------------
    # 图标管理
    # ------------------------------------------------------------------

    def _setup_icon(self) -> None:
        """初始化 pystray.Icon 实例。"""
        pystray = _import_pystray()
        if pystray is None:
            self._icon = None
            return

        Icon = pystray.Icon
        Menu = pystray.Menu
        initial_icon = make_icon("stopped")
        if initial_icon is None:
            # Pillow 缺失，pystray 用默认图标
            initial_icon = None

        self._icon = Icon(
            name="TeamHarness",
            icon=initial_icon,
            title="TeamHarness 桌面端",
            menu=Menu(*self.build_menu()),
        )

    def update_icon(self) -> None:
        """根据当前服务状态更新托盘图标与菜单。"""
        if self._icon is None:
            return

        status = self.runtime.get_status()
        icon_state = _map_status_to_icon_state(status)
        new_icon = make_icon(icon_state)

        # pystray.Icon.icon = new_icon 更新图标
        try:
            if new_icon is not None:
                self._icon.icon = new_icon
            # 更新菜单（重新构建）
            if hasattr(self._icon, "menu"):
                from pystray import Menu  # type: ignore[import-not-found]
                self._icon.menu = Menu(*self.build_menu())
                if hasattr(self._icon, "update_menu"):
                    self._icon.update_menu()
        except Exception as exc:  # noqa: BLE001
            logger.debug("更新托盘图标/菜单失败: %s", exc)

    def _start_status_thread(self) -> None:
        """启动后台状态轮询线程。"""
        self._status_thread = threading.Thread(
            target=self._status_loop,
            name="teamharness-tray-status",
            daemon=True,
        )
        self._status_thread.start()

    def _status_loop(self) -> None:
        """每 2 秒轮询一次 runtime 状态，更新图标。"""
        while self._running:
            try:
                self.update_icon()
            except Exception as exc:  # noqa: BLE001
                logger.debug("状态轮询更新失败: %s", exc)
            time.sleep(2.0)


# ---------------------------------------------------------------------------
# pystray 依赖解析（缺失时降级）
# ---------------------------------------------------------------------------


def _import_pystray() -> Any:
    """延迟 import pystray，缺失返回 None。"""
    try:
        import pystray  # type: ignore[import-not-found]
        return pystray
    except ImportError:
        return None


def _import_menu_item() -> Any:
    """延迟 import pystray.MenuItem，缺失返回 None。"""
    pystray = _import_pystray()
    if pystray is None:
        return None
    return pystray.MenuItem


def _make_separator() -> Any:
    """创建分隔符菜单项。"""
    pystray = _import_pystray()
    if pystray is None:
        return None
    # pystray 用 None 作为分隔符
    return None


def _show_message_box(title: str, message: str) -> None:
    """跨平台消息框（Windows 用 ctypes MessageBoxW）。"""
    try:
        if __import__("sys").platform == "win32":
            import ctypes

            # MB_OK = 0x0, MB_ICONINFORMATION = 0x40
            ctypes.windll.user32.MessageBoxW(0, message, title, 0x40)
        else:
            # 非 Windows：用 logging 输出
            logger.info("%s: %s", title, message)
    except Exception as exc:  # noqa: BLE001
        logger.warning("显示消息框失败: %s", exc)


# ---------------------------------------------------------------------------
# 入口（python -m server.desktop.tray）
# ---------------------------------------------------------------------------


def main() -> int:
    """托盘 GUI 入口：阻塞运行直到用户退出。"""
    import argparse

    parser = argparse.ArgumentParser(
        prog="teamharness-desktop",
        description="TeamHarness Windows 托盘 GUI",
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听地址")
    parser.add_argument("--port", type=int, default=8080, help="监听端口")
    parser.add_argument("--data-dir", default=None, help="数据目录")
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="不自动打开浏览器",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="无 GUI 模式（仅启动服务，无托盘，CI/调试用）",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    )

    config = DesktopRuntimeConfig(
        host=args.host,
        port=args.port,
        data_dir=__import__("pathlib").Path(args.data_dir) if args.data_dir else None,
        auto_open_browser=not args.no_browser,
    )

    if args.headless:
        # 无 GUI 模式：仅启动 runtime，阻塞主线程
        rt = DesktopRuntime(config)
        rt.start()
        logger.info("headless 模式启动，按 Ctrl+C 退出")
        try:
            while True:
                time.sleep(60)
        except KeyboardInterrupt:
            rt.stop()
        return 0

    gui = TrayGUI(config=config)
    gui.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
