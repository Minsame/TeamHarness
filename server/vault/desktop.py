"""个人金库轻量桌面程序的控制器（不依赖 GUI，可单独测试）。

两种运行模式：
- client：只做 vault 配置、同步、物化、状态 / 日志 / 冲突查看、登录时同步计划任务；
  不配置模型，不注册夜间整理任务。
- server：在 client 能力之外，配置模型环境文件并注册每日夜间整理任务。

GUI 只负责收集参数和展示结果；所有路径、配置校验收口在这里。
"""

from __future__ import annotations

import getpass
import os
import socket
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

import yaml

from server.vault import service
from server.vault.bootstrap import bootstrap, default_local_root
from server.vault.layout import vault_summary
from server.vault.materialize import materialize
from server.vault.paths import app_home
from server.vault.profile import (
    Profile,
    ensure_profile,
    get_active_account,
    load_profile,
    set_active_account,
)

MODE_CLIENT = "client"
MODE_SERVER = "server"
MODES: tuple[str, ...] = (MODE_CLIENT, MODE_SERVER)
MODE_LABELS = {MODE_CLIENT: "客户端", MODE_SERVER: "服务端"}

CONFIG_FILENAME = "desktop.yaml"
MODEL_ENV_FILENAME = "llm.env"
LLM_ENV_KEYS = ("LLM_PROVIDER", "LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL")


class DesktopError(ValueError):
    """桌面程序配置或操作错误（可直接显示给用户）。"""


def config_path() -> Path:
    return app_home() / CONFIG_FILENAME


def default_env_file() -> Path:
    return app_home() / MODEL_ENV_FILENAME


def default_account() -> str:
    """默认账号名：当前电脑名，取不到时回退系统用户名。"""
    for candidate in (
        socket.gethostname(),
        os.environ.get("COMPUTERNAME", ""),
        getpass.getuser(),
    ):
        value = str(candidate or "").strip()
        if value:
            return value
    return "personal"


def summarize_result(payload: Any) -> tuple[bool, str]:
    """把操作结果整理成 (是否成功, 具体结论)，供桌面界面直接展示。"""
    if not isinstance(payload, dict):
        return True, str(payload)

    if "ok" in payload:
        ok = bool(payload.get("ok"))
        if ok:
            message = str(payload.get("message") or "").strip()
            return True, message or "操作成功"
        message = str(payload.get("message") or "").strip()
        if not message:
            steps = [s for s in (payload.get("steps") or []) if isinstance(s, dict) and not s.get("ok")]
            if steps:
                first = steps[0]
                name = str(first.get("name") or "").strip()
                detail = str(first.get("detail") or "").strip()
                message = f"{name}：{detail}" if name and detail else (detail or name)
            tasks = [t for t in (payload.get("tasks") or []) if isinstance(t, dict) and not t.get("ok")]
            if not message and tasks:
                parts = []
                for task in tasks:
                    name = str(task.get("task_name") or task.get("mode") or "").strip()
                    detail = str(task.get("message") or "").strip() or "操作失败"
                    parts.append(f"{name}：{detail}" if name else detail)
                message = "；".join(parts)
            if not message and not payload.get("tasks") and "tasks" in payload:
                message = "没有可执行的任务（请至少勾选登录自动同步或夜间整理）"
            if not message:
                errors = [str(e).strip() for e in (payload.get("errors") or []) if str(e).strip()]
                message = "；".join(errors)
        return False, message or "操作失败，未返回具体原因（详见下方结果）"

    errors = [str(e).strip() for e in (payload.get("errors") or []) if str(e).strip()]
    counts = payload.get("counts") if isinstance(payload.get("counts"), dict) else None
    if errors:
        return False, "；".join(errors)
    if counts is not None:
        copied = int(counts.get("copied", 0) or 0)
        skipped = int(counts.get("skipped", 0) or 0)
        conflicts = int(counts.get("conflict", 0) or 0)
        errors_count = int(counts.get("error", 0) or 0)
        if errors_count:
            return False, f"物化出现 {errors_count} 个错误（复制 {copied}，跳过 {skipped}，冲突 {conflicts}）"
        message = f"已复制 {copied}，跳过 {skipped}"
        if conflicts:
            message += f"，冲突 {conflicts}（详见下方明细）"
        return True, message
    return True, "操作成功"


