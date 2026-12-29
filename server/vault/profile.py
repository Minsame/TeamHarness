"""账号 profile：账号 → 本机配置目录与稳定 device_id。

一个 profile 记录三件必须跨会话稳定的东西：
- `account`：登录身份（原样保存，不折叠）
- `device_id`：本机在这台机器上的稳定标识，采集器用它给会话分片，
  保证两台机器永远不会写同一个会话文件（这是 Git 装日志不冲突的前提）
- `local_root`：这台机器上 vault 仓库落在哪

凭据（Git token、服务端 API Key）**不进 profile.yaml**，只写「去哪取」的指针，
实际值由操作系统钥匙串管理（M2 接入）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from server.vault.paths import (
    active_pointer,
    app_home,
    account_slug,
    profile_dir,
    profiles_root,
)

PROFILE_FILENAME = "profile.yaml"

# device_id 长度：10 位十六进制足够单账号多设备不撞，又不会把文件名拖得太长
_DEVICE_ID_LEN = 10


def _utcnow_iso() -> str:
    """统一 ISO 时间字符串（带时区，便于跨机器比较）。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_device_id() -> str:
    """生成一次性 device_id。

    用随机而不是主机名/CPU 指纹：主机名会重名、指纹采集容易被安全软件拦，
    而 device_id 的唯一要求只是「同一个账号下不重复」。
    """
    return uuid.uuid4().hex[:_DEVICE_ID_LEN]


@dataclass
class Profile:
    """单账号在本机的配置。"""

    account: str
    device_id: str
    vault_url: str = ""
    local_root: str = ""
    created_at: str = ""
    updated_at: str = ""
    extras: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """序列化为可写 YAML 的字典（extras 平铺在顶层，便于用户手改）。"""
        data: dict[str, Any] = {
            "account": self.account,
            "device_id": self.device_id,
            "vault_url": self.vault_url,
            "local_root": self.local_root,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if self.extras:
            data.update(self.extras)
        return data


def profile_path(account: str) -> Path:
    """账号 profile.yaml 的绝对路径。"""
    return profile_dir(account) / PROFILE_FILENAME


def load_profile(account: str) -> Profile | None:
    """读取账号 profile；不存在或损坏时返回 None（不抛异常，调用方决定新建）。"""
    path = profile_path(account)
    if not path.is_file():
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return None
    if not isinstance(data, dict):
        return None
    if not data.get("account") or not data.get("device_id"):
        # 缺关键字段的 profile 视同损坏，交给 ensure_profile 重建
        return None
    known = {"account", "device_id", "vault_url", "local_root", "created_at", "updated_at"}
    extras = {k: v for k, v in data.items() if k not in known}
    return Profile(
        account=str(data["account"]),
        device_id=str(data["device_id"]),
        vault_url=str(data.get("vault_url") or ""),
        local_root=str(data.get("local_root") or ""),
        created_at=str(data.get("created_at") or ""),
        updated_at=str(data.get("updated_at") or ""),
        extras=extras,
    )


def save_profile(profile: Profile) -> Path:
    """写回 profile.yaml（原子写：先写临时文件再替换，防止中途断电留半个文件）。"""
    path = profile_path(profile.account)
    path.parent.mkdir(parents=True, exist_ok=True)
    profile.updated_at = _utcnow_iso()
    text = yaml.safe_dump(profile.to_dict(), sort_keys=False, allow_unicode=True)
    tmp = path.with_suffix(".yaml.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return path


def ensure_profile(
    account: str,
    *,
    vault_url: str = "",
    local_root: str = "",
    device_id: str = "",
) -> Profile:
    """取得（必要时创建）账号 profile。

    幂等要点：
    - 已有 profile 时**保留原 device_id**，否则每次 bootstrap 都会换身份，
      采集器分片会裂开，历史会话被当成「另一台机器」。
    - 只在显式传参时覆盖 vault_url / local_root，空字符串不覆盖已有值。
    """
    existing = load_profile(account)
    if existing is not None:
        if device_id:
            existing.device_id = device_id
        if vault_url:
            existing.vault_url = vault_url
        if local_root:
            existing.local_root = local_root
        save_profile(existing)
        return existing

    now = _utcnow_iso()
    profile = Profile(
        account=account.strip(),
        device_id=device_id or new_device_id(),
        vault_url=vault_url,
        local_root=local_root,
        created_at=now,
        updated_at=now,
    )
    save_profile(profile)
    return profile


def set_active_account(account: str) -> Path:
    """把账号设为当前激活（换账号的唯一入口）。"""
    # 先确认 profile 目录名可解析，避免把非法账号写进指针后到处报错
    account_slug(account)
    pointer = active_pointer()
    pointer.parent.mkdir(parents=True, exist_ok=True)
    pointer.write_text(account.strip(), encoding="utf-8")
    return pointer


def get_active_account() -> str | None:
    """读取当前激活账号；没有激活记录时返回 None（不抛异常）。"""
    pointer = active_pointer()
    if not pointer.is_file():
        return None
    try:
        value = pointer.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


def list_profiles() -> list[Profile]:
    """列出本机全部账号 profile（按账号名排序，便于稳定输出）。"""
    root = profiles_root()
    # 目录不存在时直接短路，避免 iterdir 抛 FileNotFoundError
    if not root.is_dir():
        return []
    results: list[Profile] = []
    for child in sorted(root.iterdir(), key=lambda p: p.name):
        if not child.is_dir():
            continue
        data_path = child / PROFILE_FILENAME
        if not data_path.is_file():
            continue
        try:
            data = yaml.safe_load(data_path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            continue
        if not isinstance(data, dict) or not data.get("account"):
            continue
        known = {"account", "device_id", "vault_url", "local_root", "created_at", "updated_at"}
        results.append(
            Profile(
                account=str(data.get("account")),
                device_id=str(data.get("device_id") or ""),
                vault_url=str(data.get("vault_url") or ""),
                local_root=str(data.get("local_root") or ""),
                created_at=str(data.get("created_at") or ""),
                updated_at=str(data.get("updated_at") or ""),
                extras={k: v for k, v in data.items() if k not in known},
            )
        )
    return results


def update_profile_extras(account: str, **extras: Any) -> Profile | None:
    """合并更新 profile.extras；profile 不存在返回 None。值为 None 的键会被移除。"""
    profile = load_profile(account)
    if profile is None:
        return None
    for key, value in extras.items():
        if value is None:
            profile.extras.pop(key, None)
        else:
            profile.extras[key] = value
    save_profile(profile)
    return profile


__all__ = [
    "PROFILE_FILENAME",
    "Profile",
    "update_profile_extras",
    "ensure_profile",
    "get_active_account",
    "list_profiles",
    "load_profile",
    "new_device_id",
    "profile_path",
    "save_profile",
    "set_active_account",
]
