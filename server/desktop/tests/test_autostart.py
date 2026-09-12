"""开机自启动测试（winreg mock）。

覆盖：
- is_supported() 跨平台判定
- is_autostart_enabled()：未启用 / 已启用（mock winreg）
- enable_autostart()：写入注册表（mock winreg）
- disable_autostart()：删除值（mock winreg）
- 路径含空格时用引号包裹
- toggle 切换状态
- 非 Windows 平台返回 supported=False 但不抛异常

不依赖真实 winreg（用 monkeypatch 注入 fake winreg）。
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from server.desktop.autostart import (
    AutostartResult,
    _AUTOSTART_KEY,
    _AUTOSTART_VALUE_NAME,
    disable_autostart,
    enable_autostart,
    get_autostart_command,
    is_autostart_enabled,
    is_supported,
    toggle_autostart,
)


class FakeWinregModule:
    """fake winreg 模块：模块级函数委托给 key 实例。

    winreg API 形如：
        winreg.OpenKey(root, sub_key, reserved, access) → key
        winreg.QueryValueEx(key, value_name) → (value, type)
        winreg.SetValueEx(key, value_name, reserved, type, value)
        winreg.DeleteValue(key, value_name)
    """

    def __init__(self):
        self.HKEY_CURRENT_USER = 0x80000001
        self.KEY_READ = 0x20019
        self.KEY_SET_VALUE = 0x20006
        self.REG_SZ = 0
        self.last_key: FakeWinregKey | None = None

    def OpenKey(self, root, sub_key, reserved=0, access=0):
        # 真实 winreg 返回 HKEY 句柄；这里返回我们的 fake key
        self.last_key = FakeWinregKey()
        return self.last_key

    def QueryValueEx(self, key, name):
        return key.QueryValueEx(name)

    def SetValueEx(self, key, name, reserved, type, value):
        return key.SetValueEx(name, reserved, type, value)

    def DeleteValue(self, key, name):
        return key.DeleteValue(name)


class FakeWinregKey:
    """fake winreg key，记录 SetValueEx/DeleteValueEx 调用。"""

    def __init__(self):
        self.values: dict[str, str] = {}
        self.set_calls: list[tuple] = []
        self.delete_calls: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def QueryValueEx(self, name: str) -> tuple[str, int]:
        if name not in self.values:
            raise FileNotFoundError(name)
        return self.values[name], 0  # REG_SZ = 0

    def SetValueEx(self, name: str, _reserved: int, _type: int, value: str) -> None:
        self.values[name] = value
        self.set_calls.append((name, value))

    def DeleteValue(self, name: str) -> None:
        self.delete_calls.append(name)
        if name in self.values:
            del self.values[name]


class TestIsSupported:
    def test_windows平台返回True(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "win32")
        assert is_supported() is True

    def test_linux平台返回False(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "linux")
        assert is_supported() is False


class TestQueryStatus:
    def test_未启用返回enabled为False(self, monkeypatch):
        """值不存在 → FileNotFoundError → enabled=False"""
        monkeypatch.setattr(sys, "platform", "win32")

        fake_winreg = FakeWinregModule()
        monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

        result = is_autostart_enabled()
        assert result.ok is True
        assert result.enabled is False
        assert result.supported is True

    def test_已启用返回enabled为True(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "win32")

        fake_winreg = FakeWinregModule()
        # 预设值
        fake_winreg.last_key = FakeWinregKey()
        fake_winreg.last_key.values[_AUTOSTART_VALUE_NAME] = "C:/path/teamharness.exe"
        # OpenKey 返回带预设值的 key
        original_openkey = fake_winreg.OpenKey

        def openkey_with_value(root, sub_key, reserved=0, access=0):
            return fake_winreg.last_key

        fake_winreg.OpenKey = openkey_with_value

        monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

        result = is_autostart_enabled()
        assert result.ok is True
        assert result.enabled is True

    def test_非Windows平台返回supportedFalse(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "linux")
        result = is_autostart_enabled()
        assert result.supported is False
        assert result.enabled is False


class TestEnable:
    def test_写入注册表Run键(self, monkeypatch, tmp_path: Path):
        monkeypatch.setattr(sys, "platform", "win32")

        fake_winreg = FakeWinregModule()
        monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

        exe = tmp_path / "teamharness.exe"
        exe.touch()

        result = enable_autostart(exe, "--headless")
        assert result.ok is True
        assert result.enabled is True
        # OpenKey 返回 fake key，SetValueEx 应记录到 set_calls
        assert fake_winreg.last_key is not None
        assert len(fake_winreg.last_key.set_calls) == 1

        name, value = fake_winreg.last_key.set_calls[0]
        assert name == _AUTOSTART_VALUE_NAME
        assert "--headless" in value
        assert str(exe.resolve()) in value

    def test_路径含空格时用引号包裹(self, monkeypatch, tmp_path: Path):
        monkeypatch.setattr(sys, "platform", "win32")

        fake_winreg = FakeWinregModule()
        monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

        spaced_dir = tmp_path / "path with spaces"
        spaced_dir.mkdir()
        exe = spaced_dir / "teamharness.exe"
        exe.touch()

        result = enable_autostart(exe)
        assert result.ok is True
        _, value = fake_winreg.last_key.set_calls[0]
        # 路径必须用引号包裹
        assert value.startswith('"')
        assert value.endswith('"')
        assert "path with spaces" in value

    def test_非Windows平台返回okFalse(self, monkeypatch, tmp_path: Path):
        monkeypatch.setattr(sys, "platform", "linux")
        result = enable_autostart(tmp_path / "x")
        assert result.ok is False
        assert result.supported is False


class TestDisable:
    def test_删除注册表值(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "win32")

        fake_winreg = FakeWinregModule()
        # 预设已注册的值
        fake_winreg.last_key = FakeWinregKey()
        fake_winreg.last_key.values[_AUTOSTART_VALUE_NAME] = "C:/path/teamharness.exe"

        def openkey_with_value(root, sub_key, reserved=0, access=0):
            return fake_winreg.last_key

        fake_winreg.OpenKey = openkey_with_value
        monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

        result = disable_autostart()
        assert result.ok is True
        assert result.enabled is False
        assert _AUTOSTART_VALUE_NAME in fake_winreg.last_key.delete_calls

    def test_未注册时视为已禁用(self, monkeypatch):
        """FileNotFoundError → 视为已禁用（ok=True, enabled=False）"""
        monkeypatch.setattr(sys, "platform", "win32")

        fake_winreg = FakeWinregModule()
        monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

        result = disable_autostart()
        assert result.ok is True
        assert result.enabled is False


class TestToggle:
    def test_未启用时切换为启用(self, monkeypatch, tmp_path: Path):
        monkeypatch.setattr(sys, "platform", "win32")

        fake_winreg = FakeWinregModule()
        monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

        exe = tmp_path / "teamharness.exe"
        exe.touch()

        result = toggle_autostart(exe)
        # 切换后应为启用状态
        assert result.ok is True
        assert result.enabled is True
        # OpenKey 调用：is_autostart_enabled（读）+ enable_autostart（写）
        # FakeWinregModule.OpenKey 每次返回新 key，所以两次调用

    def test_已启用时切换为禁用(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "win32")

        # 模拟已启用状态（用预填的 key）
        fake_winreg = FakeWinregModule()
        preset_key = FakeWinregKey()
        preset_key.values[_AUTOSTART_VALUE_NAME] = "C:/path/teamharness.exe"

        def openkey_with_value(root, sub_key, reserved=0, access=0):
            return preset_key

        fake_winreg.OpenKey = openkey_with_value
        monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

        result = toggle_autostart("dummy")
        assert result.ok is True
        assert result.enabled is False
        assert _AUTOSTART_VALUE_NAME in preset_key.delete_calls


class TestGetCommand:
    def test_已注册时返回命令字符串(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "win32")

        fake_winreg = FakeWinregModule()
        preset_key = FakeWinregKey()
        preset_key.values[_AUTOSTART_VALUE_NAME] = "C:/path/teamharness.exe --headless"

        def openkey_with_value(root, sub_key, reserved=0, access=0):
            return preset_key

        fake_winreg.OpenKey = openkey_with_value
        monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

        cmd = get_autostart_command()
        assert cmd == "C:/path/teamharness.exe --headless"

    def test_未注册时返回None(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "win32")

        fake_winreg = FakeWinregModule()
        monkeypatch.setitem(sys.modules, "winreg", fake_winreg)

        assert get_autostart_command() is None

    def test_非Windows平台返回None(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "linux")
        assert get_autostart_command() is None