@dataclass
class DesktopConfig:
    mode: str = ""
    account: str = ""
    vault_url: str = ""
    local_root: str = ""
    remote: str = "origin"
    sync_enabled: bool = True
    nightly_enabled: bool = True
    nightly_at: str = service.DEFAULT_NIGHTLY_AT
    env_file: str = ""
    softwares: list[str] = field(default_factory=list)
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "mode": self.mode,
            "account": self.account,
            "vault_url": self.vault_url,
            "local_root": self.local_root,
            "remote": self.remote,
            "sync_enabled": self.sync_enabled,
            "softwares": list(self.softwares),
        }
        if self.mode == MODE_SERVER:
            data["nightly_enabled"] = self.nightly_enabled
            data["nightly_at"] = self.nightly_at
            data["env_file"] = self.env_file
        if self.updated_at:
            data["updated_at"] = self.updated_at
        return data


def _normalize_config(config: DesktopConfig) -> DesktopConfig:
    raw_mode = str(config.mode or "").strip().lower()
    if raw_mode not in MODES:
        raise DesktopError(f"未知运行模式：{config.mode!r}，可选：client / server")
    account = str(config.account or "").strip()
    if not account:
        raise DesktopError("账号名不能为空")
    remote = str(config.remote or "origin").strip() or "origin"
    softwares = [str(item).strip() for item in (config.softwares or []) if str(item).strip()]
    normalized = DesktopConfig(
        mode=raw_mode,
        account=account,
        vault_url=str(config.vault_url or "").strip(),
        local_root=str(config.local_root or "").strip(),
        remote=remote,
        sync_enabled=bool(config.sync_enabled),
        nightly_enabled=bool(config.nightly_enabled),
        nightly_at=str(config.nightly_at or service.DEFAULT_NIGHTLY_AT).strip(),
        env_file=str(config.env_file or "").strip(),
        softwares=softwares,
        updated_at=str(config.updated_at or ""),
    )
    if normalized.mode == MODE_CLIENT:
        # 客户端不持有模型配置，避免误把密钥留给客户端任务
        normalized.nightly_enabled = False
        normalized.nightly_at = ""
        normalized.env_file = ""
    else:
        try:
            normalized.nightly_at = service.validate_time(normalized.nightly_at)
        except ValueError as exc:
            raise DesktopError(f"夜间整理时间不合法：{exc}") from exc
        normalized.env_file = normalized.env_file or str(default_env_file())
    return normalized


def load_config() -> DesktopConfig | None:
    """读取本机桌面配置；文件不存在返回 None，损坏抛 DesktopError。"""
    path = config_path()
    if not path.is_file():
        return None
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise DesktopError(f"桌面配置读取失败：{path}：{exc}") from exc
    if not isinstance(raw, dict):
        raise DesktopError(f"桌面配置格式不正确：{path}")
    mode = str(raw.get("mode") or "").strip().lower()
    if mode not in MODES:
        raise DesktopError(f"桌面配置缺少合法 mode：{path}")
    try:
        return _normalize_config(
            DesktopConfig(
                mode=mode,
                account=str(raw.get("account") or "").strip(),
                vault_url=str(raw.get("vault_url") or ""),
                local_root=str(raw.get("local_root") or ""),
                remote=str(raw.get("remote") or "origin"),
                sync_enabled=bool(raw.get("sync_enabled", True)),
                nightly_enabled=bool(raw.get("nightly_enabled", True)),
                nightly_at=str(raw.get("nightly_at") or service.DEFAULT_NIGHTLY_AT),
                env_file=str(raw.get("env_file") or ""),
                softwares=list(raw.get("softwares") or []),
                updated_at=str(raw.get("updated_at") or ""),
            )
        )
    except (DesktopError, ValueError) as exc:
        raise DesktopError(f"桌面配置不合法：{exc}") from exc


