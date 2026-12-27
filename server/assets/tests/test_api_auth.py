"""资产 API 鉴权依赖（require_member）链路测试。

覆盖：缺 key / 无效 key / 设备不符 / 有效 key 放行 / 失败计数锁定 / 成功清零。
鉴权服务层（过期、scope、轮换）在 server/binding/tests/test_auth_service.py 覆盖。
"""

from __future__ import annotations

import os
from typing import Iterator

import pytest

pytest.importorskip("fastapi")
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server.assets.api import assets_router, configure_assets_api
from server.binding.auth_service import AgentApiKeyService
from server.binding.limiter import global_limiter

INVALID_KEY = "th_" + "0" * 32


@pytest.fixture
def database() -> Iterator:
    """SQLite 内存库（与 binding 域同构）。"""
    for k in ("DATABASE_URL", "DATABASE_SYNC_URL", "DB_ECHO"):
        os.environ.pop(k, None)
    from server.infra_db.db import create_database
    from server.infra_db.schema_initializer import init_schema

    db = create_database(
        sync_url="sqlite:///:memory:",
        async_url="sqlite+aiosqlite:///:memory:",
    )
    init_schema(db.sync_engine, with_pg_ddl=False)
    yield db
    import asyncio

    try:
        loop = asyncio.new_event_loop()
        loop.run_until_complete(db.close())
        loop.close()
    except Exception:
        pass


@pytest.fixture
def client(database):
    global_limiter().reset()
    configure_assets_api(database)
    app = FastAPI()
    app.include_router(assets_router)
    yield TestClient(app)
    global_limiter().reset()


def _issue(database, *, member_id: str = "alice", device_id: str = "dev-1") -> str:
    svc = AgentApiKeyService(database)
    return svc.issue(
        member_id=member_id, agent_id="agent-1", device_id=device_id
    ).api_key


def test_missing_key_returns_401(client: TestClient) -> None:
    resp = client.get("/v1/assets")
    assert resp.status_code == 401


def test_invalid_key_returns_401(client: TestClient) -> None:
    resp = client.get("/v1/assets", headers={"X-API-Key": INVALID_KEY})
    assert resp.status_code == 401


def test_valid_key_matching_device_returns_200(client: TestClient, database) -> None:
    key = _issue(database)
    resp = client.get(
        "/v1/assets",
        headers={"X-API-Key": key, "X-Device-Id": "dev-1"},
    )
    assert resp.status_code == 200


def test_valid_key_wrong_device_returns_401(client: TestClient, database) -> None:
    key = _issue(database)
    resp = client.get(
        "/v1/assets",
        headers={"X-API-Key": key, "X-Device-Id": "other-device"},
    )
    assert resp.status_code == 401


def test_failure_threshold_locks_with_429(client: TestClient) -> None:
    for _ in range(5):
        resp = client.get("/v1/assets", headers={"X-API-Key": INVALID_KEY})
        assert resp.status_code == 401
    # 第 6 次被限流器拦下
    resp = client.get("/v1/assets", headers={"X-API-Key": INVALID_KEY})
    assert resp.status_code == 429


def test_success_clears_failure_counter(client: TestClient, database) -> None:
    key = _issue(database)
    # 先失败两次
    for _ in range(2):
        client.get("/v1/assets", headers={"X-API-Key": INVALID_KEY})
    # 成功一次清零
    ok = client.get(
        "/v1/assets",
        headers={"X-API-Key": key, "X-Device-Id": "dev-1"},
    )
    assert ok.status_code == 200
    # 之后再失败一次仍是 401，未被锁
    resp = client.get("/v1/assets", headers={"X-API-Key": INVALID_KEY})
    assert resp.status_code == 401
