"""桌面端应用内调度与托盘改造测试。

覆盖：夜间时间计算、调度启动同步/夜间触发/失败隔离、旧计划任务清理、托盘菜单与降级、
主界面调度状态与退出清理（不启动真实托盘或抢主桌面）。
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from server.vault import desktop, desktop_background, desktop_tray, service
from server.vault.desktop_scheduler import (
    DesktopScheduler,
    SchedulerError,
    next_nightly_time,
    parse_nightly_time,
)


@pytest.fixture(scope="module")
def tk_root() -> Any:
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except Exception as exc:  # noqa: BLE001 - 无显示环境跳过
        pytest.skip(f"当前环境无法创建 Tk 窗口：{exc}")
    root.withdraw()
    yield root
    try:
        root.destroy()
    except Exception:  # noqa: BLE001
        pass


def _wait_until(predicate: Any, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    assert predicate()


def test_next_nightly_time_same_day_rollover_and_invalid() -> None:
    now = datetime(2026, 12, 30, 2, 0, 0)
    assert next_nightly_time(now, "3:00") == datetime(2026, 12, 30, 3, 0, 0)
    assert next_nightly_time(datetime(2026, 12, 30, 3, 0, 0), "03:00") == datetime(
        2026, 12, 31, 3, 0, 0
    )
    assert parse_nightly_time("4:05") == (4, 5)
    with pytest.raises(SchedulerError):
        next_nightly_time(now, "25:99")


def test_scheduler_runs_startup_sync_and_nightly_without_real_wait() -> None:
    config = desktop.DesktopConfig(
        mode=desktop.MODE_SERVER,
        account="alice",
        nightly_at="03:00",
        sync_enabled=True,
        nightly_enabled=True,
    )
    results: list[dict[str, Any]] = []
    done = threading.Event()
    clock = [datetime(2026, 12, 30, 2, 0, 0)]
    waits: list[float] = []

    def wait_fn(seconds: float) -> bool:
        waits.append(seconds)
        if len(waits) == 1:
            clock[0] = datetime(2026, 12, 30, 3, 0, 0)
            return False
        done.wait(1.0)
        return True

    def work_sync(_cfg: desktop.DesktopConfig) -> dict[str, Any]:
        return {"ok": True, "message": "同步完成"}

    def work_nightly(_cfg: desktop.DesktopConfig) -> dict[str, Any]:
        done.set()
        return {"ok": True, "message": "夜间完成"}

    scheduler = DesktopScheduler(
        config,
        on_result=results.append,
        sync_fn=work_sync,
        nightly_fn=work_nightly,
        now_fn=lambda: clock[0],
        wait_fn=wait_fn,
    )
    scheduler.start()
    assert done.wait(2.0)
    _wait_until(lambda: not scheduler.status()["running"])
    scheduler.stop()

    kinds = [item["kind"] for item in results]
    assert kinds[0] == "sync"
    assert kinds[-1] == "nightly"
    assert kinds.count("update") == 2
    assert waits and waits[0] == pytest.approx(3600.0)
    status = scheduler.status()
    assert status["next_run_label"] == ""


def test_scheduler_sync_failure_still_schedules_nightly() -> None:
    config = desktop.DesktopConfig(
        mode=desktop.MODE_SERVER,
        account="alice",
        nightly_at="03:00",
        sync_enabled=True,
        nightly_enabled=True,
    )
    results: list[dict[str, Any]] = []
    done = threading.Event()
    clock = [datetime(2026, 12, 30, 2, 0, 0)]
    waits: list[float] = []

    def failing_sync(_cfg: desktop.DesktopConfig) -> dict[str, Any]:
        raise RuntimeError("远端不可用")

    def nightly(_cfg: desktop.DesktopConfig) -> dict[str, Any]:
        done.set()
        return {"ok": True, "message": "夜间完成"}

    def wait_fn(seconds: float) -> bool:
        waits.append(seconds)
        if len(waits) == 1:
            clock[0] = datetime(2026, 12, 30, 3, 0, 0)
            return False
        return True

    scheduler = DesktopScheduler(
        config,
        on_result=results.append,
        sync_fn=failing_sync,
        nightly_fn=nightly,
        now_fn=lambda: clock[0],
        wait_fn=wait_fn,
    )
    scheduler.start()
    assert done.wait(2.0)
    scheduler.stop()
    assert results[0]["kind"] == "sync" and results[0]["ok"] is False
    assert "远端不可用" in results[0]["message"]
    assert any(item["kind"] == "nightly" and item["ok"] for item in results)


def test_scheduler_client_mode_only_syncs() -> None:
    config = desktop.DesktopConfig(
        mode=desktop.MODE_CLIENT,
        account="alice",
        sync_enabled=True,
        nightly_enabled=False,
    )
    done = threading.Event()
    waits: list[float] = []

    def work_sync(_cfg: desktop.DesktopConfig) -> dict[str, Any]:
        done.set()
        return {"ok": True, "message": "同步完成"}

    scheduler = DesktopScheduler(
        config,
        sync_fn=work_sync,
        nightly_fn=lambda _cfg: (_ for _ in ()).throw(AssertionError("客户端不应跑夜间")),
        now_fn=lambda: datetime(2026, 12, 30, 2, 0, 0),
        wait_fn=lambda seconds: (waits.append(seconds), True)[1],
    )
    scheduler.start()
    assert done.wait(2.0)
    _wait_until(lambda: not scheduler.status()["running"])
    scheduler.stop()
    assert waits == [pytest.approx(21600.0)]


def test_scheduler_runs_startup_update() -> None:
    config = desktop.DesktopConfig(
        mode=desktop.MODE_CLIENT,
        account="alice",
        sync_enabled=False,
        auto_update_enabled=True,
    )
    update_calls: list[desktop.DesktopConfig] = []

    def update_fn(cfg: desktop.DesktopConfig) -> dict[str, Any]:
        update_calls.append(cfg)
        return {"ok": True, "status": "up-to-date", "message": "已是最新"}

    scheduler = DesktopScheduler(
        config,
        sync_fn=lambda _cfg: {"ok": True},
        nightly_fn=lambda _cfg: {"ok": True},
        update_fn=update_fn,
        now_fn=lambda: datetime(2026, 12, 30, 2, 0, 0),
        wait_fn=lambda seconds: True,
    )
    scheduler.start()
    _wait_until(lambda: not scheduler.status()["running"])
    scheduler.stop()
    assert len(update_calls) == 1


def test_scheduler_disabled_update_is_not_called() -> None:
    config = desktop.DesktopConfig(
        mode=desktop.MODE_CLIENT,
        account="alice",
        sync_enabled=False,
        auto_update_enabled=False,
    )
    update_calls: list[desktop.DesktopConfig] = []

    def update_fn(cfg: desktop.DesktopConfig) -> dict[str, Any]:
        update_calls.append(cfg)
        return {"ok": True}

    scheduler = DesktopScheduler(
        config,
        sync_fn=lambda _cfg: {"ok": True},
        nightly_fn=lambda _cfg: {"ok": True},
        update_fn=update_fn,
        now_fn=lambda: datetime(2026, 12, 30, 2, 0, 0),
        wait_fn=lambda seconds: True,
    )
    scheduler.start()
    _wait_until(lambda: not scheduler.status()["running"])
    scheduler.stop()
    assert update_calls == []


def test_cleanup_legacy_schedules_handles_removed_and_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "is_windows", lambda: True)

    def runner(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess:
        name = args[args.index("/TN") + 1]
        if name == service.SYNC_TASK_NAME:
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(
            args, 1, "", "ERROR: The system cannot find the file specified."
        )

    result = desktop.cleanup_legacy_schedules(runner=runner)
    assert result["ok"] is True
    assert result["removed"] == [service.SYNC_TASK_NAME]
    assert result["failures"] == []
    assert "已清理旧版计划任务" in result["message"]

    def denied(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess(args, 1, "", "ERROR: Access is denied.")

    failed = desktop.cleanup_legacy_schedules(runner=denied)
    assert failed["ok"] is False
    assert len(failed["failures"]) == 2
    assert "清理失败" in failed["message"]


def test_tray_menu_entries_and_unavailable_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    client_entries = desktop_tray.menu_entries(server_mode=False)
    assert [item["id"] for item in client_entries] == [
        "show", "hide", "sync", "separator", "status", "separator", "quit"
    ]
    server_entries = desktop_tray.menu_entries(server_mode=True)
    assert "nightly" in [item["id"] for item in server_entries]
    quit_label = next(item["label"] for item in server_entries if item["id"] == "quit")
    assert "退出并停止后台任务" in quit_label

    tray = desktop_tray.DesktopTray({"show": lambda: None})
    tray.stop()  # 未启动时退出应安全
    monkeypatch.setitem(sys.modules, "pystray", None)
    assert tray.start() is False


def test_desktop_gui_background_scheduler_tray_and_shutdown(
    app_home: Path, vault_root: Path, tk_root: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    tk = pytest.importorskip("tkinter")
    root = tk.Toplevel(tk_root)
    root.withdraw()
    from server.vault.desktop_ui import DesktopApp

    vault_root.mkdir(parents=True, exist_ok=True)
    config = desktop.DesktopConfig(
        mode=desktop.MODE_CLIENT,
        account="alice",
        vault_url="",
        local_root=str(vault_root),
        sync_enabled=True,
        onboarding_completed=True,
    )

    class FakeScheduler:
        instances: list["FakeScheduler"] = []

        def __init__(self, cfg: desktop.DesktopConfig, *, on_result: Any = None) -> None:
            self.cfg = cfg
            self.on_result = on_result
            self.started = False
            self.stopped = False
            self._running = False
            self.status_last_error = ""
            FakeScheduler.instances.append(self)

        def start(self) -> None:
            self.started = True
            self._running = True

        def stop(self, timeout: float = 2.0) -> None:
            self.stopped = True
            self._running = False

        def status(self) -> dict[str, Any]:
            return {
                "running": self._running,
                "mode": self.cfg.mode,
                "next_run_at": "",
                "next_run_label": "",
                "last_result": None,
                "last_error": self.status_last_error,
            }

    class FakeTray:
        instances: list["FakeTray"] = []

        def __init__(self, actions: dict[str, Any], *, server_mode: bool = False) -> None:
            self.actions = actions
            self.server_mode = server_mode
            self.started = False
            self.stopped = False
            self.tooltips: list[str] = []
            FakeTray.instances.append(self)

        def start(self) -> bool:
            self.started = True
            return True

        def set_tooltip(self, text: str) -> None:
            self.tooltips.append(text)

        def stop(self) -> None:
            self.stopped = True

    monkeypatch.setattr(desktop_background, "DesktopScheduler", FakeScheduler)
    monkeypatch.setattr(desktop_background.desktop_tray, "tray_available", lambda: True)
    monkeypatch.setattr(desktop_background.desktop_tray, "DesktopTray", FakeTray)

    app = DesktopApp(root, config=config, enable_background=True)
    assert FakeScheduler.instances and FakeScheduler.instances[0].started
    assert FakeTray.instances and FakeTray.instances[0].started
    assert FakeTray.instances[0].server_mode is False
    assert "运行中" in app.schedule_status_var.get()

    app._refresh_status()
    readiness_texts: list[str] = []
    stack: list[Any] = [app.ready_frame]
    while stack:
        widget = stack.pop()
        for child in widget.winfo_children():
            try:
                if "text" in child.keys():
                    readiness_texts.append(str(child.cget("text")))
            except tk.TclError:
                pass
            stack.append(child)
    assert "应用内后台调度运行中" in readiness_texts

    app._scheduler_queue.put({"kind": "sync", "ok": True, "message": "后台完成"})
    app._poll_background_queue()
    assert "后台同步：成功" in app.result_box.get("1.0", "end")

    FakeScheduler.instances[0].status_last_error = "推送失败：non-fast-forward"
    app._update_scheduler_display()
    assert "最近失败：推送失败：non-fast-forward" in app.schedule_status_var.get()
    assert str(app.schedule_status_label.cget("foreground")) == "#dc2626"
    assert "后台任务失败：推送失败" in FakeTray.instances[0].tooltips[-1]

    tray = FakeTray.instances[0]
    assert set(tray.actions) == {"show", "hide", "sync", "nightly", "quit"}
    tray.actions["quit"]()
    try:
        root.update()
    except tk.TclError:
        pass
    try:
        destroyed = not bool(root.winfo_exists())
    except tk.TclError:
        destroyed = True
    assert destroyed
    assert FakeScheduler.instances[0].stopped is True
    assert tray.stopped is True


def test_desktop_gui_hide_without_tray_shows_notice(
    app_home: Path, vault_root: Path, tk_root: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    tk = pytest.importorskip("tkinter")
    root = tk.Toplevel(tk_root)
    root.withdraw()
    from server.vault import desktop_ui
    from server.vault.desktop_ui import DesktopApp

    notices: list[tuple[str, str]] = []
    monkeypatch.setattr(
        desktop_ui.messagebox, "showinfo", lambda title, msg: notices.append((str(title), str(msg)))
    )
    monkeypatch.setattr(desktop_background.desktop_tray, "tray_available", lambda: False)
    config = desktop.DesktopConfig(
        mode=desktop.MODE_CLIENT,
        account="alice",
        local_root=str(vault_root),
        onboarding_completed=True,
    )
    app = DesktopApp(root, config=config, enable_background=False)
    app._on_hide_to_tray()
    assert notices and "托盘不可用" in notices[0][1]
    app.shutdown()