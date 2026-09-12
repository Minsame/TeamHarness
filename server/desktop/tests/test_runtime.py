"""DesktopRuntime 测试。

覆盖：
- 启动后状态 started=True，/healthz 200
- 重复 start() 幂等
- stop() 后 started=False
- 端口被占用时设置 error，不抛异常
- All-in-One runtime 启动失败时降级（不阻塞 uvicorn）
- get_status() 返回快照
- 不自动打开浏览器（auto_open_browser=False）

测试不依赖真实 AllInOneRuntime（mock 掉 start/stop）。
"""

from __future__ import annotations

import socket
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from server.desktop.runtime import (
    DesktopRuntime,
    DesktopRuntimeConfig,
    RuntimeStatus,
    _is_port_available,
    _probe_healthz,
)


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _find_free_port() -> int:
    """获取一个可用端口"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------------------
# DesktopRuntimeConfig
# ---------------------------------------------------------------------------


class TestConfig:
    def test_默认配置(self):
        cfg = DesktopRuntimeConfig()
        assert cfg.host == "127.0.0.1"
        assert cfg.port == 8080
        assert cfg.role == "asset"
        assert cfg.auto_open_browser is True
        assert cfg.all_in_one_mode is True

    def test_自定义配置(self):
        cfg = DesktopRuntimeConfig(host="0.0.0.0", port=9000, role="recall")
        assert cfg.host == "0.0.0.0"
        assert cfg.port == 9000
        assert cfg.role == "recall"


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------


class TestHelpers:
    def test_可用端口检测为True(self):
        port = _find_free_port()
        assert _is_port_available("127.0.0.1", port) is True

    def test_被占用端口检测为False(self):
        # 占用一个端口
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        port = s.getsockname()[1]
        try:
            # _is_port_available 会 bind 失败（端口已占用）
            assert _is_port_available("127.0.0.1", port) is False
        finally:
            s.close()

    def test_探测不存在的healthz返回False(self):
        assert _probe_healthz("http://127.0.0.1:1/healthz") is False


# ---------------------------------------------------------------------------
# 启停
# ---------------------------------------------------------------------------


class TestStartStop:
    def test_启动后状态started为True(self, monkeypatch):
        port = _find_free_port()
        # mock All-in-One 启动（避免依赖 sqlite-vec / pygit2）
        monkeypatch.setattr(
            "server.desktop.runtime.DesktopRuntime._start_all_in_one",
            lambda self: None,
        )
        # 禁用浏览器自动打开
        cfg = DesktopRuntimeConfig(
            port=port,
            auto_open_browser=False,
        )
        rt = DesktopRuntime(cfg)
        try:
            rt.start()
            assert rt.get_status().started is True
            assert rt.get_status().error == ""
            # /healthz 可访问
            assert _probe_healthz(f"http://127.0.0.1:{port}/healthz") is True
        finally:
            rt.stop(timeout=2.0)

    def test_重复启动幂等(self, monkeypatch):
        port = _find_free_port()
        monkeypatch.setattr(
            "server.desktop.runtime.DesktopRuntime._start_all_in_one",
            lambda self: None,
        )
        cfg = DesktopRuntimeConfig(port=port, auto_open_browser=False)
        rt = DesktopRuntime(cfg)
        try:
            rt.start()
            status1 = rt.get_status()
            rt.start()  # 重复启动，应直接返回
            status2 = rt.get_status()
            assert status1.started is True
            assert status2.started is True
        finally:
            rt.stop(timeout=2.0)

    def test_停止后状态started为False(self, monkeypatch):
        port = _find_free_port()
        monkeypatch.setattr(
            "server.desktop.runtime.DesktopRuntime._start_all_in_one",
            lambda self: None,
        )
        cfg = DesktopRuntimeConfig(port=port, auto_open_browser=False)
        rt = DesktopRuntime(cfg)
        rt.start()
        assert rt.get_status().started is True
        rt.stop(timeout=2.0)
        assert rt.get_status().started is False

    def test_端口被占用时设置error不抛异常(self, monkeypatch):
        # 占用一个端口
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        port = s.getsockname()[1]
        try:
            monkeypatch.setattr(
                "server.desktop.runtime.DesktopRuntime._start_all_in_one",
                lambda self: None,
            )
            cfg = DesktopRuntimeConfig(port=port, auto_open_browser=False)
            rt = DesktopRuntime(cfg)
            status = rt.start()
            assert status.started is False
            assert "端口" in status.error
            assert str(port) in status.error
        finally:
            s.close()

    def test_AllInOne启动失败时不阻塞uvicorn(self, monkeypatch):
        """All-in-One runtime 抛异常时，uvicorn 仍能启动"""
        port = _find_free_port()

        def _fail_all_in_one(self):
            raise RuntimeError("sqlite-vec missing")

        monkeypatch.setattr(
            "server.desktop.runtime.DesktopRuntime._start_all_in_one",
            _fail_all_in_one,
        )
        cfg = DesktopRuntimeConfig(port=port, auto_open_browser=False)
        rt = DesktopRuntime(cfg)
        try:
            rt.start()
            # uvicorn 启动成功（All-in-One 失败只记日志）
            assert rt.get_status().started is True
            assert _probe_healthz(f"http://127.0.0.1:{port}/healthz") is True
        finally:
            rt.stop(timeout=2.0)


# ---------------------------------------------------------------------------
# 状态查询
# ---------------------------------------------------------------------------


class TestGetStatus:
    def test_未启动时状态全空(self):
        rt = DesktopRuntime(DesktopRuntimeConfig(port=18081, auto_open_browser=False))
        status = rt.get_status()
        assert status.started is False
        assert status.starting is False
        assert status.error == ""
        assert status.host == "127.0.0.1"
        assert status.port == 18081
        assert status.url == "http://127.0.0.1:18081"

    def test_url自动拼接(self):
        cfg = DesktopRuntimeConfig(host="0.0.0.0", port=9999)
        rt = DesktopRuntime(cfg)
        assert rt.get_status().url == "http://0.0.0.0:9999"
