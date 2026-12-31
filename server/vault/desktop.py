"""个人金库轻量桌面程序的控制器（不依赖 GUI，可单独测试）。

两种运行模式：
- client：做 vault 配置、同步、物化、状态 / 日志 / 冲突查看；
  不配置模型，不启用夜间整理。
- server：在 client 能力之外，配置模型环境文件并启用夜间整理。

后台同步与夜间整理默认由桌面程序运行时在应用内调度，不再注册 Windows 计划任务；
保留 install_schedules/uninstall_schedules 仅供旧版兼容与清理。
GUI 只负责收集参数和展示结果；所有路径、配置校验收口在这里。
"""

from __future__ import annotations

import getpass
import os
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlparse

import yaml

from server.vault import contribution, failures, service, skills
from server.vault import platform_tokens
from server.vault.desktop_legacy import cleanup_legacy_schedules, install_schedules, uninstall_schedules
from server.vault.bootstrap import bootstrap, default_local_root
from server.vault.layout import vault_summary
from server.vault.materialize import detect_softwares, materialize
from server.vault.paths import app_home
from server.vault.profile import (
    Profile,
    ensure_profile,
    get_active_account,
    load_profile,
    set_active_account,
    update_profile_extras,
)

MODE_CLIENT = "client"
MODE_SERVER = "server"
MODES: tuple[str, ...] = (MODE_CLIENT, MODE_SERVER)
MODE_LABELS = {MODE_CLIENT: "客户端", MODE_SERVER: "服务端"}

CONFIG_FILENAME = "desktop.yaml"
MODEL_ENV_FILENAME = "llm.env"
LLM_ENV_KEYS = ("LLM_PROVIDER", "LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL")

MODEL_PRESETS: tuple[dict[str, str], ...] = (
    {
        "provider": "openai",
        "label": "OpenAI 兼容服务",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "hint": "OpenAI 官方、其他 OpenAI 兼容代理或本地 vLLM 可直接改这里的地址和模型名",
    },
    {
        "provider": "openai",
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "hint": "DeepSeek 官方兼容接口；模型名以账号可用模型为准",
    },
    {
        "provider": "openai",
        "label": "Moonshot 月之暗面",
        "base_url": "https://api.moonshot.cn/v1",
        "model": "moonshot-v1-8k",
        "hint": "Moonshot 官方兼容接口；模型名以账号可用模型为准",
    },
    {
        "provider": "openai",
        "label": "通义千问",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
        "hint": "通义千问兼容模式；模型名以账号可用模型为准",
    },
    {
        "provider": "openai",
        "label": "本地 vLLM",
        "base_url": "http://127.0.0.1:8000/v1",
        "model": "Qwen2.5-7B-Instruct",
        "hint": "本地 vLLM 服务；模型名必须与已加载模型一致",
    },
    {
        "provider": "anthropic",
        "label": "Anthropic Claude",
        "base_url": "https://api.anthropic.com",
        "model": "claude-sonnet-4-5",
        "hint": "Anthropic 官方或兼容代理",
    },
)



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


SSH_KEY_TYPES = ("id_ed25519", "id_ecdsa", "id_rsa")
SSH_KEY_SUFFIX = ".pub"


def is_ssh_url(url: str) -> bool:
    """判断仓库地址是否为 SSH 形式（git@host:path 或 ssh://）。"""
    text = str(url or "").strip().lower()
    return text.startswith("ssh://") or (text.startswith("git@") and ":" in text)


def ssh_repo_host(url: str) -> str:
    """从 SSH 仓库地址提取主机名；无法识别时返回空字符串。"""
    text = str(url or "").strip()
    if not is_ssh_url(text):
        return ""
    if text.lower().startswith("ssh://"):
        try:
            return (urlparse(text).hostname or "").lower()
        except ValueError:
            return ""
    _, _, rest = text.partition("@")
    host, _, _ = rest.partition(":")
    return host.strip().lower()


def ssh_dir() -> Path:
    override = os.environ.get("HARNESS_SSH_DIR", "").strip()
    if override:
        return Path(override)
    return Path.home() / ".ssh"


