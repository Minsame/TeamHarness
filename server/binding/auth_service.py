"""AgentApiKeyService — API Key 颁发 / 轮换 / 反查。

对应 SubTask 5.10：
- 颁发：生成随机 key，存储 sha256(key)（不存原始 key），返回给调用方一次
- 轮换：旧 key 标记 status=rotated + rotated_at，颁发新 key，新 key.rotated_from=旧 id
- 反查：通过原始 key 计算 sha256 → 查 key_hash → 返回 agent_id
- 注销：status=revoked + revoked_at，反查时拒绝

设计要点：
- key 格式：th_<32位 hex>（前缀便于识别）
- key_hash 存储 sha256(key)，数据库泄露不暴露原始 key
- key_prefix 存储 key 前 8 字符明文（人类识别用，如 "th_a1b2c3"）
- 反查时 status != active → 拒绝
- 可选绑定 device_id、scope、expires_at；旧 key 这些字段为空，按放行兜底
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update

from server.infra_db.db import Database
from server.binding.models import AgentApiKey

logger = logging.getLogger(__name__)

# key 随机部分长度（hex 字符数），32 字节 = 64 hex；为可读性取 32 hex（16 字节熵）
KEY_RANDOM_HEX_LEN = 32
KEY_PREFIX_LEN = 8  # key_prefix 字段保留前 8 字符

# 最小 scope 集合：admin 管理钥匙；member 成员读写；read 只读
SCOPE_ADMIN = "admin"
SCOPE_MEMBER = "member"
SCOPE_READ = "read"
VALID_SCOPES = (SCOPE_ADMIN, SCOPE_MEMBER, SCOPE_READ)

# 默认有效期：90 天；为空则不过期（仅兼容旧 key / 显式签发长期钥匙）
DEFAULT_TTL_DAYS = 90

# scope 层级：数值越大权限越宽，宽 scope 满足窄 scope 的要求
_SCOPE_RANK = {SCOPE_READ: 1, SCOPE_MEMBER: 2, SCOPE_ADMIN: 3}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime) -> datetime:
    """SQLite 读出的 DateTime 是 naive，统一补 UTC 再比较。"""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


@dataclass
class KeyPrincipal:
    """鉴权通过后的钥匙主体（注入到业务依赖里）。"""

    agent_id: str
    member_id: str
    scope: str
    device_id: str = ""


@dataclass
class IssuedKey:
    """颁发的 API Key（含原始 key，仅返回一次）。"""

    api_key: str  # 原始 key，客户端持有
    agent_id: str
    key_id: str
    key_prefix: str
    scope: str = SCOPE_MEMBER
    device_id: str = ""


class AgentApiKeyService:
    """API Key 颁发/轮换/反查服务。

    用法：
        svc = AgentApiKeyService(database)
        issued = svc.issue(member_id="alice", agent_id="agent-1")
        # 颁发后客户端持有 issued.api_key
        agent_id = svc.lookup_agent_id(issued.api_key)  # 反查
        rotated = svc.rotate(issued.key_id)  # 轮换
    """

    def __init__(self, database: Database) -> None:
        self._db = database

    # ------------------------------------------------------------------
    # 颁发
    # ------------------------------------------------------------------

    def issue(
        self,
        *,
        member_id: str,
        agent_id: str,
        scope: str = SCOPE_MEMBER,
        device_id: str = "",
        ttl_days: int | None = DEFAULT_TTL_DAYS,
    ) -> IssuedKey:
        """颁发新 API Key。

        - 同一 (member_id, agent_id) 已有 active key → 仍颁发新 key（允许多 key 并存）
          （调用方需先用 revoke 显式注销旧 key，或用 rotate 轮换）
        - scope 非法时按 member 兜底；device_id 为空表示不绑定设备
        - ttl_days 为 None 时不过期（仅管理机签发长期钥匙用）
        - 返回 IssuedKey（含原始 key，仅本次返回）
        """
        if scope not in VALID_SCOPES:
            scope = SCOPE_MEMBER
        api_key = self._generate_key()
        key_hash = self._hash_key(api_key)
        key_id = f"key-{uuid.uuid4().hex[:12]}"
        now = _now()
        expires_at = now + timedelta(days=ttl_days) if ttl_days else None
        with self._db.session() as sess:
            sess.add(
                AgentApiKey(
                    id=key_id,
                    agent_id=agent_id,
                    member_id=member_id,
                    key_hash=key_hash,
                    key_prefix=api_key[:KEY_PREFIX_LEN],
                    status="active",
                    scope=scope,
                    device_id=device_id or None,
                    expires_at=expires_at,
                    rotated_from=None,
                    issued_at=now,
                )
            )
        return IssuedKey(
            api_key=api_key,
            agent_id=agent_id,
            key_id=key_id,
            key_prefix=api_key[:KEY_PREFIX_LEN],
            scope=scope,
            device_id=device_id,
        )

    # ------------------------------------------------------------------
    # 轮换
    # ------------------------------------------------------------------

    def rotate(
        self,
        old_key_id: str,
        *,
        ttl_days: int | None = DEFAULT_TTL_DAYS,
    ) -> IssuedKey:
        """轮换：旧 key 标记 rotated，颁发新 key（rotated_from 指向旧 id）。

        旧 key 立即失效（status=rotated），不能再用于反查。
        新 key 继承旧 key 的 scope 与 device_id，有效期重新计算。
        """
        now = _now()
        with self._db.session() as sess:
            old = sess.get(AgentApiKey, old_key_id)
            if old is None:
                raise ValueError(f"key_id 不存在：{old_key_id}")
            if old.status != "active":
                raise ValueError(f"key_id 状态非 active：{old.status}")
            # 标记旧 key
            old.status = "rotated"
            old.rotated_at = now
            # 颁发新 key
            new_key = self._generate_key()
            new_key_id = f"key-{uuid.uuid4().hex[:12]}"
            expires_at = now + timedelta(days=ttl_days) if ttl_days else None
            sess.add(
                AgentApiKey(
                    id=new_key_id,
                    agent_id=old.agent_id,
                    member_id=old.member_id,
                    key_hash=self._hash_key(new_key),
                    key_prefix=new_key[:KEY_PREFIX_LEN],
                    status="active",
                    scope=old.scope or SCOPE_MEMBER,
                    device_id=old.device_id,
                    expires_at=expires_at,
                    rotated_from=old_key_id,
                    issued_at=now,
                )
            )
        return IssuedKey(
            api_key=new_key,
            agent_id=old.agent_id,
            key_id=new_key_id,
            key_prefix=new_key[:KEY_PREFIX_LEN],
            scope=old.scope or SCOPE_MEMBER,
            device_id=old.device_id or "",
        )

    # ------------------------------------------------------------------
    # 注销
    # ------------------------------------------------------------------

    def revoke(self, key_id: str) -> bool:
        """注销 API Key（不可逆）。"""
        now = datetime.now(timezone.utc)
        with self._db.session() as sess:
            result = sess.execute(
                update(AgentApiKey)
                .where(
                    AgentApiKey.id == key_id,
                    AgentApiKey.status == "active",
                )
                .values(status="revoked", revoked_at=now)
            )
            return result.rowcount > 0

    # ------------------------------------------------------------------
    # 反查（鉴权用）
    # ------------------------------------------------------------------

    @staticmethod
    def _scope_satisfies(scope: str, required: str) -> bool:
        """宽 scope 满足窄 scope 的要求；admin 满足任意要求。"""
        if not required:
            return True
        if scope == SCOPE_ADMIN:
            return True
        return _SCOPE_RANK.get(scope, 0) >= _SCOPE_RANK.get(required, 99)

    def _active_row(self, api_key: str, *, device_id: str = "") -> AgentApiKey | None:
        """按原始 key 找有效行；状态 / 过期 / 设备不符任一不满足返回 None。"""
        if not api_key:
            return None
        key_hash = self._hash_key(api_key)
        with self._db.session() as sess:
            row = sess.scalars(
                select(AgentApiKey).where(AgentApiKey.key_hash == key_hash)
            ).first()
            if row is None or row.status != "active":
                return None
            if row.expires_at is not None and _aware(row.expires_at) <= _now():
                return None
            if row.device_id and device_id and row.device_id != device_id:
                return None
            row.last_used_at = _now()
            return row

    def lookup_principal(
        self,
        api_key: str,
        *,
        device_id: str = "",
        required_scope: str = "",
    ) -> KeyPrincipal | None:
        """鉴权主入口：返回主体；过期 / 失效 / 设备不符 / scope 不足返回 None。"""
        row = self._active_row(api_key, device_id=device_id)
        if row is None:
            return None
        if not self._scope_satisfies(row.scope or SCOPE_MEMBER, required_scope):
            return None
        return KeyPrincipal(
            agent_id=row.agent_id,
            member_id=row.member_id,
            scope=row.scope or SCOPE_MEMBER,
            device_id=row.device_id or "",
        )

    def lookup_agent_id(self, api_key: str) -> str | None:
        """通过 API Key 反查 agent_id（鉴权入口，兼容旧调用）。"""
        principal = self.lookup_principal(api_key)
        return principal.agent_id if principal else None

    def lookup_member_id(self, api_key: str) -> str | None:
        """通过 API Key 反查 member_id（资产鉴权用，兼容旧调用）。"""
        principal = self.lookup_principal(api_key)
        return principal.member_id if principal else None

    def lookup_by_id(self, key_id: str) -> AgentApiKey | None:
        """按 key_id 查询（管理用）。"""
        with self._db.session() as sess:
            return sess.get(AgentApiKey, key_id)

    def list_keys(
        self, *, member_id: str | None = None, agent_id: str | None = None, status: str | None = None
    ) -> list[AgentApiKey]:
        """查询 API Key 列表（不返回原始 key，仅元数据）。"""
        with self._db.session() as sess:
            stmt = select(AgentApiKey)
            if member_id:
                stmt = stmt.where(AgentApiKey.member_id == member_id)
            if agent_id:
                stmt = stmt.where(AgentApiKey.agent_id == agent_id)
            if status:
                stmt = stmt.where(AgentApiKey.status == status)
            stmt = stmt.order_by(AgentApiKey.issued_at.desc())
            return list(sess.scalars(stmt))

    # ------------------------------------------------------------------
    # 工具方法
    # ------------------------------------------------------------------

    @staticmethod
    def _generate_key() -> str:
        """生成 API Key：th_ + 32 hex 随机字符。"""
        return f"th_{secrets.token_hex(KEY_RANDOM_HEX_LEN // 2)}"

    @staticmethod
    def _hash_key(api_key: str) -> str:
        """sha256(key) 存储（不存原始 key）。"""
        return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


__all__ = [
    "AgentApiKeyService",
    "IssuedKey",
]
