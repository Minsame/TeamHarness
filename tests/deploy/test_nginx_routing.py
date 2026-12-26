"""nginx ↔ FastAPI 路由一致性测试。

背景：nginx.conf 曾将 location = /v1/metrics 精确匹配转发到 distill-service，
而 POST /v1/metrics 实际由 asset 角色的 governance_router 提供 → 客户端上报 404。
本测试静态解析 deploy/nginx.conf 的 location 规则，对照 server.app.create_app
各角色实际注册的路由表，双向验证一致性，防止此类路由断层回归。

覆盖：
- nginx.conf 可解析出 upstream 与 /v1/* location（sanity）
- 每条 /v1/* location 的 upstream 角色拥有匹配该规则的 API 路由
- 关键端点（/v1/metrics、/v1/llm/*、/v1/recall/*、/v1/governance/* 等）
  经 nginx location 解析后，目标角色可处理
- 全量反向检查：三个角色注册的所有 /v1/* 路由，经 nginx 转发后
  目标角色均拥有对应路由（无路由黑洞）
- 边界：未注册路径走 /v1/ 兜底（asset-service，返回 404 属正常行为）

不依赖 docker / DB / 网络：create_app 仅注册路由（服务未注入时端点 503，
但路由表完整），nginx.conf 为纯文本解析。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.routing import APIRoute

from server.app import create_app

PROJECT_ROOT = Path(__file__).resolve().parents[2]
NGINX_CONF = PROJECT_ROOT / "deploy" / "nginx.conf"

# upstream 名称 → 服务角色（与 docker-compose 三服务对应）
UPSTREAM_ROLE = {
    "asset-service": "asset",
    "recall-service": "recall",
    "distill-service": "distill",
}

ROLES = ("asset", "recall", "distill")


# ---------------------------------------------------------------------------
# nginx.conf 解析
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NginxLocation:
    """一条 location 规则。

    modifier: ""（前缀）/ "="（精确）/ "^~"（前缀优先，不再匹配正则）/ "~"|"~*"（正则）。
    upstream: proxy_pass 目标 upstream 名；None 表示非代理（静态 / return）。
    returns:  body 里 return 的状态码（如 "404"）；无 return 为空字符串。
    """

    modifier: str
    path: str
    upstream: str | None  # proxy_pass 目标 upstream 名；None = 非代理（静态/return）
    returns: str = ""  # return 的状态码；非 return location 为空


@dataclass(frozen=True)
class NginxConf:
    upstreams: dict[str, str]  # upstream 名 → server 地址
    locations: list[NginxLocation]


def parse_nginx_conf(text: str) -> NginxConf:
    upstreams: dict[str, str] = {}
    for m in re.finditer(r"upstream\s+([\w-]+)\s*\{([^}]*)\}", text):
        server = re.search(r"server\s+([\w.:-]+)\s*;", m.group(2))
        upstreams[m.group(1)] = server.group(1) if server else ""

    locations: list[NginxLocation] = []
    # location [modifier] path { body }（location 块内无嵌套大括号）
    for m in re.finditer(r"location\s+([=~^]\S*)?\s*(\S+)\s*\{([^}]*)\}", text):
        modifier = (m.group(1) or "").strip()
        path = m.group(2)
        body = m.group(3)
        pm = re.search(r"proxy_pass\s+http://([\w-]+)\s*;", body)
        rm = re.search(r"return\s+(\d{3})\b", body)
        locations.append(
            NginxLocation(modifier, path, pm.group(1) if pm else None, rm.group(1) if rm else "")
        )
    return NginxConf(upstreams, locations)


def resolve_location(path: str, locations: list[NginxLocation]) -> NginxLocation | None:
    """模拟 nginx location 匹配（仅 API 路径场景），返回命中的 location。

    规则：精确（=）优先 → 最长前缀匹配（含 ^~）；正则 location（~ / ~*，
    当前配置仅 \\.js$ 静态资源）不参与 API 路径模拟。
    """
    for loc in locations:
        if loc.modifier == "=" and loc.path == path:
            return loc
    best: NginxLocation | None = None
    for loc in locations:
        if loc.modifier in ("", "^~") and path.startswith(loc.path):
            if best is None or len(loc.path) > len(best.path):
                best = loc
    return best


def resolve_upstream(path: str, locations: list[NginxLocation]) -> str | None:
    """命中 location 的 proxy_pass 目标 upstream；命中 404 阻断或未命中返回 None。"""
    loc = resolve_location(path, locations)
    return loc.upstream if loc else None


# ---------------------------------------------------------------------------
# FastAPI 角色路由表
# ---------------------------------------------------------------------------


def _iter_api_routes(app):
    """遍历 app 的 API 路由，兼容新旧 FastAPI。

    新版 include_router 产生 _IncludedRouter 包装（路径在
    effective_candidates() 中，已含 router prefix）；旧版直接在
    app.routes 展开 APIRoute。按类型名探测包装，避免硬 import 私有类。
    """
    for r in app.routes:
        if isinstance(r, APIRoute):
            yield r
        elif type(r).__name__ == "_IncludedRouter":
            yield from r.effective_candidates()


def build_role_routes() -> dict[str, list[tuple[str, frozenset[str]]]]:
    """构建各角色的 /v1/* 路由表：{role: [(路径模板, HTTP 方法集合)]}。

    create_app 不依赖 DB / 服务注入（未注入时端点 503，路由仍注册）；
    前端 catch-all（/{full_path:path}）不以 /v1/ 开头，自然被过滤。
    """
    result: dict[str, list[tuple[str, frozenset[str]]]] = {}
    for role in ROLES:
        app = create_app(role)
        routes = []
        for r in _iter_api_routes(app):
            path = r.path
            if path.startswith("/v1/"):
                methods = frozenset(r.methods) - {"HEAD", "OPTIONS"}
                routes.append((path, methods))
        result[role] = routes
    return result


def template_regex(template: str) -> re.Pattern[str]:
    """FastAPI 路径模板 → 匹配正则。{p} → [^/]+，{p:path} → .+"""
    pattern = re.sub(r"\{[^/}]+:path\}", ".+", template)
    pattern = re.sub(r"\{[^/}]+\}", "[^/]+", pattern)
    return re.compile("^" + pattern + "$")


def template_to_concrete(template: str) -> str:
    """路径模板 → 具体路径（{p} / {p:path} → placeholder）。"""
    return re.sub(r"\{[^/}]+\}", "placeholder", template)


def role_has_route(
    routes: list[tuple[str, frozenset[str]]], method: str, concrete_path: str
) -> bool:
    """判断路由表中是否存在能匹配 concrete_path 且支持 method 的模板。"""
    return any(
        method in methods and template_regex(tpl).match(concrete_path)
        for tpl, methods in routes
    )


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def conf() -> NginxConf:
    return parse_nginx_conf(NGINX_CONF.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def role_routes() -> dict[str, list[tuple[str, frozenset[str]]]]:
    return build_role_routes()


# ---------------------------------------------------------------------------
# Section 1: 配置可解析（sanity）
# ---------------------------------------------------------------------------


class TestConfParsing:
    def test_配置文件存在(self) -> None:
        assert NGINX_CONF.is_file(), f"nginx.conf 不存在: {NGINX_CONF}"

    def test_解析出三个upstream(self, conf: NginxConf) -> None:
        assert set(conf.upstreams) == set(UPSTREAM_ROLE), (
            f"upstream 集合应为 {set(UPSTREAM_ROLE)}，实际 {set(conf.upstreams)}"
        )

    def test_v1_location要么代理到合法upstream要么显式404(
        self, conf: NginxConf
    ) -> None:
        """每条 /v1 location 要么有合法 upstream，要么是显式 404 阻断（旧团队链路）。"""
        v1_locs = [loc for loc in conf.locations if loc.path.startswith("/v1")]
        assert v1_locs, "未解析到任何 /v1 location"
        proxied = 0
        for loc in v1_locs:
            if loc.returns:
                assert loc.returns == "404", (
                    f"location {loc.modifier} {loc.path} 只允许显式 404 阻断，实际 return {loc.returns}"
                )
                assert loc.upstream is None, (
                    f"location {loc.modifier} {loc.path} 同时配置了 return 与 proxy_pass"
                )
                continue
            proxied += 1
            assert loc.upstream in UPSTREAM_ROLE, (
                f"location {loc.modifier} {loc.path} 的 proxy_pass 目标非法: {loc.upstream}"
            )
        assert proxied >= 4, f"代理到上游的 /v1 location 数量异常: {proxied}"

    def test_存在v1兜底location(self, conf: NginxConf) -> None:
        fallbacks = [
            loc for loc in conf.locations if loc.modifier == "" and loc.path == "/v1/"
        ]
        assert len(fallbacks) == 1, "应存在且仅存在一条 location /v1/ 兜底规则"


# ---------------------------------------------------------------------------
# Section 2: 每条 /v1/* location 的目标角色拥有匹配路由
# ---------------------------------------------------------------------------


class TestLocationHasRoutes:
    def test_每条v1_location目标角色拥有匹配路由(
        self, conf: NginxConf, role_routes: dict
    ) -> None:
        v1_locs = [
            loc for loc in conf.locations if loc.path.startswith("/v1") and loc.upstream
        ]
        for loc in v1_locs:
            role = UPSTREAM_ROLE[loc.upstream]
            routes = role_routes[role]
            if loc.modifier == "=":
                # 精确匹配：目标角色必须存在完全相同的路径
                hit = any(tpl == loc.path for tpl, _ in routes)
            else:
                # 前缀匹配：目标角色必须存在以该前缀开头的路由模板
                # （模板含路径参数时，前缀需是模板的字面前缀）
                hit = any(
                    tpl.startswith(loc.path)
                    or loc.path.startswith(
                        tpl[: tpl.index("{")] if "{" in tpl else tpl
                    )
                    for tpl, _ in routes
                )
            assert hit, (
                f"nginx location {loc.modifier} {loc.path} 转发到 {loc.upstream}，"
                f"但 {role} 角色没有任何路由匹配该前缀"
            )


# ---------------------------------------------------------------------------
# Section 3: 关键端点显式回归（含本次 bug 的 /v1/metrics）
# ---------------------------------------------------------------------------

KEY_ENDPOINTS = [
    # (method, path, 提供方角色)
    ("POST", "/v1/metrics", "asset"),  # governance_router（asset 角色）
    ("GET", "/v1/metrics/definitions", "asset"),
    ("GET", "/v1/metrics/prometheus", "asset"),
    ("GET", "/v1/metrics/dashboard", "asset"),
    ("GET", "/v1/governance/dashboard", "asset"),
    ("GET", "/v1/governance/convergence", "asset"),
    ("POST", "/v1/llm/chat", "distill"),
    ("GET", "/v1/llm/budget", "distill"),
    ("POST", "/v1/webhook/git", "asset"),
    ("GET", "/v1/system/info", "asset"),
]


class TestKeyEndpoints:
    @pytest.mark.parametrize(
        ("method", "path", "provider"),
        KEY_ENDPOINTS,
        ids=[f"{m}-{p}" for m, p, _ in KEY_ENDPOINTS],
    )
    def test_关键端点经nginx转发到正确服务(
        self,
        conf: NginxConf,
        role_routes: dict,
        method: str,
        path: str,
        provider: str,
    ) -> None:
        upstream = resolve_upstream(path, conf.locations)
        assert upstream is not None, f"{path} 未命中任何 nginx location"
        resolved_role = UPSTREAM_ROLE[upstream]
        assert resolved_role == provider, (
            f"{method} {path} 经 nginx 转发到 {upstream}（{resolved_role}），"
            f"但该端点由 {provider} 角色提供"
        )
        # 目标角色确实注册了该路由
        assert role_has_route(role_routes[resolved_role], method, path), (
            f"{method} {path} 转发到 {upstream}，但 {resolved_role} 角色未注册该路由"
        )


# ---------------------------------------------------------------------------
# Section 4: 全量反向一致性（无路由黑洞）
# ---------------------------------------------------------------------------


class TestFullCoverage:
    def test_全部v1路由经nginx转发后目标服务可处理(
        self, conf: NginxConf, role_routes: dict
    ) -> None:
        """三角色所有 /v1/* 路由，按 nginx location 解析后，
        转发目标角色必须拥有能处理该请求的路由。"""
        failures: list[str] = []
        checked = 0
        for role in ROLES:
            for tpl, methods in role_routes[role]:
                concrete = template_to_concrete(tpl)
                upstream = resolve_upstream(concrete, conf.locations)
                if upstream is None:
                    failures.append(f"{role} 路由 {tpl} 未被任何 nginx location 覆盖")
                    continue
                target = UPSTREAM_ROLE[upstream]
                for method in sorted(methods):
                    checked += 1
                    if not role_has_route(role_routes[target], method, concrete):
                        failures.append(
                            f"{method} {concrete}（{role} 注册，模板 {tpl}）"
                            f"经 nginx 转发到 {upstream}，但 {target} 角色无此路由"
                        )
        # 默认配置下旧团队链路（team/comm/well-known）不注册，路由数约 40 条
        assert checked > 30, f"反向检查覆盖路由数异常偏少: {checked}"
        assert not failures, (
            f"{len(failures)} 条路由存在 nginx 转发黑洞:\n" + "\n".join(failures[:20])
        )


# ---------------------------------------------------------------------------
# Section 5: 边界行为
# ---------------------------------------------------------------------------


class TestBoundary:
    def test_未注册路径走兜底asset(
        self, conf: NginxConf, role_routes: dict
    ) -> None:
        """未注册的 /v1/* 路径应命中 /v1/ 兜底 → asset-service（返回 404 属正常）。"""
        upstream = resolve_upstream("/v1/nonexistent-endpoint", conf.locations)
        assert upstream == "asset-service", (
            f"未注册路径应走兜底 asset-service，实际解析到 {upstream}"
        )

    def test_metrics子路径与主路径解析一致(
        self, conf: NginxConf
    ) -> None:
        """/v1/metrics 与 /v1/metrics/dashboard 必须解析到同一服务。

        修复前 /v1/metrics 精确 location 指向 distill，而子路径走兜底 asset，
        同族端点被拆到两个服务——本用例锁定该一致性。
        """
        main_upstream = resolve_upstream("/v1/metrics", conf.locations)
        sub_upstream = resolve_upstream("/v1/metrics/dashboard", conf.locations)
        assert main_upstream == sub_upstream == "asset-service", (
            f"/v1/metrics 解析到 {main_upstream}，/v1/metrics/dashboard "
            f"解析到 {sub_upstream}，同族端点被拆分到不同服务"
        )

    def test_精确location优先级高于前缀(
        self, conf: NginxConf
    ) -> None:
        """存在精确 location 时，模拟解析应优先命中（与 nginx 行为一致）。"""
        locs = [
            NginxLocation("", "/v1/", "asset-service"),
            NginxLocation("=", "/v1/exact", "distill-service"),
        ]
        assert resolve_upstream("/v1/exact", locs) == "distill-service"
        assert resolve_upstream("/v1/other", locs) == "asset-service"


# ---------------------------------------------------------------------------
# Section 6: 旧团队链路入口层阻断 + webhook / 上传体积收口
# ---------------------------------------------------------------------------


class TestLegacyRoutesBlocked:
    @pytest.mark.parametrize(
        "path",
        [
            "/v1/comm/peers",
            "/v1/comm/ask",
            "/v1/team/members",
            "/v1/team/teams/tree",
            "/.well-known/agent-card.json",
        ],
    )
    def test_旧团队链路在nginx层直接404(
        self, conf: NginxConf, path: str
    ) -> None:
        loc = resolve_location(path, conf.locations)
        assert loc is not None, f"{path} 未命中任何 location"
        assert loc.returns == "404", (
            f"{path} 应被 nginx 显式 404 阻断，实际命中 {loc.modifier} {loc.path}"
        )
        assert loc.upstream is None, f"{path} 不应再转发到上游"

    def test_webhook仅允许容器与内网网段(self) -> None:
        text = NGINX_CONF.read_text(encoding="utf-8")
        match = re.search(r"location\s*=\s*/v1/webhook/git\s*\{([^}]*)\}", text)
        assert match, "缺少 /v1/webhook/git location"
        body = match.group(1)
        assert "allow 172.16.0.0/12;" in body
        assert "allow 10.0.0.0/8;" in body
        assert "deny all;" in body
        assert body.index("deny all;") < body.index("proxy_pass")

    def test_上传体积上限放宽到200m(self) -> None:
        text = NGINX_CONF.read_text(encoding="utf-8")
        assert "client_max_body_size 200m;" in text
