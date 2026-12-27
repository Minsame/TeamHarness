"""迁移链静态校验：revision 图线性连通，ORM 与 0003 新列一致。

说明：0001/0002 含 PG 专属 DDL（drop_constraint 等），SQLite 无法直接执行，
本仓库既有测试也未在 SQLite 上跑完整 alembic 链；实际 DDL 在部署的 PG 上生效。
这里只做可在本机构成的校验：修订版本号串联、新列与 ORM 定义对齐。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

VERSIONS_DIR = Path(__file__).resolve().parents[2] / "migrations" / "versions"


def _load_revisions() -> dict[str, str | None]:
    """返回 {revision: down_revision}，按文件加载。"""
    chain: dict[str, str | None] = {}
    for path in sorted(VERSIONS_DIR.glob("*.py")):
        spec = importlib.util.spec_from_file_location(path.stem, path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        chain[mod.revision] = mod.down_revision
    return chain


def test_revision_chain_is_linear() -> None:
    chain = _load_revisions()

    assert set(chain) == {"0001_initial", "0002_binding", "0003_key_hardening"}
    assert chain["0001_initial"] is None
    assert chain["0002_binding"] == "0001_initial"
    assert chain["0003_key_hardening"] == "0002_binding"

    # 每个 down_revision 都能指回已有修订，无悬挂、无分叉
    for rev, down in chain.items():
        if down is not None:
            assert down in chain, f"{rev} 的上游 {down} 缺失"


def test_key_hardening_columns_match_orm() -> None:
    from server.binding.models import AgentApiKey

    table = AgentApiKey.__table__
    columns = set(table.columns.keys())
    assert {"scope", "device_id", "expires_at"} <= columns

    scope_col = table.columns["scope"]
    assert not scope_col.nullable
    assert scope_col.default.arg == "member"
    assert table.columns["device_id"].nullable
    assert table.columns["expires_at"].nullable
