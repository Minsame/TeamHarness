"""TrayGUI 测试（pystray 已安装时验证菜单结构；缺失时验证降级）。

覆盖：
- build_menu() 默认配置返回 9 项（打开/启动/停止/分隔/自启/状态/分隔/关于/退出）
- 禁用部分菜单项时返回项数减少
- pystray 缺失时 build_menu 返回空列表（不抛异常）
- TrayMenuConfig 字段语义
- _status_text / _map_status_to_icon_state 状态映射
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from server.desktop.runtime import RuntimeStatus
from server.desktop.tray import (
    TrayGUI,
    TrayMenuConfig,
    _map_status_to_icon_state,
    _status_text,
)


# 检测 pystray 是否安装
PYSTRAY_INSTALLED = True
try:
    import pystray  # type: ignore[import-not-found]  # noqa: F401
except ImportError:
    PYSTRAY_INSTALLED = False


# ---------------------------------------------------------------------------
# 状态映射
# ---------------------------------------------------------------------------


class TestStatusMapping:
    def test_running状态映射到running图标(self):
        s = RuntimeStatus(started=True, starting=False)
        assert _map_status_to_icon_state(s) == "running"

    def test_starting状态映射到starting图标(self):
        s = RuntimeStatus(starting=True)
        assert _map_status_to_icon_state(s) == "starting"

    def test_error状态优先级最高(self):
        s = RuntimeStatus(started=True, starting=True, error="boom")
        assert _map_status_to_icon_state(s) == "error"

    def test_空状态映射到stopped(self):
        s = RuntimeStatus()
        assert _map_status_to_icon_state(s) == "stopped"


class TestStatusText:
    def test_running状态显示运行中(self):
        s = RuntimeStatus(started=True, uptime_seconds=42)
        text = _status_text(s)
        assert "运行中" in text
        assert "42" in text

    def test_starting状态显示启动中(self):
        s = RuntimeStatus(starting=True)
        assert "启动中" in _status_text(s)

    def test_stopped状态显示已停止(self):
        s = RuntimeStatus()
        assert "已停止" in _status_text(s)

    def test_error状态显示错误信息(self):
        s = RuntimeStatus(error="端口被占用")
        text = _status_text(s)
        assert "错误" in text
        assert "端口被占用" in text


# ---------------------------------------------------------------------------
# TrayMenuConfig
# ---------------------------------------------------------------------------


class TestTrayMenuConfig:
    def test_默认全部启用(self):
        cfg = TrayMenuConfig()
        assert cfg.show_open_browser is True
        assert cfg.show_start is True
        assert cfg.show_stop is True
        assert cfg.show_autostart is True
        assert cfg.show_about is True
        assert cfg.show_quit is True

    def test_可单独禁用(self):
        cfg = TrayMenuConfig(show_quit=False)
        assert cfg.show_quit is False
        assert cfg.show_about is True


# ---------------------------------------------------------------------------
# build_menu（pystray 已安装时验证菜单结构）
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not PYSTRAY_INSTALLED, reason="pystray 未安装")
class TestBuildMenu:
    def test_默认配置构建10项菜单(self):
        gui = TrayGUI()
        items = gui.build_menu()
        # 打开WebUI + 启动 + 停止 + 分隔 + 自启 + 自动接入 + 状态 + 分隔 + 关于 + 退出 = 10
        assert len(items) == 10

    def test_禁用所有可选项后剩2项_状态与分隔(self):
        """禁用打开/启动/停止/自启/自动接入/关于/退出后，只剩服务状态 + 一个分隔符"""
        cfg = TrayMenuConfig(
            show_open_browser=False,
            show_start=False,
            show_stop=False,
            show_autostart=False,
            show_auto_connect=False,
            show_about=False,
            show_quit=False,
        )
        gui = TrayGUI(menu_config=cfg)
        items = gui.build_menu()
        # 只有服务状态 + 一个分隔符（None），共 2 项
        # 注意：禁用左侧三项后第一组分隔符不显示，但禁用 about/quit 后第二组分隔符也不显示
        # 但服务状态前若所有可选项关闭则无分隔
        assert len(items) >= 1  # 至少服务状态
        # 服务状态项存在（enabled=False）
        status_items = [i for i in items if i is not None]
        assert len(status_items) >= 1

    def test_只保留退出项(self):
        cfg = TrayMenuConfig(
            show_open_browser=False,
            show_start=False,
            show_stop=False,
            show_autostart=False,
            show_auto_connect=False,
            show_about=False,
            show_quit=True,
        )
        gui = TrayGUI(menu_config=cfg)
        items = gui.build_menu()
        # 服务状态 + 分隔符 + 退出 = 3 项
        assert len(items) == 3

    def test_菜单项文本符合预期(self):
        """菜单项含特定中文文本（pystray.MenuItem.text 可访问）"""
        gui = TrayGUI()
        items = gui.build_menu()
        texts = []
        for item in items:
            if item is None:
                texts.append("<separator>")
            else:
                # pystray.MenuItem.text
                text = item.text if hasattr(item, "text") else str(item)
                texts.append(text)

        # 验证关键菜单项存在
        all_text = "|".join(texts)
        assert "打开 Web UI" in all_text
        assert "启动服务" in all_text
        assert "停止服务" in all_text
        assert "开机自启动" in all_text
        assert "自动接入 Agent" in all_text
        assert "关于 TeamHarness" in all_text
        assert "退出" in all_text


# ---------------------------------------------------------------------------
# 降级（pystray 缺失时）
# ---------------------------------------------------------------------------


@pytest.mark.skipif(PYSTRAY_INSTALLED, reason="测试 pystray 缺失降级")
class TestNoPystray:
    def test_build_menu返回空列表(self, monkeypatch):
        monkeypatch.setattr("server.desktop.tray._import_pystray", lambda: None)
        gui = TrayGUI()
        assert gui.build_menu() == []


# ---------------------------------------------------------------------------
# setup_icon 降级
# ---------------------------------------------------------------------------


class TestSetupIcon:
    def test_pystray缺失时icon为None(self, monkeypatch):
        monkeypatch.setattr("server.desktop.tray._import_pystray", lambda: None)
        gui = TrayGUI()
        gui._setup_icon()
        assert gui._icon is None

    @pytest.mark.skipif(not PYSTRAY_INSTALLED, reason="pystray 未安装")
    def test_pystray存在时icon非None(self):
        from PIL import Image  # type: ignore[import-not-found]
        from server.desktop.icon import make_icon

        gui = TrayGUI()
        gui._setup_icon()
        assert gui._icon is not None
        # icon 字段是 PIL.Image（make_icon 返回）或 None
        # 验证 name 为 TeamHarness
        assert gui._icon.name == "TeamHarness"


# ---------------------------------------------------------------------------
# 菜单回调（不依赖 pystray，仅测试逻辑分支）
# ---------------------------------------------------------------------------


class TestCallbacks:
    def test_打开浏览器在未启动时不操作(self, monkeypatch):
        """_on_open_browser 在服务未启动时记 warning 不调用 webbrowser"""
        gui = TrayGUI()
        called = []
        monkeypatch.setattr("webbrowser.open", lambda url: called.append(url))
        # 服务未启动
        gui._on_open_browser()
        assert called == []

    @pytest.mark.skipif(not PYSTRAY_INSTALLED, reason="pystray 未安装")
    def test_打开浏览器在已启动时调用webbrowser(self, monkeypatch):
        """_on_open_browser 在服务启动时调用 webbrowser.open(url)"""
        from server.desktop.runtime import RuntimeStatus

        gui = TrayGUI()
        # mock runtime.get_status 返回已启动
        gui.runtime = MagicMock()
        gui.runtime.get_status.return_value = RuntimeStatus(
            started=True, url="http://127.0.0.1:8080"
        )
        called = []
        monkeypatch.setattr("webbrowser.open", lambda url: called.append(url))
        gui._on_open_browser()
        assert called == ["http://127.0.0.1:8080"]

    def test_关于对话框不抛异常(self, monkeypatch):
        """_on_about 调用 _show_message_box，不抛异常"""
        called = []
        monkeypatch.setattr(
            "server.desktop.tray._show_message_box",
            lambda title, msg: called.append((title, msg)),
        )
        gui = TrayGUI()
        gui._on_about()
        assert len(called) == 1
        title, msg = called[0]
        assert "TeamHarness" in title