def save_config(config: DesktopConfig) -> DesktopConfig:
    """校验并原子写出桌面配置，返回归一化后的配置。"""
    normalized = _normalize_config(config)
    normalized.updated_at = datetime.now().isoformat(timespec="seconds")
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(normalized.to_dict(), sort_keys=False, allow_unicode=True)
    tmp = path.with_suffix(".yaml.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return normalized


def _parse_env_file(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return {}
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def read_model_config(config: DesktopConfig | None = None) -> dict[str, str]:
    """读取服务端模型配置（给设置界面回填用；客户端模式返回空）。"""
    cfg = config or load_config()
    if cfg is None or cfg.mode != MODE_SERVER:
        return {"LLM_PROVIDER": "", "LLM_BASE_URL": "", "LLM_API_KEY": "", "LLM_MODEL": ""}
    env_file = Path(cfg.env_file) if cfg.env_file else default_env_file()
    values = _parse_env_file(env_file)
    return {key: values.get(key, "") for key in LLM_ENV_KEYS}


def save_model_config(
    config: DesktopConfig,
    *,
    provider: str = "openai",
    base_url: str = "",
    api_key: str = "",
    model: str = "",
) -> Path:
    """只在服务端模式写模型环境文件；客户端模式直接拒绝。"""
    if config.mode != MODE_SERVER:
        raise DesktopError("客户端模式不配置模型，请切换到服务端模式")
    provider_value = (provider or "openai").strip().lower()
    if provider_value not in ("openai", "anthropic"):
        raise DesktopError(f"未知模型提供方：{provider!r}，可选 openai / anthropic")
    base_value = (base_url or "").strip()
    model_value = (model or "").strip()
    if not base_value:
        raise DesktopError("LLM_BASE_URL 不能为空")
    if not model_value:
        raise DesktopError("LLM_MODEL 不能为空")
    target = Path(config.env_file) if config.env_file else default_env_file()
    existing = _parse_env_file(target)
    api_value = (api_key or "").strip() or existing.get("LLM_API_KEY", "")
    if not api_value:
        raise DesktopError("LLM_API_KEY 不能为空")
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"LLM_PROVIDER={provider_value}",
        f"LLM_BASE_URL={base_value}",
        f"LLM_API_KEY={api_value}",
        f"LLM_MODEL={model_value}",
    ]
    tmp = target.with_suffix(".env.tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(target)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    config.env_file = str(target)
    return target


def apply_profile(config: DesktopConfig) -> Profile:
    """把配置里的账号 / vault 路径落到本机 profile 并设为激活账号。"""
    if not config.account:
        raise DesktopError("账号名不能为空")
    try:
        profile = ensure_profile(
            config.account,
            vault_url=config.vault_url,
            local_root=config.local_root,
        )
        set_active_account(config.account)
    except (OSError, ValueError) as exc:
        raise DesktopError(f"保存账号配置失败：{exc}") from exc
    return profile


def vault_root_of(config: DesktopConfig) -> Path:
    if config.local_root:
        return Path(config.local_root)
    profile = load_profile(config.account)
    if profile is not None and profile.local_root:
        return Path(profile.local_root)
    return Path(default_local_root(config.account))


def bootstrap_from_config(
    config: DesktopConfig,
    *,
    force: bool = False,
    softwares: Sequence[str] | None = None,
) -> dict[str, Any]:
    """克隆 / 初始化 vault 并生成骨架、物化与上下文快照。"""
    apply_profile(config)
    targets = list(softwares) if softwares is not None else (config.softwares or None)
    result = bootstrap(
        config.account,
        vault_url=config.vault_url,
        local_root=config.local_root or None,
        force=force,
        softwares=targets,
    )
    return result.to_dict()


def materialize_from_config(
    config: DesktopConfig,
    *,
    force: bool = False,
    softwares: Sequence[str] | None = None,
) -> dict[str, Any]:
    apply_profile(config)
    root = vault_root_of(config)
    if not root.is_dir():
        raise DesktopError(f"vault 目录不存在：{root}（请先初始化）")
    targets = list(softwares) if softwares is not None else (config.softwares or None)
    report = materialize(
        root,
        account=config.account,
        softwares=targets,
        force=force,
    )
    return report.to_dict()


def sync_now(config: DesktopConfig) -> dict[str, Any]:
    apply_profile(config)
    result = service.run_once(
        service.MODE_SYNC,
        account=config.account,
        local_root=config.local_root,
        remote=config.remote or "origin",
    )
    return result.to_dict()


def nightly_now(
    config: DesktopConfig,
    *,
    force: bool = False,
    use_llm: bool = True,
) -> dict[str, Any]:
    if config.mode != MODE_SERVER:
        raise DesktopError("客户端模式不提供夜间整理，请切换到服务端模式")
    apply_profile(config)
    result = service.run_once(
        service.MODE_NIGHTLY,
        account=config.account,
        local_root=config.local_root,
        env_file=config.env_file,
        use_llm=use_llm,
        force=force,
        remote=config.remote or "origin",
    )
    return result.to_dict()


def install_schedules(
    config: DesktopConfig,
    *,
    runner: Any | None = None,
) -> dict[str, Any]:
    """按模式注册计划任务：客户端只装登录同步；服务端另装夜间整理。"""
    apply_profile(config)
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
    if config.mode == MODE_SERVER and config.nightly_enabled:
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


def list_conflicts(root: Path | str) -> list[dict[str, Any]]:
    """列出 sync-conflicts/ 下的冲突留档目录。"""
    base = Path(root) / "sync-conflicts"
    if not base.is_dir():
        return []
    results: list[dict[str, Any]] = []
    for folder in sorted(base.iterdir(), key=lambda p: p.name, reverse=True):
        if not folder.is_dir():
            continue
        files = [
            str(path.relative_to(folder)).replace("\\", "/")
            for path in sorted(folder.rglob("*"))
            if path.is_file()
        ]
        results.append({"name": folder.name, "path": str(folder), "files": files[:50]})
    return results


def tail_log(lines: int = 80) -> str:
    path = service.log_path()
    if not path.is_file():
        return ""
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(content[-max(1, int(lines)):])


def status_snapshot(
    config: DesktopConfig | None = None,
    *,
    query_tasks: bool = True,
    log_lines: int = 40,
) -> dict[str, Any]:
    """汇总当前模式、账号、vault、计划任务、最近运行与冲突。"""
    cfg = config if config is not None else load_config()
    active = get_active_account()
    profile = load_profile(cfg.account) if cfg and cfg.account else None
    root = vault_root_of(cfg) if cfg else None
    root_exists = bool(root and root.is_dir())
    summary = vault_summary(root) if root_exists and root is not None else {}
    tasks: dict[str, Any] = {}
    if query_tasks:
        for mode in (service.MODE_SYNC, service.MODE_NIGHTLY):
            if cfg and cfg.mode == MODE_CLIENT and mode == service.MODE_NIGHTLY:
                continue
            tasks[mode] = service.query_task(mode).to_dict()
    return {
        "mode": cfg.mode if cfg else "",
        "mode_label": MODE_LABELS.get(cfg.mode, "") if cfg else "",
        "active_account": active,
        "account": cfg.account if cfg else (active or ""),
        "vault_url": cfg.vault_url if cfg else "",
        "local_root": str(root) if root else "",
        "vault_ready": root_exists,
        "device_id": profile.device_id if profile else "",
        "vault_summary": {
            "harness_total": summary.get("harness_total", 0),
            "rules_total": summary.get("rules_total", 0),
            "projects": summary.get("projects", []),
            "harness": summary.get("harness", {}),
        },
        "tasks": tasks,
        "last_run": service.last_run(),
        "conflicts": list_conflicts(root) if root_exists and root is not None else [],
        "log_tail": tail_log(log_lines),
        "windows": service.is_windows(),
    }


def is_ready_to_run(config: DesktopConfig) -> bool:
    return bool(config.account and (config.local_root or load_profile(config.account)))


def _ensure_std_streams() -> None:
    """无控制台窗口的打包程序下 stdout/stderr 可能为 None，避免 print 崩溃。"""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    """桌面程序入口；`--run-service` 时复用后台任务 CLI（计划任务无窗口调用）。"""
    _ensure_std_streams()
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "--run-service":
        return service.main(args[1:])
    if args and args[0] == "--headless-status":
        import json

        print(json.dumps(status_snapshot(query_tasks=False), ensure_ascii=False, indent=2))
        return 0
    from server.vault.desktop_ui import run_desktop

    return run_desktop()


__all__ = [
    "CONFIG_FILENAME",
    "DesktopConfig",
    "DesktopError",
    "LLM_ENV_KEYS",
    "MODE_CLIENT",
    "MODE_LABELS",
    "MODE_SERVER",
    "MODES",
    "MODEL_ENV_FILENAME",
    "apply_profile",
    "bootstrap_from_config",
    "config_path",
    "default_account",
    "default_env_file",
    "install_schedules",
    "is_ready_to_run",
    "list_conflicts",
    "load_config",
    "main",
    "materialize_from_config",
    "nightly_now",
    "read_model_config",
    "save_config",
    "save_model_config",
    "status_snapshot",
    "summarize_result",
    "sync_now",
    "tail_log",
    "uninstall_schedules",
    "vault_root_of",
]