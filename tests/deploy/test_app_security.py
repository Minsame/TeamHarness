"""服务端默认安全姿态回归：旧团队链路默认关闭 + CORS 白名单。

对应 REDESIGN_PERSONAL_VAULT.md §5.3 / §12.6：
- asset 角色默认不注册 team / comm / well-known（A2A 发现）路由
- 需要回退时用 TEAMHARNESS_ENABLE_LEGACY_ROUTES=1 开回，代码保留
- CORS 只放行白名单来源，禁止 "*" 与 credentials 并存
"""

from __future__ import annotations

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from server.app import (
    CORS_ORIGINS_ENV,
    DEFAULT_CORS_ORIGINS,
    LEGACY_TEAM_ROUTES_ENV,
    cors_origins,
    create_app,
    legacy_team_routes_enabled,
)


def _route_paths(app) -> set[str]:
    """提取 app 上注册的全部路径模板（兼容 include_router 包装）。"""
    paths: set[str] = set()
    for route in app.routes:
        if isinstance(route, APIRoute):
            paths.add(route.path)
        elif type(route).__name__ == "_IncludedRouter":
            for cand in route.effective_candidates():
                paths.add(cand.path)
    return paths


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """每个用例都从「未设环境变量」的干净状态出发。"""
    monkeypatch.delenv(LEGACY_TEAM_ROUTES_ENV, raising=False)
    monkeypatch.delenv(CORS_ORIGINS_ENV, raising=False)


class TestLegacyRoutesDisabledByDefault:
    def test_默认不注册team路由(self) -> None:
        paths = _route_paths(create_app("asset"))
        assert not [p for p in paths if p.startswith("/v1/team")]

    def test_默认不注册comm路由(self) -> None:
        paths = _route_paths(create_app("asset"))
        assert not [p for p in paths if p.startswith("/v1/comm")]

    def test_默认不注册A2A发现端点(self) -> None:
        paths = _route_paths(create_app("asset"))
        assert "/.well-known/agent-card.json" not in paths

    def test_默认仍注册资产与绑定路由(self) -> None:
        paths = _route_paths(create_app("asset"))
        assert "/v1/webhook/git" in paths
        assert "/v1/auth/apikey" in paths

    def test_环境变量可开回旧团队路由(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(LEGACY_TEAM_ROUTES_ENV, "1")
        paths = _route_paths(create_app("asset"))
        assert any(p.startswith("/v1/team") for p in paths)
        assert any(p.startswith("/v1/comm") for p in paths)
        assert "/.well-known/agent-card.json" in paths

    @pytest.mark.parametrize("raw", ["1", "true", "TRUE", "yes", "on", " on "])
    def test_开关解析为真(self, monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
        monkeypatch.setenv(LEGACY_TEAM_ROUTES_ENV, raw)
        assert legacy_team_routes_enabled() is True

    @pytest.mark.parametrize("raw", ["", "0", "false", "no", "off"])
    def test_开关解析为假(self, monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
        monkeypatch.setenv(LEGACY_TEAM_ROUTES_ENV, raw)
        assert legacy_team_routes_enabled() is False


class TestCorsWhitelist:
    def test_默认白名单为本机同源端口(self) -> None:
        assert cors_origins() == list(DEFAULT_CORS_ORIGINS)
        assert "*" not in cors_origins()

    def test_环境变量配置去重且忽略通配符(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(
            CORS_ORIGINS_ENV,
            " https://a.example , *, https://b.example,https://a.example ",
        )
        assert cors_origins() == ["https://a.example", "https://b.example"]

    def test_只写通配符时白名单为空(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(CORS_ORIGINS_ENV, "*")
        assert cors_origins() == []

    def test_未授权来源不返回cors头(self) -> None:
        client = TestClient(create_app("asset"))
        resp = client.get("/healthz", headers={"Origin": "https://evil.example"})
        assert resp.status_code == 200
        assert "access-control-allow-origin" not in resp.headers

    def test_白名单来源返回对应origin(self) -> None:
        client = TestClient(create_app("asset"))
        origin = DEFAULT_CORS_ORIGINS[0]
        resp = client.get("/healthz", headers={"Origin": origin})
        assert resp.status_code == 200
        assert resp.headers.get("access-control-allow-origin") == origin

    def test_预检请求按白名单放行(self) -> None:
        client = TestClient(create_app("asset"))
        preflight = {
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        }
        denied = client.options(
            "/healthz", headers={"Origin": "https://evil.example", **preflight}
        )
        assert "access-control-allow-origin" not in denied.headers

        origin = DEFAULT_CORS_ORIGINS[0]
        allowed = client.options("/healthz", headers={"Origin": origin, **preflight})
        assert allowed.headers.get("access-control-allow-origin") == origin