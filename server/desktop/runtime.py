"""内嵌服务运行时（FastAPI + uvicorn 后台线程 + All-in-One）。

对应阶段5：Windows 托盘 GUI 内嵌服务，无需 docker-compose 即可启动。

设计要点：
- 后台线程启动 uvicorn（不阻塞主线程的托盘事件循环）
- 复用 AllInOneRuntime（内嵌 SQLite + sqlite-vec + libgit2）
- 复用 server.app.create_app（含前端静态文件挂载）
- 启动后状态可查询（host:port, started, error）
- 优雅停止：stop() 设置 _running=False，uvicorn 收到 signal 后退出

注意：
- All-in-One runtime 启动失败时降级为纯 FastAPI + 内存数据库
- uvicorn run 是阻塞调用，必须在子线程中执行
- 端口冲突时记录 error，不抛异常（托盘仍可显示状态）
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from server.deploy.config import data_dir

logger = logging.getLogger(__name__)


@dataclass
class DesktopRuntimeConfig:
    """桌面端运行时配置。"""

    host: str = "127.0.0.1"
    port: int = 8080
    data_dir: Path | None = None
    role: str = "asset"  # 桌面端默认 asset role（含前端 + 资产管理 API）
    auto_open_browser: bool = True
    # 标记 All-in-One 模式（影响 DeployConfig 探测）
    all_in_one_mode: bool = True


@dataclass
class RuntimeStatus:
    """运行时状态快照。"""

    started: bool = False
    starting: bool = False
    error: str = ""
    host: str = ""
    port: int = 0
    url: str = ""
    started_at: float = 0.0
    uptime_seconds: float = 0.0
    all_in_one_runtime_started: bool = False


class DesktopRuntime:
    """桌面端内嵌服务运行时。

    使用：
        rt = DesktopRuntime()
        rt.start()  # 后台线程启动 uvicorn
        ...
        rt.stop()   # 优雅停止

    状态查询：
        status = rt.get_status()
        if status.error: ...
    """

    def __init__(self, config: DesktopRuntimeConfig | None = None) -> None:
        self.config = config or DesktopRuntimeConfig()
        self._all_in_one: Any = None  # AllInOneRuntime 实例
        self._server: Any = None  # uvicorn Server 实例
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._status = RuntimeStatus(
            host=self.config.host,
            port=self.config.port,
            url=f"http://{self.config.host}:{self.config.port}",
        )

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    def start(self) -> RuntimeStatus:
        """启动服务（后台线程 + All-in-One runtime）。

        幂等：已启动 / 正在启动时直接返回当前状态。
        异常：失败时设置 _status.error，不抛异常（托盘继续显示状态）。
        """
        with self._lock:
            if self._status.started or self._status.starting:
                return self._status
            self._status.starting = True
            self._status.error = ""

        # 端口可用性预检（避免 uvicorn 启动时才报错）
        if not _is_port_available(self.config.host, self.config.port):
            with self._lock:
                self._status.starting = False
                self._status.error = (
                    f"端口 {self.config.port} 被占用，请释放或修改 --port"
                )
            logger.error(self._status.error)
            return self._status

        # 启动 All-in-One runtime（可选，失败时降级，不阻塞 uvicorn）
        try:
            self._start_all_in_one()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "All-in-One runtime 启动抛异常（服务降级，FastAPI 在无 DB 时返回 503）: %s",
                exc,
            )

        # 后台线程启动 uvicorn
        self._thread = threading.Thread(
            target=self._run_uvicorn,
            name="teamharness-desktop-uvicorn",
            daemon=True,
        )
        self._thread.start()

        # 等待服务就绪（最多 10 秒）
        self._wait_for_ready(timeout=10.0)

        # 自动打开浏览器（成功启动后）
        if self._status.started and self.config.auto_open_browser:
            _open_browser(self._status.url)

        return self._status

    def stop(self, *, timeout: float = 5.0) -> RuntimeStatus:
        """优雅停止服务。"""
        with self._lock:
            if self._server is not None:
                try:
                    # uvicorn Server.should_exit = True 触发优雅退出
                    self._server.should_exit = True
                except Exception:  # noqa: BLE001
                    pass

            if self._thread and self._thread.is_alive():
                self._thread.join(timeout=timeout)

            if self._all_in_one is not None:
                try:
                    self._all_in_one.stop()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("All-in-One runtime 停止失败: %s", exc)
                self._all_in_one = None

            self._server = None
            self._thread = None
            self._status.started = False
            self._status.starting = False
            self._status.all_in_one_runtime_started = False

        return self._status

    # ------------------------------------------------------------------
    # 状态查询
    # ------------------------------------------------------------------

    def get_status(self) -> RuntimeStatus:
        """返回当前状态快照（线程安全）。"""
        with self._lock:
            # 更新 uptime
            if self._status.started and self._status.started_at > 0:
                self._status.uptime_seconds = time.time() - self._status.started_at
            return RuntimeStatus(
                started=self._status.started,
                starting=self._status.starting,
                error=self._status.error,
                host=self._status.host,
                port=self._status.port,
                url=self._status.url,
                started_at=self._status.started_at,
                uptime_seconds=self._status.uptime_seconds,
                all_in_one_runtime_started=self._status.all_in_one_runtime_started,
            )

    # ------------------------------------------------------------------
    # 内部实现
    # ------------------------------------------------------------------

    def _start_all_in_one(self) -> None:
        """启动 All-in-One runtime（内嵌 SQLite + sqlite-vec + libgit2）。

        失败时降级（不阻塞 uvicorn 启动，FastAPI 在无 DB 时返回 503）。
        """
        if not self.config.all_in_one_mode:
            return

        try:
            from server.deploy.all_in_one import AllInOneRuntime

            data_path = self.config.data_dir or data_dir()
            runtime = AllInOneRuntime(
                data_dir=Path(data_path),
                sqlite_path=Path(data_path) / "teamharness.db",
            )
            runtime.start()
            self._all_in_one = runtime
            with self._lock:
                self._status.all_in_one_runtime_started = True
            logger.info("All-in-One runtime 已启动: data_dir=%s", data_path)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "All-in-One runtime 启动失败（服务降级，FastAPI 在无 DB 时返回 503）: %s",
                exc,
            )

    def _run_uvicorn(self) -> None:
        """子线程入口：启动 uvicorn Server。"""
        try:
            # 标记 All-in-One 模式（DeployConfig 探测依据）
            if self.config.all_in_one_mode:
                os.environ["TEAMHARNESS_ALL_IN_ONE"] = "true"

            import uvicorn

            from server.app import create_app

            app = create_app(self.config.role)

            # 用 Server 实例而非 uvicorn.run，便于优雅退出
            config = uvicorn.Config(
                app,
                host=self.config.host,
                port=self.config.port,
                log_level="warning",  # 减少 uvicorn 日志噪音
                access_log=False,
            )
            self._server = uvicorn.Server(config)

            logger.info(
                "桌面端 uvicorn 服务启动: http://%s:%d",
                self.config.host,
                self.config.port,
            )
            self._server.run()

        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self._status.starting = False
                self._status.error = f"uvicorn 启动失败: {exc}"
            logger.error(self._status.error)

    def _wait_for_ready(self, timeout: float = 10.0) -> None:
        """轮询 /healthz 直到响应 200 或超时。"""
        deadline = time.time() + timeout
        url = f"http://{self.config.host}:{self.config.port}/healthz"

        while time.time() < deadline:
            with self._lock:
                if self._status.error:
                    # uvicorn 线程已设置 error，提前退出
                    return
            if _probe_healthz(url):
                with self._lock:
                    self._status.started = True
                    self._status.starting = False
                    self._status.started_at = time.time()
                return
            time.sleep(0.3)

        # 超时
        with self._lock:
            self._status.starting = False
            if not self._status.started:
                self._status.error = (
                    f"服务在 {timeout}s 内未就绪（端口 {self.config.port}）"
                )


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------


def _is_port_available(host: str, port: int) -> bool:
    """端口是否可用（未被占用）。

    Windows 的 SO_REUSEADDR 允许多个 socket bind 同一端口（与 POSIX 行为不同），
    因此这里不设 SO_REUSEADDR，用严格的 bind 失败判定。
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind((host, port))
            return True
    except OSError:
        return False


def _probe_healthz(url: str) -> bool:
    """探测 /healthz 是否返回 200。"""
    try:
        import urllib.request

        with urllib.request.urlopen(url, timeout=2) as resp:
            return resp.status == 200
    except Exception:  # noqa: BLE001
        return False


def _open_browser(url: str) -> None:
    """跨平台打开默认浏览器。"""
    import webbrowser

    try:
        webbrowser.open(url)
        logger.info("已打开浏览器: %s", url)
    except Exception as exc:  # noqa: BLE001
        logger.warning("打开浏览器失败（请手动访问 %s）: %s", url, exc)