def find_ssh_keygen() -> str | None:
    """查找 ssh-keygen：PATH、Git for Windows 安装目录、Windows OpenSSH。"""
    found = shutil.which("ssh-keygen")
    if found:
        return found
    candidates: list[Path] = []
    git_exe = shutil.which("git")
    if git_exe:
        git_path = Path(git_exe).resolve()
        # cmd/git.exe 或 bin/git.exe 上溯到安装根目录
        for parent in (git_path.parent, git_path.parent.parent, git_path.parent.parent.parent):
            candidates.extend(
                [
                    parent / "usr" / "bin" / "ssh-keygen.exe",
                    parent / "bin" / "ssh-keygen",
                    parent / "ssh-keygen.exe",
                ]
            )
    if os.name == "nt":
        candidates.append(Path(r"C:\Windows\System32\OpenSSH\ssh-keygen.exe"))
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def _ssh_key_candidates(key_path: Path | None = None) -> list[Path]:
    if key_path is not None:
        path = Path(key_path)
        return [path.with_suffix("") if path.suffix == SSH_KEY_SUFFIX else path]
    base = ssh_dir()
    return [base / name for name in SSH_KEY_TYPES]


def _find_existing_ssh_key(key_path: Path | None = None) -> Path | None:
    candidates = _ssh_key_candidates(key_path)
    for path in candidates:
        if path.is_file() or Path(str(path) + SSH_KEY_SUFFIX).is_file():
            return path
    return None


