"""个人金库桌面端托盘图标封装（pystray + Pillow）。

职责：展示托盘图标和菜单，把点击动作转交给桌面主程序；
不负责业务逻辑和调度；pystray/Pillow 缺失时返回不可用并由主程序降级。
"""

from __future__ import annotations

import threading
from typing import Any, Callable


def tray_available() -> bool:
    """检查托盘依赖是否可用。"""
    try:
        import pystray  # noqa: F401
        from PIL import Image  # noqa: F401
        from server.desktop.icon import make_icon  # noqa: F401
    except Exception:  # noqa: BLE001 - 可选依赖缺失时降级为无托盘
        return False
    return True


def menu_entries(server_mode: bool = False) -> list[dict[str, str]]:
    """返回托盘菜单定义，便于无界面测试断言顺序和文案。"""
    entries: list[dict[str, str]] = [
        {"id": "show", "label": "打开主界面"},
        {"id": "hide", "label": "隐藏到托盘"},
        {"id": "sync", "label": "立即同步"},
    ]
    if server_mode:
        entries.append({"id": "nightly", "label": "立即夜间整理"})
    entries.extend([
        {"id": "separator", "label": ""},
        {"id": "status", "label": "后台调度运行中；退出会停止任务"},
        {"id": "separator", "label": ""},
        {"id": "quit", "label": "退出并停止后台任务"},
    ])
    return entries


class DesktopTray:
    """pystray 托盘封装；start 失败返回 False，由调用方降级。"""

    def __init__(
        self,
        actions: dict[str, Callable[[], None]],
        *,
        server_mode: bool = False,
    ) -> None:
        self._actions = dict(actions)
        self._server_mode = bool(server_mode)
        self._icon: Any = None
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        if self._icon is not None:
            return True
        try:
            import pystray
            from server.desktop.icon import make_icon
        except Exception:  # noqa: BLE001 - 托盘不可用时主程序仍可运行窗口
            return False

        items: list[Any] = []
        for entry in menu_entries(self._server_mode):
            kind = entry["id"]
            if kind == "separator":
                items.append(pystray.Menu.SEPARATOR)
                continue
            if kind == "status":
                items.append(pystray.MenuItem(entry["label"], None, enabled=False))
                continue
            action = self._actions.get(kind)
            if action is None:
                continue
            items.append(
                pystray.MenuItem(
                    entry["label"],
                    self._wrap(action),
                    default=(kind == "show"),
                )
            )

        icon = pystray.Icon(
            "personal-vault",
            make_icon("running"),
            "个人金库",
            pystray.Menu(*items),
        )
        self._icon = icon
        self._thread = threading.Thread(
            target=icon.run,
            name="personal-vault-tray",
            daemon=True,
        )
        self._thread.start()
        return True

    @staticmethod
    def _wrap(action: Callable[[], None]) -> Callable[[Any, Any], None]:
        def _handler(_icon: Any = None, _item: Any = None) -> None:
            action()

        return _handler

    def set_tooltip(self, text: str) -> None:
        icon = self._icon
        if icon is None:
            return
        try:
            icon.title = text
        except Exception:  # noqa: BLE001 - 托盘不支持标题更新时忽略
            pass

    def stop(self) -> None:
        icon = self._icon
        self._icon = None
        if icon is not None:
            try:
                icon.stop()
            except Exception:  # noqa: BLE001 - 退出阶段托盘停止失败不应阻塞退出
                pass
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)


__all__ = ["DesktopTray", "menu_entries", "tray_available"]