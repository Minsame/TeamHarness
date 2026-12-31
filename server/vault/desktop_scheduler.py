"""个人金库桌面端应用内调度器。

职责：在桌面程序进程存续期间执行启动同步和服务端夜间整理；
不注册 Windows 计划任务，不负责 GUI/托盘展示；关闭进程即停止调度。
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta
from typing import Any, Callable

from server.vault import desktop, service, updater

UPDATE_INTERVAL = timedelta(hours=6)


class SchedulerError(ValueError):
    """调度配置错误。"""



def parse_nightly_time(value: str) -> tuple[int, int]:
    """解析 HH:MM 夜间整理时间。"""
    text = str(value or service.DEFAULT_NIGHTLY_AT).strip()
    try:
        normalized = service.validate_time(text)
    except ValueError as exc:
        raise SchedulerError(f"夜间整理时间不合法：{exc}") from exc
    hour, minute = normalized.split(":", 1)
    return int(hour), int(minute)


def next_nightly_time(now: datetime, at: str) -> datetime:
    """计算严格晚于 now 的下一次夜间整理时间。"""
    hour, minute = parse_nightly_time(at)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


class DesktopScheduler:
    """单线程应用内调度器：启动同步一次，服务端到点执行夜间整理。"""

    def __init__(
        self,
        config: desktop.DesktopConfig,
        *,
        on_result: Callable[[dict[str, Any]], None] | None = None,
        sync_fn: Callable[[desktop.DesktopConfig], dict[str, Any]] | None = None,
        nightly_fn: Callable[[desktop.DesktopConfig], dict[str, Any]] | None = None,
        update_fn: Callable[[desktop.DesktopConfig], dict[str, Any]] | None = None,
        now_fn: Callable[[], datetime] | None = None,
        wait_fn: Callable[[float], bool] | None = None,
    ) -> None:
        self.config = config
        self._on_result = on_result
        self._sync_fn = sync_fn or desktop.sync_now
        self._nightly_fn = nightly_fn or desktop.nightly_now
        self._update_fn = update_fn or updater.run_auto_update
        self._now_fn = now_fn or datetime.now
        self._wait_fn = wait_fn
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._state: dict[str, Any] = {
            "running": False,
            "mode": config.mode,
            "next_run_at": "",
            "next_run_label": "",
            "last_result": None,
            "last_error": "",
            "last_update_result": None,
        }

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._state["running"] = True
            self._thread = threading.Thread(
                target=self._run,
                name="personal-vault-scheduler",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        with self._lock:
            thread = self._thread
            self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        with self._lock:
            self._state["running"] = False

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def _set_next(self, due: datetime) -> None:
        with self._lock:
            self._state["next_run_at"] = due.isoformat(timespec="seconds")
            self._state["next_run_label"] = due.strftime("%Y-%m-%d %H:%M")

    def _record_result(self, kind: str, result: Any) -> None:
        ok = bool(result.get("ok")) if isinstance(result, dict) else True
        message = str(result.get("message") or "") if isinstance(result, dict) else str(result)
        payload = {"kind": kind, "ok": ok, "message": message}
        status = result.get("status") if isinstance(result, dict) else None
        if status is not None:
            payload["status"] = status
        with self._lock:
            self._state["last_result"] = payload
            if not ok:
                self._state["last_error"] = message or f"{kind} 执行失败"
            elif kind == "nightly":
                self._state["next_run_at"] = ""
                self._state["next_run_label"] = ""
        if self._on_result is not None:
            try:
                self._on_result(payload)
            except Exception as exc:  # noqa: BLE001 - 界面回调异常不能终止后台调度
                with self._lock:
                    self._state["last_error"] = f"结果回调异常：{exc}"

    def _invoke(self, kind: str, fn: Callable[[desktop.DesktopConfig], dict[str, Any]]) -> None:
        try:
            result = fn(self.config)
        except Exception as exc:  # noqa: BLE001 - 后台任务失败要记录并继续调度
            result = {"ok": False, "message": f"{type(exc).__name__}: {exc}"}
        self._record_result(kind, result)

    def _invoke_update(self) -> None:
        try:
            result = self._update_fn(self.config)
        except Exception as exc:  # noqa: BLE001 - 更新失败不终止调度
            result = {"ok": False, "status": "error", "message": f"{type(exc).__name__}: {exc}"}
        with self._lock:
            self._state["last_update_result"] = result
        self._record_result("update", result)

    def _wait(self, seconds: float) -> bool:
        """等待至下次触发；返回 True 表示应停止。"""
        if self._wait_fn is not None:
            return bool(self._wait_fn(seconds))
        return self._stop_event.wait(max(0.0, seconds))

    def _run(self) -> None:
        try:
            if self.config.sync_enabled:
                self._invoke("sync", self._sync_fn)
            if self.config.auto_update_enabled:
                self._invoke_update()
            last_update = self._now_fn()

            nightly_enabled = self.config.mode == desktop.MODE_SERVER and self.config.nightly_enabled
            while not self._stop_event.is_set():
                nightly_due = None
                if nightly_enabled:
                    try:
                        nightly_due = next_nightly_time(self._now_fn(), self.config.nightly_at)
                    except SchedulerError as exc:
                        with self._lock:
                            self._state["last_error"] = str(exc)
                        return
                update_due = last_update + UPDATE_INTERVAL
                candidates = [update_due]
                if nightly_due is not None:
                    candidates.append(nightly_due)
                due = min(candidates)
                self._set_next(due)

                remaining = (due - self._now_fn()).total_seconds()
                if remaining > 0 and self._wait(remaining):
                    return
                if self._stop_event.is_set():
                    return

                now = self._now_fn()
                if now >= update_due:
                    if self.config.auto_update_enabled:
                        self._invoke_update()
                    last_update = now
                    continue
                if nightly_due is not None and now >= nightly_due:
                    if self.config.auto_update_enabled:
                        self._invoke_update()
                    self._invoke("nightly", self._nightly_fn)
                    break
        finally:
            with self._lock:
                self._state["running"] = False


__all__ = ["DesktopScheduler", "SchedulerError", "next_nightly_time", "parse_nightly_time"]