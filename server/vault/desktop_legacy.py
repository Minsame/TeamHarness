"""旧版 Windows 计划任务兼容与清理。

职责：保留 CLI / 旧测试使用的计划任务安装、卸载与一次性清理；
桌面端默认应用内调度，不再主动注册计划任务，仅在引导完成/设置页清理遗留任务。
"""

from __future__ import annotations

from typing import Any

from server.vault import service


def install_schedules(config: Any, *, runner: Any | None = None) -> dict[str, Any]:
    """按模式注册计划任务：客户端只装登录同步；服务端另装夜间整理。"""
    from server.vault import desktop

    desktop.apply_profile(config)
    tasks: list[dict[str, Any]] = []
    if config.sync_enabled:
        tasks.append(
            service.install_task(
                service.MODE_SYNC,
                account=config.account,
                local_root=config.local_root,
                runner=runner,
            ).to_dict()
        )
    if config.mode == desktop.MODE_SERVER and config.nightly_enabled:
        tasks.append(
            service.install_task(
                service.MODE_NIGHTLY,
                account=config.account,
                local_root=config.local_root,
                at=config.nightly_at,
                env_file=config.env_file,
                runner=runner,
            ).to_dict()
        )
    return {"ok": bool(tasks) and all(bool(item.get("ok")) for item in tasks), "tasks": tasks}


def uninstall_schedules(*, runner: Any | None = None) -> dict[str, Any]:
    tasks = [
        service.uninstall_task(mode, runner=runner).to_dict()
        for mode in (service.MODE_SYNC, service.MODE_NIGHTLY)
    ]
    return {"ok": all(bool(item.get("ok")) for item in tasks), "tasks": tasks}


def _task_missing(message: str) -> bool:
    text = str(message or "").strip().lower()
    return any(
        marker in text
        for marker in ("cannot find", "not exist", "找不到", "不存在", "没有")
    )


def cleanup_legacy_schedules(*, runner: Any | None = None) -> dict[str, Any]:
    """清理旧版 Windows 计划任务；任务本来不存在视为已清理成功。"""
    result = uninstall_schedules(runner=runner)
    removed: list[str] = []
    failures: list[str] = []
    for task in result.get("tasks", []):
        name = str(task.get("task_name") or task.get("mode") or "").strip()
        if task.get("ok"):
            if name:
                removed.append(name)
            continue
        message = str(task.get("message") or "").strip() or "未知错误"
        if not _task_missing(message):
            failures.append(f"{name}：{message}" if name else message)
    if failures:
        message = "旧版计划任务清理失败：" + "；".join(failures)
    elif removed:
        message = "已清理旧版计划任务：" + "、".join(removed)
    else:
        message = "未发现旧版计划任务"
    return {
        "ok": not failures,
        "removed": removed,
        "failures": failures,
        "tasks": result.get("tasks", []),
        "message": message,
    }


__all__ = ["cleanup_legacy_schedules", "install_schedules", "uninstall_schedules"]