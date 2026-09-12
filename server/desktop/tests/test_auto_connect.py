"""自动接入 Agent 功能测试。

覆盖：
- MCP 配置入口生成（command/args/env）
- 配置写入（新建文件 + 合并已有配置）
- 幂等性（重复运行不产生副作用）
- 不支持 MCP 的软件被跳过（codex/aider）
- 托盘菜单包含"自动接入 Agent"项
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from server.desktop.auto_connect import (
    AutoConnectConfig,
    ConnectResult,
    generate_mcp_entry,
    auto_connect_agents,
    MCP_SERVER_KEY,
    _write_json_config,
    _merge_mcp_config,
)
from server.desktop.tray import TrayGUI, TrayMenuConfig


# ---------------------------------------------------------------------------
# MCP 配置入口生成
# ---------------------------------------------------------------------------


class TestGenerateMcpEntry:
    def test_包含必要字段(self):
        config = AutoConnectConfig(
            server_url="http://127.0.0.1:8080",
            exe_path="/path/to/teamharness.exe",
            api_key="th_test123",
            repo_root="/home/user/.teamharness",
        )
        entry = generate_mcp_entry(config)
        assert "command" in entry
        assert "args" in entry
        assert "env" in entry
        assert entry["env"]["TEAMHARNESS_SERVER_URL"] == "http://127.0.0.1:8080"
        assert entry["env"]["TEAMHARNESS_API_KEY"] == "th_test123"
        assert entry["env"]["TEAMHARNESS_REPO_ROOT"] == "/home/user/.teamharness"

    def test_无api_key时不包含该字段(self):
        config = AutoConnectConfig(
            server_url="http://localhost:8080",
            exe_path="python",
        )
        entry = generate_mcp_entry(config)
        assert "TEAMHARNESS_API_KEY" not in entry["env"]

    @patch.object(sys, "frozen", False, create=True)
    def test_开发模式用python_m(self, monkeypatch):
        # 非 frozen 环境，应使用 python -m server.mcp_server
        monkeypatch.setattr(sys, "executable", "/usr/bin/python3")
        config = AutoConnectConfig(exe_path="")
        entry = generate_mcp_entry(config)
        assert entry["command"] == "/usr/bin/python3"
        assert entry["args"] == ["-m", "server.mcp_server"]

    def test_打包模式用exe_mcp_stdio(self, monkeypatch):
        # frozen 环境，sys.executable 是 exe 路径
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "executable", "C:\\teamharness-desktop.exe")
        config = AutoConnectConfig(exe_path="C:\\teamharness-desktop.exe")
        entry = generate_mcp_entry(config)
        assert entry["command"] == "C:\\teamharness-desktop.exe"
        assert entry["args"] == ["--mcp-stdio"]


# ---------------------------------------------------------------------------
# 配置合并
# ---------------------------------------------------------------------------


class TestMergeConfig:
    def test_空配置插入新入口(self):
        entry = {"command": "python", "args": ["-m", "server.mcp_server"]}
        merged, changed = _merge_mcp_config({}, MCP_SERVER_KEY, entry)
        assert changed is True
        assert "mcpServers" in merged
        assert merged["mcpServers"][MCP_SERVER_KEY] == entry

    def test_已有其他server不覆盖(self):
        existing = {
            "mcpServers": {
                "other-tool": {"command": "node", "args": ["server.js"]},
            }
        }
        entry = {"command": "python", "args": ["-m", "server.mcp_server"]}
        merged, changed = _merge_mcp_config(existing, MCP_SERVER_KEY, entry)
        assert changed is True
        # other-tool 保留
        assert "other-tool" in merged["mcpServers"]
        assert merged["mcpServers"]["other-tool"]["command"] == "node"
        # teamharness 新增
        assert merged["mcpServers"][MCP_SERVER_KEY] == entry

    def test_相同配置标记未变更(self):
        entry = {"command": "python", "args": ["-m", "server.mcp_server"]}
        existing = {"mcpServers": {MCP_SERVER_KEY: entry}}
        merged, changed = _merge_mcp_config(existing, MCP_SERVER_KEY, entry)
        assert changed is False  # 幂等：配置一致，不写入

    def test_不同配置标记变更(self):
        old_entry = {"command": "python", "args": ["-m", "server.mcp_server"]}
        new_entry = {"command": "/path/to/exe", "args": ["--mcp-stdio"]}
        existing = {"mcpServers": {MCP_SERVER_KEY: old_entry}}
        merged, changed = _merge_mcp_config(existing, MCP_SERVER_KEY, new_entry)
        assert changed is True
        assert merged["mcpServers"][MCP_SERVER_KEY] == new_entry


# ---------------------------------------------------------------------------
# 配置写入
# ---------------------------------------------------------------------------


class TestWriteConfig:
    def test_新建配置文件(self, tmp_path: Path):
        config_path = tmp_path / "mcp.json"
        entry = {"command": "python", "args": ["-m", "server.mcp_server"]}
        ok, message = _write_json_config(config_path, MCP_SERVER_KEY, entry)
        assert ok is True
        assert config_path.is_file()
        data = json.loads(config_path.read_text(encoding="utf-8"))
        assert "mcpServers" in data
        assert data["mcpServers"][MCP_SERVER_KEY] == entry

    def test_合并已有配置(self, tmp_path: Path):
        config_path = tmp_path / "mcp.json"
        # 已有其他 server
        existing = {"mcpServers": {"other": {"command": "node"}}}
        config_path.write_text(json.dumps(existing), encoding="utf-8")

        entry = {"command": "python", "args": ["-m", "server.mcp_server"]}
        ok, message = _write_json_config(config_path, MCP_SERVER_KEY, entry)
        assert ok is True
        data = json.loads(config_path.read_text(encoding="utf-8"))
        assert "other" in data["mcpServers"]  # 保留
        assert MCP_SERVER_KEY in data["mcpServers"]  # 新增

    def test_幂等二次写入不变更(self, tmp_path: Path):
        config_path = tmp_path / "mcp.json"
        entry = {"command": "python", "args": ["-m", "server.mcp_server"]}

        # 第一次写入
        ok1, _ = _write_json_config(config_path, MCP_SERVER_KEY, entry)
        assert ok1 is True
        first_content = config_path.read_text(encoding="utf-8")

        # 第二次写入（相同配置）
        ok2, msg2 = _write_json_config(config_path, MCP_SERVER_KEY, entry)
        assert ok2 is True
        assert "跳过" in msg2  # 标记跳过
        second_content = config_path.read_text(encoding="utf-8")
        assert first_content == second_content  # 文件未变更

    def test_父目录自动创建(self, tmp_path: Path):
        config_path = tmp_path / "sub" / "deep" / "mcp.json"
        entry = {"command": "python"}
        ok, _ = _write_json_config(config_path, MCP_SERVER_KEY, entry)
        assert ok is True
        assert config_path.is_file()

    def test_损坏json被覆盖(self, tmp_path: Path):
        config_path = tmp_path / "mcp.json"
        config_path.write_text("not a valid json {{{", encoding="utf-8")
        entry = {"command": "python"}
        ok, _ = _write_json_config(config_path, MCP_SERVER_KEY, entry)
        assert ok is True
        data = json.loads(config_path.read_text(encoding="utf-8"))
        assert data["mcpServers"][MCP_SERVER_KEY]["command"] == "python"


# ---------------------------------------------------------------------------
# auto_connect_agents 集成
# ---------------------------------------------------------------------------


class TestAutoConnectAgents:
    def test_无检测到软件时返回空列表(self, monkeypatch):
        # mock discover_installed 返回空
        monkeypatch.setattr(
            "server.desktop.auto_connect.CodingSoftwareRegistry.discover_installed",
            lambda self: [],
        )
        results = auto_connect_agents(server_url="http://localhost:8080")
        assert results == []

    def test_检测到trae时写入mcp配置(self, tmp_path: Path, monkeypatch):
        from server.coding_adapters.registry import InstalledSoftware
        from server.coding_adapters.fingerprints import SOFTWARE_FINGERPRINTS

        # mock: trae 已安装
        monkeypatch.setattr(
            "server.desktop.auto_connect.CodingSoftwareRegistry.discover_installed",
            lambda self: [
                InstalledSoftware(name="trae", install_path=tmp_path / "trae"),
            ],
        )
        # mock: mcp_config 路径指向 tmp_path（dict 用 setitem 而非 setattr）
        monkeypatch.setitem(
            SOFTWARE_FINGERPRINTS["trae"],
            "mcp_config",
            {
                "config_path": str(tmp_path / "trae_mcp.json"),
                "format": "json_mcp_servers",
                "server_key": MCP_SERVER_KEY,
            },
        )
        monkeypatch.setattr(sys, "frozen", False, raising=False)
        monkeypatch.setattr(sys, "executable", sys.executable)

        results = auto_connect_agents(server_url="http://localhost:9090")

        assert len(results) == 1
        assert results[0].software_name == "trae"
        assert results[0].ok is True
        assert (tmp_path / "trae_mcp.json").is_file()

    def test_不支持mcp的软件被跳过(self, monkeypatch):
        from server.coding_adapters.registry import InstalledSoftware

        # codex 和 aider 没有 mcp_config（None）
        monkeypatch.setattr(
            "server.desktop.auto_connect.CodingSoftwareRegistry.discover_installed",
            lambda self: [
                InstalledSoftware(name="codex", install_path=Path("/fake/codex")),
                InstalledSoftware(name="aider", install_path=Path("/fake/aider")),
            ],
        )
        results = auto_connect_agents(server_url="http://localhost:8080")
        assert len(results) == 2
        for r in results:
            assert r.ok is False
            assert r.skipped is True
            assert "不支持 MCP" in r.message or "跳过" in r.message

    def test_混合检测结果(self, tmp_path: Path, monkeypatch):
        from server.coding_adapters.registry import InstalledSoftware
        from server.coding_adapters.fingerprints import SOFTWARE_FINGERPRINTS

        # trae(有mcp) + codex(无mcp) + cursor(有mcp)
        monkeypatch.setattr(
            "server.desktop.auto_connect.CodingSoftwareRegistry.discover_installed",
            lambda self: [
                InstalledSoftware(name="trae", install_path=tmp_path / "trae"),
                InstalledSoftware(name="codex", install_path=tmp_path / "codex"),
                InstalledSoftware(name="cursor", install_path=tmp_path / "cursor"),
            ],
        )
        # mock mcp_config 路径（dict 用 setitem）
        for sw_name, filename in [("trae", "trae.json"), ("cursor", "cursor.json")]:
            monkeypatch.setitem(
                SOFTWARE_FINGERPRINTS[sw_name],
                "mcp_config",
                {
                    "config_path": str(tmp_path / filename),
                    "format": "json_mcp_servers",
                    "server_key": MCP_SERVER_KEY,
                },
            )
        monkeypatch.setattr(sys, "frozen", False, raising=False)
        monkeypatch.setattr(sys, "executable", sys.executable)

        results = auto_connect_agents(server_url="http://localhost:8080")

        assert len(results) == 3
        # trae: ok
        trae = [r for r in results if r.software_name == "trae"][0]
        assert trae.ok is True
        # codex: skipped
        codex = [r for r in results if r.software_name == "codex"][0]
        assert codex.skipped is True
        assert codex.ok is False
        # cursor: ok
        cursor = [r for r in results if r.software_name == "cursor"][0]
        assert cursor.ok is True


# ---------------------------------------------------------------------------
# 托盘菜单
# ---------------------------------------------------------------------------


class TestTrayMenuAutoConnect:
    def test_菜单配置包含auto_connect(self):
        config = TrayMenuConfig()
        assert hasattr(config, "show_auto_connect")
        assert config.show_auto_connect is True

    def test_禁用auto_connect时不显示(self):
        from server.desktop.runtime import DesktopRuntimeConfig
        config = TrayMenuConfig(show_auto_connect=False)
        gui = TrayGUI(config=DesktopRuntimeConfig(), menu_config=config)
        # build_menu 在 pystray 缺失时返回空列表
        items = gui.build_menu()
        for item in items:
            # pystray 缺失时返回空列表，跳过
            if item is None:
                continue
            # 检查没有 "自动接入" 文本
            text = getattr(item, "text", "") or ""
            assert "自动接入" not in text

    def test_启用auto_connect时菜单含该项(self):
        from server.desktop.runtime import DesktopRuntimeConfig
        config = TrayMenuConfig(show_auto_connect=True, show_open_browser=False,
                                show_start=False, show_stop=False,
                                show_autostart=False, show_about=False, show_quit=False)
        gui = TrayGUI(config=DesktopRuntimeConfig(), menu_config=config)
        items = gui.build_menu()
        # pystray 缺失时返回空列表
        if not items:
            pytest.skip("pystray 未安装，无法测试菜单项文本")
        texts = [getattr(i, "text", "") or "" for i in items if i is not None]
        assert any("自动接入 Agent" in t for t in texts)
