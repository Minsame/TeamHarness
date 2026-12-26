"""TeamHarness 服务端统一入口。

按 --role 启动不同 FastAPI app，聚合对应模块的 router。

Usage:
    python -m server.app --role asset  --host 0.0.0.0 --port 8080
    python -m server.app --role recall --host 0.0.0.0 --port 8081
    python -m server.app --role distill --host 0.0.0.0 --port 8082
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

logger = logging.getLogger("server.app")

# 旧团队链路（team / comm / A2A 发现）默认关闭：个人金库部署不需要多成员路由，
# 留一个环境变量开回即可，回退成本为零。
LEGACY_TEAM_ROUTES_ENV = "TEAMHARNESS_ENABLE_LEGACY_ROUTES"

# 跨域白名单：前端与 API 同源（nginx / 桌面包内挂载），只放行本机调试来源；
# 需要额外来源时用 TEAMHARNESS_CORS_ORIGINS 逗号分隔配置，且不允许 "*"。
CORS_ORIGINS_ENV = "TEAMHARNESS_CORS_ORIGINS"
DEFAULT_CORS_ORIGINS: tuple[str, ...] = (
    "http://127.0.0.1:8080",
    "http://localhost:8080",
)


def legacy_team_routes_enabled() -> bool:
    """是否注册已停用的团队链路路由（team / comm / well-known）。"""
    raw = os.environ.get(LEGACY_TEAM_ROUTES_ENV, "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def cors_origins() -> list[str]:
    """跨域白名单（去重保序）；显式写 "*" 会被忽略，避免与 credentials 并存。"""
    raw = os.environ.get(CORS_ORIGINS_ENV, "").strip()
    candidates = (
        [item.strip() for item in raw.split(",")] if raw else list(DEFAULT_CORS_ORIGINS)
    )
    seen: list[str] = []
    for origin in candidates:
        if origin and origin != "*" and origin not in seen:
            seen.append(origin)
    return seen


# ---------------------------------------------------------------------------
# 各 role 的 router 注册表
# ---------------------------------------------------------------------------

def _register_asset_routers(app) -> None:
    """asset 角色路由：webhook / binding / governance / assets（+ 可选的 team / comm）。

    team / comm / well-known（A2A 发现）属于旧团队链路，个人金库默认不注册；
    需要时设 TEAMHARNESS_ENABLE_LEGACY_ROUTES=1 开回。
    """
    from server.infra_git.webhook import router as webhook_router
    from server.binding.api import (
        auth_router,
        binding_router,
        category_router,
        tool_router,
    )
    from server.governance.metrics import governance_router
    from server.assets.api import assets_router

    app.include_router(webhook_router)
    app.include_router(binding_router)
    app.include_router(category_router)
    app.include_router(auth_router)
    app.include_router(tool_router)
    app.include_router(governance_router)
    app.include_router(assets_router)

    if legacy_team_routes_enabled():
        from server.team.api import team_router
        from server.comm.api import comm_router, well_known_router

        app.include_router(team_router)
        app.include_router(comm_router)
        # A2A 公开发现端点（无鉴权）：GET /.well-known/agent-card.json
        app.include_router(well_known_router)
        logger.info(
            "asset role: webhook + binding + governance + assets + legacy team/comm/well-known routers registered"
        )
    else:
        logger.info(
            "asset role: webhook + binding + governance + assets routers registered"
            "（team/comm/well-known 默认停用，设 %s=1 可开回）",
            LEGACY_TEAM_ROUTES_ENV,
        )


def _register_recall_routers(app) -> None:
    """recall 角色路由：recall / system。"""
    from server.recall.api import recall_router

    app.include_router(recall_router)
    logger.info("recall role: recall router registered")


def _register_distill_routers(app) -> None:
    """distill 角色路由：llm / system。"""
    from server.distill_personal.api import llm_router

    app.include_router(llm_router)
    logger.info("distill role: llm router registered")


def _register_system_router(app) -> None:
    """所有角色共用的 system 路由（/v1/system/info, /v1/system/selfcheck）。"""
    from server.deploy.api_versioning import build_system_info_router

    app.include_router(build_system_info_router())


ROLE_ROUTERS = {
    "asset": _register_asset_routers,
    "recall": _register_recall_routers,
    "distill": _register_distill_routers,
}


# ---------------------------------------------------------------------------
# DB 初始化（Docker 环境下尝试连接 PostgreSQL）
# ---------------------------------------------------------------------------

def _init_db_if_configured():
    """如果 DATABASE_URL 存在，创建 Database 实例并初始化 schema。

    返回 Database 实例（失败返回 None，服务仍可启动但 API 返回 503）。
    """
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        logger.info("DATABASE_URL 未设置，跳过 DB 初始化")
        return None

    try:
        from server.infra_db.db import create_database
        from server.infra_db.schema_initializer import init_schema

        # 导入所有 model 模块，确保 Base.metadata 包含全部表定义
        import server.infra_db.models  # noqa: F401
        import server.binding.models  # noqa: F401
        import server.governance.models  # noqa: F401
        import server.distill_team.models  # noqa: F401
        import server.common.models  # noqa: F401
        import server.comm.models  # noqa: F401

        db = create_database()
        init_schema(db.sync_engine)
        logger.info("数据库 schema 初始化完成: %s", db_url.split("@")[-1])
        return db
    except Exception as exc:
        logger.warning("数据库初始化失败（服务仍可启动，API 将返回 503）: %s", exc)
        return None


# ---------------------------------------------------------------------------
# 服务注入（各 role 按需注入 Service 实例）
# ---------------------------------------------------------------------------

def _configure_services(role: str, db) -> None:
    """按 role 注入 Service 实例到各 API 模块的全局变量。"""
    if db is None:
        logger.warning("Database 未初始化，跳过服务注入（API 将返回 503）")
        return

    if role == "asset":
        _configure_asset_services(db)
    elif role == "recall":
        _configure_recall_services(db)
    elif role == "distill":
        _configure_distill_services(db)


def _build_convergence_service():
    """构造 ConvergenceDashboardService（可选）。

    从环境变量读取 promotion 相关配置，构造 PromotionOrchestrator，
    取其 graph + scenarios 构造 ConvergenceDashboardService。

    依赖环境变量：
    - CODING_SOFTWARE：编码软件（trae/cursor/claude_code/windsurf/cline，默认 trae）
    - GIT_REPO_PATH：仓库根路径（默认当前目录）

    构造失败时返回 None（governance 看板的 convergence 字段为 None，
    /v1/governance/convergence 端点返回 503）。
    """
    try:
        from pathlib import Path

        from server.distill_team.promotion.dashboard_service import (
            ConvergenceDashboardService,
        )
        from server.distill_team.promotion.manager import PromotionOrchestrator

        software = os.environ.get("CODING_SOFTWARE", "trae").strip().lower() or None
        repo_root = os.environ.get("GIT_REPO_PATH", ".").strip() or None
        project_root = Path(repo_root) if repo_root else None

        orchestrator = PromotionOrchestrator(
            software=software,
            project_root=project_root,
        )
        return ConvergenceDashboardService(
            graph=orchestrator.graph,
            scenarios=orchestrator.scenarios,
        )
    except Exception as exc:
        logger.warning("ConvergenceDashboardService 构造失败（端点将返回 503）: %s", exc)
        return None


def _configure_asset_services(db) -> None:
    """注入 asset 角色的全部 Service（binding + governance + webhook）。"""
    # --- binding 域 ---
    try:
        from server.binding.api import configure_binding_api
        from server.binding.auth_service import AgentApiKeyService
        from server.binding.binding_service import BindingService
        from server.binding.category_suggest import CategorySuggestService
        from server.binding.tool_review import ToolReviewService

        configure_binding_api(
            binding=BindingService(db),
            category=CategorySuggestService(db),
            auth=AgentApiKeyService(db),
            tool=ToolReviewService(db),
        )
        logger.info("binding 服务注入完成")
    except Exception as exc:
        logger.warning("binding 服务注入失败: %s", exc)

    # --- governance 域 ---
    try:
        from server.governance.metrics import configure_governance, GovernanceMetrics
        from server.governance.dashboard import DashboardService

        # 收敛性看板（可选注入：构造 PromotionOrchestrator 获取 graph + scenarios）
        convergence_service = _build_convergence_service()

        # 注入 dashboard 时绑定 convergence_provider（与独立端点共用同一 service）
        dashboard_svc = DashboardService(
            db,
            convergence_provider=(
                convergence_service.get_snapshot_dict
                if convergence_service is not None
                else None
            ),
        )

        configure_governance(
            GovernanceMetrics(db),
            dashboard=dashboard_svc,
            convergence=convergence_service,
        )
        logger.info("governance 服务注入完成")
    except Exception as exc:
        logger.warning("governance 服务注入失败: %s", exc)

    # --- webhook ---
    try:
        from server.infra_git.webhook import configure_webhook

        secret = os.environ.get("WEBHOOK_SECRET", "")
        configure_webhook(secret=secret)
        logger.info("webhook 配置注入完成")
    except Exception as exc:
        logger.warning("webhook 配置注入失败: %s", exc)

    # --- assets 域（前端界面用） ---
    try:
        from server.assets.api import configure_assets_api

        configure_assets_api(db)
        logger.info("assets 服务注入完成")
    except Exception as exc:
        logger.warning("assets 服务注入失败: %s", exc)

    # --- team 域（团队与成员管理，旧团队链路） ---
    # 未注册 team/comm 路由时无需注入对应服务
    if not legacy_team_routes_enabled():
        logger.info("旧团队链路（team / comm）默认停用，跳过服务注入")
        return

    try:
        from server.team.api import configure_team_api

        configure_team_api(db)
        logger.info("team 服务注入完成")
    except Exception as exc:
        logger.warning("team 服务注入失败: %s", exc)

    # --- comm 域（成员 AI 通信 / 影子通信） ---
    try:
        from server.comm.api import configure_comm_api

        configure_comm_api(db)
        logger.info("comm 服务注入完成")
    except Exception as exc:
        logger.warning("comm 服务注入失败: %s", exc)


def _configure_recall_services(db) -> None:
    """注入 recall 角色的 RecallService（消除 R036 双轨制反模式）。

    构造完整依赖链并调用 configure_recall(svc)，与生产路径一致。
    依赖从环境变量配置：
    - EMBEDDING_ACTIVE_VERSION / EMBEDDING_SHADOW_VERSION / EMBEDDING_DIM
    - GIT_PROVIDER (gitlab / gitea / libgit2，默认 libgit2)
    - GIT_REPO_PATH / GITEA_BASE_URL / GITLAB_BASE_URL 等
    - REPO_URL（可选）

    依赖构造失败时降级为跳过（保留端点 503 行为，但日志明确说明原因）。
    """
    try:
        from pathlib import Path

        from server.infra_db.asset_index import AssetIndex
        from server.infra_db.counts_check import CountsChecker
        from server.infra_db.embedding import EmbeddingService
        from server.infra_db.sync import SyncService
        from server.infra_db.vectorstore import InMemoryVectorStore
        from server.infra_git.git_provider import create_git_provider
        from server.infra_git.restricted import create_restricted_reader
        from server.recall.api import configure_recall
        from server.recall.service import RecallService

        # 1. embedding_service（默认哈希 embedding，生产由 Agent 7 LLMProvider 注入）
        embedding_service = EmbeddingService()

        # 2. vector_store（默认 InMemory，生产 docker-compose 用 Qdrant/PGVector）
        vector_store = InMemoryVectorStore()

        # 3. asset_index（注入 embedding 版本配置）
        asset_index = AssetIndex(
            db,
            active_embedding_version=embedding_service.get_active_version(),
            shadow_embedding_version=embedding_service.get_shadow_version(),
        )

        # 4. counts_checker
        counts_checker = CountsChecker(db)

        # 5. git_provider（优先环境变量配置）
        git_provider = create_git_provider()

        # 6. repo_root / repo_url
        repo_root = os.environ.get("GIT_REPO_PATH", ".")
        repo_url = os.environ.get("REPO_URL", "")

        # 7. sync_service
        sync_service = SyncService(
            database=db,
            git_provider=git_provider,
            asset_index=asset_index,
            embedding_service=embedding_service,
            counts_checker=counts_checker,
            repo_root=repo_root,
        )

        # 8. restricted_reader
        restricted_reader = create_restricted_reader(Path(repo_root))

        # 9. head_resolver（从环境变量读取，未配置时返回空字符串）
        def _head_resolver() -> str:
            return os.environ.get("GIT_HEAD_SHA", "")

        # 10. RecallService + 注入（与测试侧 build_router(svc) 共用同一 Service 类）
        svc = RecallService(
            database=db,
            asset_index=asset_index,
            embedding_service=embedding_service,
            sync_service=sync_service,
            vector_store=vector_store,
            git_provider=git_provider,
            repo_root=repo_root,
            restricted_reader=restricted_reader,
            head_resolver=_head_resolver,
            repo_url=repo_url,
            offline_root=repo_root,
        )
        configure_recall(svc)
        logger.info(
            "recall 服务注入完成（embedding_version=%s, vector_store=%s, git_provider=%s）",
            embedding_service.get_active_version(),
            type(vector_store).__name__,
            type(git_provider).__name__,
        )
    except Exception as exc:
        # 依赖缺失（如 pygit2 未装、GITEA_BASE_URL 未配）时降级为跳过
        logger.warning("recall 服务注入失败（端点将返回 503）: %s", exc)


def _configure_distill_services(db) -> None:
    """注入 distill 角色的 Service（LLMProvider + BudgetManager）。

    通过 LLM_PROVIDER 环境变量选择 provider 类型：
    - "openai"（默认）：OpenAI 兼容格式（OpenAI/DeepSeek/Moonshot/通义千问/vLLM）
    - "anthropic"：Anthropic Claude Messages API 格式

    依赖环境变量：
    - LLM_PROVIDER：provider 类型（openai/anthropic，默认 openai）
    - LLM_BASE_URL：API 端点
    - LLM_API_KEY：API 密钥
    - LLM_MODEL：模型名

    未配置 LLM_BASE_URL/LLM_API_KEY 时降级为 MockLLMProvider（返回固定 JSON，用于流程验证）。
    """
    from server.distill_personal.api import configure_distill_api
    from server.distill_personal.budget import BudgetManager
    from server.distill_personal.llm_provider import create_llm_provider

    base_url = os.environ.get("LLM_BASE_URL", "").strip()
    api_key = os.environ.get("LLM_API_KEY", "").strip()
    model = os.environ.get("LLM_MODEL", "").strip()
    provider_type = os.environ.get("LLM_PROVIDER", "openai").strip().lower()

    if base_url and api_key:
        llm_provider = create_llm_provider(
            provider=provider_type,
            base_url=base_url,
            api_key=api_key,
            model=model or None,
        )
        logger.info(
            "distill LLMProvider 配置完成: provider=%s, base_url=%s, model=%s",
            provider_type, base_url, model,
        )
    else:
        # 降级：MockLLMProvider，返回固定 JSON，用于流程验证
        llm_provider = _MockLLMProvider()
        logger.warning(
            "distill LLM_BASE_URL/LLM_API_KEY 未配置，降级为 MockLLMProvider"
            "（返回固定响应，仅用于流程验证）"
        )

    budget_mgr = BudgetManager(default_daily_budget=100_000)
    configure_distill_api(llm_provider=llm_provider, budget_mgr=budget_mgr)
    logger.info("distill 服务注入完成（BudgetManager default_daily_budget=100_000）")


class _MockLLMProvider:
    """Mock LLM Provider（未配置真实 LLM 时降级使用）。

    返回固定 JSON 响应，满足 schema 校验，用于端到端流程验证。
    实现 LLMChatLike 协议（chat 方法）。
    """

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        schema: dict | None = None,
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> dict:
        # 有 schema 时返回 skip=true 的空资产（让 Deep 阶段正常走 SKIP 分支）
        if schema is not None:
            import json

            return {
                "content": json.dumps({
                    "skip": True,
                    "asset": {},
                    "confidence": 0.0,
                }),
                "usage": {"total_tokens": 10, "prompt_tokens": 8, "completion_tokens": 2},
                "model": "mock-llm",
            }
        # 无 schema 时返回固定文本
        return {
            "content": "[MockLLM] LLM_BASE_URL 未配置，返回固定响应",
            "usage": {"total_tokens": 10, "prompt_tokens": 8, "completion_tokens": 2},
            "model": "mock-llm",
        }


# ---------------------------------------------------------------------------
# FastAPI app 构建
# ---------------------------------------------------------------------------

def _resolve_frontend_dir():
    """解析前端静态文件目录。

    优先级：
    1. 环境变量 TEAMHARNESS_FRONTEND_DIR（显式指定）
    2. All-in-One / 单机模式：包内 frontend/ 目录（PyInstaller 打包后位于 _MEIPASS/frontend）
    3. docker-compose 模式：不挂载（由 nginx 服务前端）

    返回 Path | None：未配置时返回 None（不挂载前端）。
    """
    env_dir = os.environ.get("TEAMHARNESS_FRONTEND_DIR", "").strip()
    if env_dir:
        p = Path(env_dir)
        if p.is_dir():
            return p
        logger.warning("TEAMHARNESS_FRONTEND_DIR 指定的目录不存在: %s", p)
        return None

    # 打包环境：PyInstaller _MEIPASS / sys._MEIPASS
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        p = Path(meipass) / "frontend"
        if p.is_dir():
            return p

    # 开发环境：项目根目录下的 frontend/
    # server/app.py 位于 <root>/server/app.py，前端在 <root>/frontend/
    server_dir = Path(__file__).resolve().parent  # server/
    root = server_dir.parent  # 项目根
    p = root / "frontend"
    if p.is_dir():
        return p

    return None


def _mount_frontend(app, frontend_dir) -> None:
    """挂载前端静态文件到根路径（同源部署，Vue SPA）。

    路由策略：
    - /v1/* / healthz / .well-known 等已注册的 API 路由优先
    - 其余路径回退到前端静态文件
    - /index.html 禁止缓存（确保前端更新即时生效）

    实现方式：StaticFiles + catch-all 路由。
    已注册的 API 路由优先级高于 StaticFiles mount。
    """
    from fastapi.staticfiles import StaticFiles
    from fastapi.responses import FileResponse

    # 前端静态资源挂在 /static（vendor/ services/ 等），根路径返回 index.html
    static_dir = frontend_dir
    # 显式挂载子目录为静态资源（vendor / services）
    for sub in ("vendor", "services"):
        sub_path = static_dir / sub
        if sub_path.is_dir():
            app.mount(f"/{sub}", StaticFiles(directory=str(sub_path)), name=f"frontend-{sub}")

    # 根路径返回 index.html
    index_path = static_dir / "index.html"

    @app.get("/", include_in_schema=False)
    async def serve_index():
        return FileResponse(
            str(index_path),
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )

    # 其余前端路径回退到 index.html（Vue Router history 模式）
    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str):
        # 已注册的 API 路由会优先匹配，这里只处理前端路径
        candidate = static_dir / full_path
        if candidate.is_file():
            return FileResponse(str(candidate))
        # 回退到 index.html
        return FileResponse(
            str(index_path),
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )

    logger.info("前端静态文件挂载完成: %s", static_dir)


def create_app(role: str):
    """创建 FastAPI app 并按 role 注册路由。"""
    from fastapi import FastAPI
    from fastapi.middleware.cors import CORSMiddleware

    if role not in ROLE_ROUTERS:
        raise ValueError(f"未知 role: {role}，可选: {list(ROLE_ROUTERS.keys())}")

    app = FastAPI(
        title=f"TeamHarness {role}-service",
        version="1.0.0",
        description=f"TeamHarness {role} 服务（docker-compose 部署）",
    )

    # CORS 中间件：前端与 API 同源，只放行白名单来源（禁止 "*" + credentials 并存）
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # 注册 role 专属路由
    ROLE_ROUTERS[role](app)

    # 所有角色都注册 system 路由
    _register_system_router(app)

    # 根路径健康检查
    @app.get("/healthz")
    async def healthz():
        return {"status": "ok", "role": role}

    # 挂载前端静态文件（同源部署：桌面 / All-in-One / 单机模式）
    # docker-compose 模式下由 nginx 服务前端，不挂载
    frontend_dir = _resolve_frontend_dir()
    if frontend_dir is not None:
        _mount_frontend(app, frontend_dir)

    logger.info("FastAPI app 创建完成 (role=%s)", role)
    return app


# ---------------------------------------------------------------------------
# CLI 入口
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="TeamHarness 服务端启动")
    parser.add_argument(
        "--role",
        required=True,
        choices=list(ROLE_ROUTERS.keys()),
        help="服务角色",
    )
    parser.add_argument("--host", default="0.0.0.0", help="监听地址")
    parser.add_argument("--port", type=int, default=8080, help="监听端口")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    )

    logger.info("启动 TeamHarness %s-service (host=%s, port=%d)", args.role, args.host, args.port)

    # 初始化 DB + 注入服务（失败不阻塞启动，API 返回 503）
    db = _init_db_if_configured()
    _configure_services(args.role, db)

    app = create_app(args.role)

    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
