"""agent_api_key: 设备绑定 / scope / 有效期

Revision ID: 0003_key_hardening
Revises: 0002_binding
Create Date: 2026-12-27 00:00:00

个人金库安全收口（REDESIGN §12.4）：
- scope：admin / member / read，旧行按 member 兜底
- device_id：绑定设备；为空表示未绑定（兼容旧 key）
- expires_at：有效期；为空表示不过期（兼容旧 key）

新增列全部可空或带默认值，旧数据无需回填即可上线。
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003_key_hardening"
down_revision: Union[str, None] = "0002_binding"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "agent_api_key",
        sa.Column("scope", sa.String(16), nullable=False, server_default="member"),
    )
    op.add_column(
        "agent_api_key",
        sa.Column("device_id", sa.String(64), nullable=True),
    )
    op.add_column(
        "agent_api_key",
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("idx_api_key_device", "agent_api_key", ["device_id"])


def downgrade() -> None:
    op.drop_index("idx_api_key_device", table_name="agent_api_key")
    op.drop_column("agent_api_key", "expires_at")
    op.drop_column("agent_api_key", "device_id")
    op.drop_column("agent_api_key", "scope")
