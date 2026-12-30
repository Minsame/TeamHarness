"""个人金库桌面端后台生命周期管理（应用内调度 + 托盘）。

职责：启动/停止调度器与托盘、处理显示/隐藏/退出；
不负责界面布局、配置读取细节和业务同步/夜间逻辑。
"""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from typing import Any, Callable

from server.vault import desktop, desktop_tray
from server.vault.desktop_scheduler import DesktopScheduler


class DesktopBackground:
    """管理单窗口运行期间的应用内调度器与托盘。"""

    def __init__(
        self,
        root: tk.Tk,
        *,
        enabled: bool,
        get_config: Callable[[], desktop.DesktopConfig | None],
        result_queue: queue.Queue[dict[str, Any]],
        actions: dict[str, Callable[[], None]],
        on_tray_unavailable: Callable[[], None],
    ) -> None:
        self.root = root
        self.enabled = bool(enabled)
        self._get_config = get_config
        self._queue = result_queue
        self._actions = dict(actions)
        self._on_tray_unavailable = on_tray_unavailable
        self._lock = threading.Lock()
        self._scheduler: DesktopScheduler | None = None
        self._tray: desktop_tray.DesktopTray | None = None
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def tray_available(self) -> bool:
        return desktop_tray.tray_available()

    def restart(self) -> None:
        if not self.enabled:
            return
        self._stop_scheduler()
        cfg = self._get_config()
        if cfg and cfg.onboarding_completed and desktop.vault_root_of(cfg).is_dir():
            scheduler = DesktopScheduler(cfg, on_result=self._queue.put)
            with self._lock:
                self._scheduler = scheduler
            scheduler.start()
        self._sync_tray()

    def _stop_scheduler(self) -> None:
        with self._lock:
            scheduler = self._scheduler
            self._scheduler = None
        if scheduler is not None:
            scheduler.stop(timeout=1.0)

    def _sync_tray(self) -> None:
        self._stop_tray()
        cfg = self._get_config()
        if (
            not self.enabled
            or self._closed
            or not desktop_tray.tray_available()
            or cfg is None
            or not cfg.onboarding_completed
        ):
            return
        tray = desktop_tray.DesktopTray(
            {
                "show": lambda: self.call_on_ui(self.show_window),
                "hide": lambda: self.call_on_ui(self.hide_to_tray),
                "sync": lambda: self.call_on_ui(self._actions["sync"]),
                "nightly": lambda: self.call_on_ui(self._actions["nightly"]),
                "quit": lambda: self.call_on_ui(self.shutdown),
            },
            server_mode=(cfg.mode == desktop.MODE_SERVER),
        )
        if tray.start():
            with self._lock:
                self._tray = tray

    def _stop_tray(self) -> None:
        with self._lock:
            tray = self._tray
            self._tray = None
        if tray is not None:
            tray.stop()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            scheduler = self._scheduler
        if scheduler is not None:
            return scheduler.status()
        cfg = self._get_config()
        return {
            "running": False,
            "mode": cfg.mode if cfg else "",
            "next_run_at": "",
            "next_run_label": "",
            "last_result": None,
            "last_error": "",
        }

    def set_tooltip(self, text: str) -> None:
        with self._lock:
            tray = self._tray
        if tray is not None:
            tray.set_tooltip(text)

    def call_on_ui(self, action: Callable[[], None]) -> None:
        if self._closed:
            return
        try:
            self.root.after(0, action)
        except tk.TclError:
            pass

    def show_window(self) -> None:
        if self._closed:
            return
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        except tk.TclError:
            pass

    def hide_to_tray(self) -> None:
        with self._lock:
            tray = self._tray
        if tray is None:
            self._on_tray_unavailable()
            return
        self.root.withdraw()

    def shutdown(self) -> None:
        """完全退出：停止应用内调度与托盘并销毁主窗口。"""
        if self._closed:
            return
        self._closed = True
        self._stop_scheduler()
        self._stop_tray()
        try:
            self.root.destroy()
        except tk.TclError:
            pass


__all__ = ["DesktopBackground"]