def ssh_public_key_info(key_path: Path | None = None) -> dict[str, Any]:
    """返回本机已有 SSH 公钥信息（不生成、不修改文件）。"""
    key = _find_existing_ssh_key(key_path)
    if key is None:
        default = _ssh_key_candidates(key_path)[0]
        return {
            "exists": False,
            "private_key_path": str(default),
            "public_key_path": str(default) + SSH_KEY_SUFFIX,
            "public_key": "",
            "message": f"尚未找到 SSH 密钥：{default}",
        }
    pub_path = Path(str(key) + SSH_KEY_SUFFIX)
    public_key = ""
    error = ""
    if pub_path.is_file():
        try:
            public_key = pub_path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError as exc:
            error = f"读取公钥失败：{exc}"
    if not public_key:
        keygen = find_ssh_keygen()
        if keygen:
            try:
                completed = subprocess.run(
                    [keygen, "-y", "-f", str(key)],
                    capture_output=True,
                    text=True,
                    stdin=subprocess.DEVNULL,
                    timeout=10,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                completed = None
                error = error or f"无法从私钥导出公钥：{exc}"
            if completed is not None and completed.returncode == 0 and completed.stdout.strip():
                public_key = completed.stdout.strip()
                if not path_is_writable(pub_path):
                    error = f"公钥文件写入失败：{pub_path}"
                else:
                    try:
                        pub_path.write_text(public_key + "\n", encoding="utf-8")
                    except OSError as exc:
                        error = f"写入公钥文件失败：{exc}"
            elif completed is not None:
                error = error or (completed.stderr.strip() or "无法从私钥导出公钥（私钥可能带口令）")
        else:
            error = error or "未找到 ssh-keygen，无法读取或生成 SSH 公钥"
    return {
        "exists": bool(public_key),
        "private_key_path": str(key),
        "public_key_path": str(pub_path),
        "public_key": public_key,
        "message": error or ("已找到 SSH 公钥" if public_key else "SSH 公钥为空"),
    }


def path_is_writable(path: Path) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        return os.access(path.parent, os.W_OK)
    except OSError:
        return False


def ensure_ssh_key(key_path: Path | None = None) -> dict[str, Any]:
    """确保本机存在 SSH 密钥；没有时生成 ed25519 并返回公钥供用户添加到账号。"""
    existing = _find_existing_ssh_key(key_path)
    if existing is not None:
        info = ssh_public_key_info(key_path)
        info["ok"] = bool(info.get("exists"))
        info["created"] = False
        if not info["ok"] and not info.get("message"):
            info["message"] = "SSH 公钥不可用"
        if info["ok"]:
            info["message"] = f"已使用本机已有 SSH 公钥：{info['public_key_path']}"
        return info

    target = _ssh_key_candidates(key_path)[0]
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target.parent, 0o700)
    except OSError:
        pass
    keygen = find_ssh_keygen()
    if not keygen:
        return {
            "ok": False,
            "created": False,
            "exists": False,
            "private_key_path": str(target),
            "public_key_path": str(target) + SSH_KEY_SUFFIX,
            "public_key": "",
            "message": "未找到 ssh-keygen，请先安装 Git for Windows 或 Windows OpenSSH Client",
        }
    comment = f"personal-vault@{default_account()}"
    completed = subprocess.run(
        [keygen, "-t", "ed25519", "-N", "", "-C", comment, "-f", str(target)],
        capture_output=True,
        text=True,
        timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip() or f"exit={completed.returncode}"
        return {
            "ok": False,
            "created": False,
            "exists": False,
            "private_key_path": str(target),
            "public_key_path": str(target) + SSH_KEY_SUFFIX,
            "public_key": "",
            "message": f"生成 SSH 密钥失败：{detail}",
        }
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    info = ssh_public_key_info(target)
    info["ok"] = bool(info.get("exists"))
    info["created"] = bool(info.get("exists"))
    if info["ok"]:
        info["message"] = f"已生成新的 SSH 密钥：{info['public_key_path']}"
    return info


def ssh_add_instruction(url: str = "") -> str:
    """给出把公钥添加到代码托管平台的简短指引。"""
    host = ssh_repo_host(url)
    if host.endswith("gitee.com"):
        return "复制下面的公钥，打开 Gitee → 设置 → SSH 公钥 → 添加公钥；完成后重新点击“初始化 / 拉取仓库”。"
    if host.endswith("github.com"):
        return "复制下面的公钥，打开 GitHub → Settings → SSH and GPG keys → New SSH key；完成后重新点击“初始化 / 拉取仓库”。"
    if "gitlab" in host:
        return "复制下面的公钥，打开 GitLab → Preferences → SSH Keys 添加；完成后重新点击“初始化 / 拉取仓库”。"
    return "复制下面的公钥，添加到代码托管平台的账号设置 → SSH 公钥；完成后重新点击“初始化 / 拉取仓库”。"


def _append_git_auth_hint(message: str) -> str:
    lower = message.lower()
    if "permission denied (publickey)" in lower or "publickey" in lower:
        hint = "SSH 公钥未通过认证：点击“SSH 公钥”复制本机公钥并添加到代码托管平台账号后重试"
        if hint not in message:
            return f"{message}\n{hint}"
    if "host key verification failed" in lower:
        hint = "首次连接该主机会要求确认主机指纹；请在终端执行一次 git clone 或 ssh -T 确认后重试"
        if hint not in message:
            return f"{message}\n{hint}"
    return message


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
        message = message or "操作失败，未返回具体原因（详见下方结果）"
        return False, _append_git_auth_hint(message)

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
    auto_update_enabled: bool = True
    nightly_enabled: bool = True
    nightly_at: str = service.DEFAULT_NIGHTLY_AT
    env_file: str = ""
    softwares: list[str] = field(default_factory=list)
    onboarding_completed: bool = False
    contribution_mode: str = contribution.MODE_DIRECT
    fork_url: str = ""
    contributor_account: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "mode": self.mode,
            "account": self.account,
            "vault_url": self.vault_url,
            "local_root": self.local_root,
            "remote": self.remote,
            "sync_enabled": self.sync_enabled,
            "auto_update_enabled": self.auto_update_enabled,
            "softwares": list(self.softwares),
            "onboarding_completed": self.onboarding_completed,
            "contribution_mode": self.contribution_mode,
        }
        if self.contribution_mode == contribution.MODE_FORK:
            data["fork_url"] = self.fork_url
            data["contributor_account"] = self.contributor_account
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
    try:
        contribution_mode = contribution.normalize_mode(config.contribution_mode)
    except contribution.ContributionError as exc:
        raise DesktopError(str(exc)) from exc
    fork_url = str(config.fork_url or "").strip()
    contributor = str(config.contributor_account or "").strip()
    if contribution_mode == contribution.MODE_FORK and not (fork_url or contributor):
        raise DesktopError("Fork 模式需要填写贡献者账号或 Fork 仓库地址")
    normalized = DesktopConfig(
        mode=raw_mode,
        account=account,
        vault_url=str(config.vault_url or "").strip(),
        local_root=str(config.local_root or "").strip(),
        remote=remote,
        sync_enabled=bool(config.sync_enabled),
        auto_update_enabled=bool(config.auto_update_enabled),
        nightly_enabled=bool(config.nightly_enabled),
        nightly_at=str(config.nightly_at or service.DEFAULT_NIGHTLY_AT).strip(),
        env_file=str(config.env_file or "").strip(),
        softwares=softwares,
        onboarding_completed=bool(config.onboarding_completed),
        contribution_mode=contribution_mode,
        fork_url=fork_url,
        contributor_account=contributor,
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
                auto_update_enabled=bool(raw.get("auto_update_enabled", True)),
                nightly_enabled=bool(raw.get("nightly_enabled", True)),
                nightly_at=str(raw.get("nightly_at") or service.DEFAULT_NIGHTLY_AT),
                env_file=str(raw.get("env_file") or ""),
                softwares=list(raw.get("softwares") or []),
                onboarding_completed=bool(raw.get("onboarding_completed", False)),
                contribution_mode=str(raw.get("contribution_mode") or contribution.MODE_DIRECT),
                fork_url=str(raw.get("fork_url") or ""),
                contributor_account=str(raw.get("contributor_account") or ""),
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


def model_preset(provider: str) -> dict[str, str]:
    value = (provider or "openai").strip().lower()
    return next((item for item in MODEL_PRESETS if item["provider"] == value), MODEL_PRESETS[0])


def model_preset_for_label(label: str) -> dict[str, str]:
    return next((item for item in MODEL_PRESETS if item["label"] == label), MODEL_PRESETS[0])


def test_model_connection(
    config: DesktopConfig,
    *,
    provider: str,
    base_url: str,
    api_key: str,
    model: str,
    timeout_seconds: int = 8,
    provider_factory: Any | None = None,
) -> dict[str, Any]:
    if config.mode != MODE_SERVER:
        raise DesktopError("客户端模式不配置模型，请切换到服务端模式")
    preset = model_preset(provider)
    base_value = (base_url or "").strip()
    model_value = (model or "").strip()
    env_file = Path(config.env_file) if config.env_file else default_env_file()
    existing = _parse_env_file(env_file)
    api_value = (api_key or "").strip() or existing.get("LLM_API_KEY", "")
    if not base_value:
        raise DesktopError("请填写模型接口地址")
    if not model_value:
        raise DesktopError("请填写模型名")
    if not api_value:
        raise DesktopError("请填写 API 密钥")

    factory = provider_factory
    if factory is None:
        from server.distill_personal.llm_provider import create_llm_provider

        factory = create_llm_provider
    try:
        provider_obj = factory(
            provider=preset["provider"],
            base_url=base_value,
            api_key=api_value,
            model=model_value,
            timeout_seconds=timeout_seconds,
        )
        result = provider_obj.chat(
            [{"role": "user", "content": "ping"}],
            max_tokens=1,
            temperature=0.0,
        )
        return {"ok": True, "message": f"连接成功：{result.get('model') or model_value}"}
    except Exception as exc:  # noqa: BLE001 - 界面需要统一展示连接失败原因
        detail = str(exc).strip() or type(exc).__name__
        return {"ok": False, "message": f"连接失败：{detail}"}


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
        updated = update_profile_extras(
            config.account,
            contribution_mode=config.contribution_mode,
            fork_url=config.fork_url,
            contributor_account=config.contributor_account,
        )
        if updated is not None:
            profile = updated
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


def harvest_skill_changes(
    config: DesktopConfig,
    reason: str = "",
    scenario: str = "",
    *,
    targets: Sequence[str] | None = None,
) -> dict[str, Any]:
    """把工具侧技能修改回传金库；原因/场景缺省由 skills 模块读取模型便签。"""
    root = vault_root_of(config)
    if not root.is_dir():
        raise DesktopError(f"vault 目录不存在：{root}（请先初始化）")
    softwares = list(config.softwares) if config.softwares else detect_softwares()
    return skills.harvest_skill_changes(
        root, reason=reason, scenario=scenario,
        targets=list(targets) if targets else None, softwares=softwares,
    )


def sync_now(config: DesktopConfig) -> dict[str, Any]:
    apply_profile(config)
    softwares = list(config.softwares) if config.softwares else detect_softwares()
    result = service.run_once(
        service.MODE_SYNC,
        account=config.account,
        local_root=config.local_root,
        remote=config.remote or "origin",
        contribution_mode=config.contribution_mode,
        fork_url=config.fork_url,
        contributor_account=config.contributor_account,
        softwares=softwares,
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
    """汇总当前模式、账号、vault、调度状态、最近运行与冲突。"""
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
    ssh_info = ssh_public_key_info()
    detected = detect_softwares()
    softwares = list(cfg.softwares) if cfg and cfg.softwares else detected
    pending_skill = (
        skills.pending_harvest(root, softwares=softwares)
        if root_exists and root is not None
        else {"ok": True, "pending": [], "count": 0}
    )
    failure_listing = (
        failures.list_failures(root, status="open", limit=10)
        if root_exists and root is not None
        else {"ok": True, "total": 0, "open_total": 0, "items": []}
    )
    model_values = read_model_config(cfg)
    model_ready = all(model_values.get(key) for key in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"))
    return {
        "mode": cfg.mode if cfg else "",
        "mode_label": MODE_LABELS.get(cfg.mode, "") if cfg else "",
        "active_account": active,
        "account": cfg.account if cfg else (active or ""),
        "vault_url": cfg.vault_url if cfg else "",
        "local_root": str(root) if root else "",
        "vault_ready": root_exists,
        "device_id": profile.device_id if profile else "",
        "contribution_mode": cfg.contribution_mode if cfg else "",
        "contribution_label": (
            contribution.MODE_LABELS.get(cfg.contribution_mode, cfg.contribution_mode) if cfg else ""
        ),
        "fork_url": cfg.fork_url if cfg else "",
        "contributor_account": cfg.contributor_account if cfg else "",
        "ssh_key": {
            "exists": bool(ssh_info.get("exists")),
            "public_key_path": ssh_info.get("public_key_path", ""),
        },
        "vault_summary": {
            "harness_total": summary.get("harness_total", 0),
            "rules_total": summary.get("rules_total", 0),
            "projects": summary.get("projects", []),
            "harness": summary.get("harness", {}),
        },
        "tasks": tasks,
        "scheduler": {
            "running": False,
            "mode": cfg.mode if cfg else "",
            "note": "后台调度仅在桌面程序运行期间执行，关闭窗口或退出即停止",
        },
        "last_run": service.last_run(),
        "conflicts": list_conflicts(root) if root_exists and root is not None else [],
        "log_tail": tail_log(log_lines),
        "windows": service.is_windows(),
        "detected_softwares": detected,
        "pending_skill_changes": pending_skill,
        "failures": failure_listing,
        "model": model_values,
        "model_ready": model_ready,
    }


def _schedule_checks(cfg: DesktopConfig, snap: dict[str, Any]) -> list[dict[str, Any]]:
    wants_sync = bool(cfg.sync_enabled)
    wants_nightly = cfg.mode == MODE_SERVER and bool(cfg.nightly_enabled)
    if not wants_sync and not wants_nightly:
        return []
    status = snap.get("scheduler") if isinstance(snap.get("scheduler"), dict) else {}
    if status.get("running"):
        detail = "应用内后台调度运行中；隐藏到托盘可继续运行，关闭窗口或托盘退出会停止任务。"
        if wants_nightly:
            next_label = str(status.get("next_run_label") or status.get("next_run_at") or "").strip()
            if next_label:
                detail += f" 下次夜间整理：{next_label}。"
        return [{
            "id": "scheduler",
            "level": "ok",
            "title": "应用内后台调度运行中",
            "detail": detail,
            "action": "",
            "action_label": "",
        }]
    return [{
        "id": "scheduler",
        "level": "warn",
        "title": "应用内后台调度未启动",
        "detail": "后台同步/夜间整理只在程序运行时执行，关闭窗口或退出即停止；不会写入 Windows 计划任务。",
        "action": "",
        "action_label": "",
    }]


def readiness_checks(
    config: DesktopConfig | None = None,
    snapshot: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    cfg = config if config is not None else load_config()
    if cfg is None:
        raise DesktopError("尚未完成初始配置")
    snap = snapshot or status_snapshot(cfg, query_tasks=False)
    checks: list[dict[str, Any]] = []

    if not snap.get("vault_ready"):
        checks.append({
            "id": "vault",
            "level": "error",
            "title": "vault 目录还没初始化",
            "detail": "初始化后才能写入规则、记忆和技能文件。",
            "action": "bootstrap",
            "action_label": "初始化 / 拉取仓库",
        })
    else:
        checks.append({
            "id": "vault",
            "level": "ok",
            "title": "vault 目录已就绪",
            "detail": f"本地保存位置：{snap.get('local_root') or '默认目录'}",
            "action": "",
            "action_label": "",
        })

    if not cfg.vault_url:
        checks.append({
            "id": "remote",
            "level": "warn",
            "title": "未配置远端仓库",
            "detail": "当前只在本机保存；需要多台电脑同步时再填写 Git 仓库地址。",
            "action": "",
            "action_label": "",
        })
    elif is_ssh_url(cfg.vault_url) and not snap.get("ssh_key", {}).get("exists"):
        checks.append({
            "id": "ssh",
            "level": "error",
            "title": "SSH 公钥未就绪",
            "detail": "需要复制公钥并添加到代码托管平台账号后才能拉取或推送。",
            "action": "ssh",
            "action_label": "查看公钥",
        })
    else:
        checks.append({
            "id": "remote",
            "level": "ok",
            "title": "远端仓库已填写",
            "detail": "首次连接失败时，检查公钥是否已添加到代码托管平台。",
            "action": "",
            "action_label": "",
        })

    if cfg.mode == MODE_SERVER:
        missing = [
            label
            for key, label in (("LLM_BASE_URL", "接口地址"), ("LLM_API_KEY", "密钥"), ("LLM_MODEL", "模型名"))
            if not snap.get("model", {}).get(key)
        ]
        if missing:
            checks.append({
                "id": "model",
                "level": "warn",
                "title": "模型尚未配置完整",
                "detail": f"缺少：{ '、'.join(missing) }；未配置模型时只做确定性整理。",
                "action": "model",
                "action_label": "打开模型配置",
            })
        else:
            checks.append({
                "id": "model",
                "level": "ok",
                "title": "模型配置已就绪",
                "detail": "夜间整理可调用模型完成提炼、合并和画像整理。",
                "action": "",
                "action_label": "",
            })

    checks.extend(_schedule_checks(cfg, snap))

    last_run = snap.get("last_run")
    if last_run and not last_run.get("ok"):
        action = "nightly" if last_run.get("mode") == service.MODE_NIGHTLY else "sync"
        checks.append({
            "id": "last-run",
            "level": "error",
            "title": "最近一次运行失败",
            "detail": last_run.get("message") or "请查看服务日志中的具体原因。",
            "action": action,
            "action_label": "立即重试",
        })

    failure_listing = snap.get("failures") or {}
    open_failures = int(failure_listing.get("open_total") or 0)
    if open_failures:
        failure_items = failure_listing.get("items") or []
        ids = "、".join(str(item.get("id") or "") for item in failure_items[:3])
        first_message = str((failure_items[0] if failure_items else {}).get("message") or "")
        checks.append({
            "id": "failures",
            "level": "error" if any(item.get("category") == "model_fix" for item in failure_items) else "warn",
            "title": f"失败收件箱有 {open_failures} 条未解决",
            "detail": (
                f"待处理：{ids or '查看失败收件箱'}；{(first_message[:140])}。"
                "错误已持久化，模型下次读取上下文会看到并按 next_actions 修复。"
            ),
            "action": "failures",
            "action_label": "查看失败",
        })

    if snap.get("conflicts"):
        checks.append({
            "id": "conflicts",
            "level": "warn",
            "title": "存在冲突留档",
            "detail": "同步时未能自动合并的文件已保留在冲突留档中。",
            "action": "conflicts",
            "action_label": "查看冲突",
        })

    if snap.get("vault_ready") and not snap.get("detected_softwares"):
        checks.append({
            "id": "software",
            "level": "warn",
            "title": "未探测到已安装编码工具",
            "detail": "物化后规则文件会进入支持的编码工具记忆目录。",
            "action": "materialize",
            "action_label": "物化到本机",
        })
    pending_skill = snap.get("pending_skill_changes") or {}
    if pending_skill.get("pending"):
        names = "、".join(str(item.get("name") or "") for item in pending_skill["pending"][:5])
        checks.append({
            "id": "pending-skill-changes",
            "level": "warn",
            "title": f"检测到 {len(pending_skill['pending'])} 个工具侧技能修改待回传",
            "detail": f"待回传：{names}；模型便签会随同步自动回传，缺便签项已写入失败收件箱等待模型补写，其他设备和服务器同步后可见这些修改。",
            "action": "harvest",
            "action_label": "回传技能修改",
        })
    return checks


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
    platform_tokens.apply_startup_tokens()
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
    "harvest_skill_changes",
    "is_ready_to_run",
    "list_conflicts",
    "load_config",
    "main",
    "materialize_from_config",
    "model_preset",
    "model_preset_for_label",
    "MODEL_PRESETS",
    "nightly_now",
    "readiness_checks",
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