"""SubTask 9.3+9.13: 治理看板测试。

覆盖：
- module_stats 聚合
- split_suggestions 呈现
- orphan_asset_alerts（未登记告警）
- recall_hit_rates（召回命中率）
- adoption_rates（采纳率）
- repo_size_alerts（仓库大小告警）
- counts_mismatch 告警
- archive_overdue 告警
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from server.governance.dashboard import DashboardService
from server.governance.archive import SemanticArchiveService


class TestDashboard:
    """治理看板聚合。"""

    def test_dashboard_aggregates_all(
        self, database, asset_index, archive_root, upsert_helper
    ):
        """get_dashboard 聚合全部数据。"""
        upsert_helper(
            asset_index,
            id="rule-1",
            content="# test",
            module_path="modules/backend",
        )
        svc = DashboardService(database, archive_root=archive_root)
        data = svc.get_dashboard()
        assert data.generated_at
        assert isinstance(data.module_stats, list)
        assert isinstance(data.split_suggestions, list)
        assert isinstance(data.orphan_asset_alerts, list)
        assert isinstance(data.recall_hit_rates, list)
        assert isinstance(data.adoption_rates, list)

    def test_orphan_asset_detected(
        self, database, asset_index, archive_root, upsert_helper
    ):
        """module_path 为空的 active 资产 → orphan 告警。"""
        upsert_helper(asset_index, id="orphan-rule", content="# test", module_path="")
        svc = DashboardService(database, archive_root=archive_root)
        data = svc.get_dashboard()
        orphan_alerts = [
            a for a in data.orphan_asset_alerts if a.category == "orphan_asset"
        ]
        assert len(orphan_alerts) == 1
        assert orphan_alerts[0].asset_id == "orphan-rule"

    def test_no_orphan_when_module_set(
        self, database, asset_index, archive_root, upsert_helper
    ):
        """module_path 非空 → 无 orphan 告警。"""
        upsert_helper(
            asset_index,
            id="rule-1",
            content="# test",
            module_path="modules/backend",
        )
        svc = DashboardService(database, archive_root=archive_root)
        data = svc.get_dashboard()
        orphan_alerts = [
            a for a in data.orphan_asset_alerts if a.category == "orphan_asset"
        ]
        assert len(orphan_alerts) == 0

    def test_recall_hit_rates(
        self, database, asset_index, archive_root, upsert_helper, recall_log_helper
    ):
        """recall_hit_rates 按模块聚合。"""
        upsert_helper(
            asset_index,
            id="rule-1",
            content="# test",
            module_path="modules/backend",
        )
        # 2 条 list + 1 条 read
        recall_log_helper(
            database, asset_id="rule-1", module_path="modules/backend", query="lint"
        )
        recall_log_helper(
            database, asset_id="rule-1", module_path="modules/backend", query="lint"
        )
        recall_log_helper(
            database, asset_id="rule-1", module_path="modules/backend", query=""
        )

        svc = DashboardService(database, archive_root=archive_root)
        data = svc.get_dashboard()
        backend_rates = [
            r for r in data.recall_hit_rates if r.module_path == "modules/backend"
        ]
        assert len(backend_rates) == 1
        assert backend_rates[0].recall_count == 3
        assert backend_rates[0].read_count == 1
        assert backend_rates[0].hit_rate == 1.0 / 3.0
        assert backend_rates[0].asset_count == 1

    def test_counts_mismatch_alert(
        self, database, asset_index, archive_root, upsert_helper
    ):
        """declared vs actual 不一致 → counts_mismatch 告警。"""
        from server.infra_db.models import ModuleStats
        from sqlalchemy import insert

        upsert_helper(
            asset_index,
            id="rule-1",
            content="# test",
            module_path="modules/backend",
        )
        # 写入 declared counts 与 actual 不一致
        with database.session() as sess:
            sess.add(
                ModuleStats(
                    module_path="modules/backend",
                    declared_asset_count=5,  # actual 是 1
                    declared_submodule_count=0,
                    actual_asset_count=1,
                    actual_submodule_count=0,
                    counts_consistent=False,
                    last_synced_at=datetime.now(timezone.utc),
                    last_synced_commit="abc",
                )
            )

        svc = DashboardService(database, archive_root=archive_root)
        data = svc.get_dashboard()
        mismatch_alerts = [
            a for a in data.orphan_asset_alerts if a.category == "counts_mismatch"
        ]
        assert len(mismatch_alerts) == 1
        assert "modules/backend" in mismatch_alerts[0].message

    def test_archive_overdue_alert(
        self, database, asset_index, archive_root, upsert_helper
    ):
        """归档过期 → archive_overdue 告警。"""
        upsert_helper(asset_index, id="rule-x", content="# test")
        archive_svc = SemanticArchiveService(
            database, archive_root=archive_root, ttl_days=1
        )
        archive_svc.archive_asset(asset_id="rule-x")
        # 改为已过期
        manifest = archive_svc._read_manifest()
        manifest[0]["hard_delete_at"] = (
            datetime.now(timezone.utc) - timedelta(days=1)
        ).isoformat()
        archive_svc._write_manifest(manifest)

        svc = DashboardService(database, archive_root=archive_root)
        data = svc.get_dashboard()
        overdue_alerts = [
            a for a in data.orphan_asset_alerts if a.category == "archive_overdue"
        ]
        assert len(overdue_alerts) == 1
        assert overdue_alerts[0].asset_id == "rule-x"

    def test_get_overview(
        self, database, asset_index, archive_root, upsert_helper
    ):
        """get_overview 返回概览统计。"""
        upsert_helper(asset_index, id="rule-1", module_path="modules/backend")
        upsert_helper(asset_index, id="rule-2", module_path="modules/backend")
        upsert_helper(asset_index, id="orphan", module_path="")

        svc = DashboardService(database, archive_root=archive_root)
        overview = svc.get_overview()
        assert overview["asset_total"] == 3
        assert overview["asset_active"] == 3
        assert overview["module_count"] == 1  # modules/backend
        assert overview["orphan_asset_count"] == 1


# ---------------------------------------------------------------------------
# HTTP 端点 GET /v1/governance/dashboard（SubTask 9.3 + Agent 10 契约回归）
# ---------------------------------------------------------------------------


class TestGovernanceDashboardEndpoint:
    """GET /v1/governance/dashboard HTTP 端点。

    覆盖：
    - happy path：注入服务后返回 200 + 看板聚合数据
    - 服务未注入 → 503
    全局服务变量用 monkeypatch 注入，测试结束自动清理（遵守
    gotchas.md「测试全局状态隔离」规则）。
    """

    def _build_app(self):
        from fastapi import FastAPI

        from server.governance.metrics import governance_router

        app = FastAPI()
        app.include_router(governance_router)
        return app

    def test_get_governance_dashboard_happy_path(
        self, database, asset_index, archive_root, upsert_helper, monkeypatch
    ):
        """注入服务后 GET /v1/governance/dashboard 返回 200 + 看板数据。"""
        from fastapi.testclient import TestClient

        upsert_helper(
            asset_index,
            id="rule-1",
            content="# test",
            module_path="modules/backend",
        )
        svc = DashboardService(database, archive_root=archive_root)
        monkeypatch.setattr(
            "server.governance.metrics._GOVERNANCE_DASHBOARD", svc
        )

        client = TestClient(self._build_app())
        resp = client.get("/v1/governance/dashboard")
        assert resp.status_code == 200
        data = resp.json()
        # 契约字段（overview.md §1 GovernanceService）：
        # {module_stats, split_suggestions, alerts}
        assert "module_stats" in data
        assert "split_suggestions" in data
        # 告警类字段
        assert "orphan_asset_alerts" in data
        assert "recall_hit_rates" in data
        assert "adoption_rates" in data
        assert "repo_size_alerts" in data
        assert data["generated_at"]

    def test_get_governance_dashboard_service_not_configured_returns_503(
        self, monkeypatch
    ):
        """服务未注入时 GET /v1/governance/dashboard 返回 503（非 404/500）。"""
        from fastapi.testclient import TestClient

        monkeypatch.setattr(
            "server.governance.metrics._GOVERNANCE_DASHBOARD", None
        )
        client = TestClient(self._build_app())

        resp = client.get("/v1/governance/dashboard")
        assert resp.status_code == 503


# ---------------------------------------------------------------------------
# HTTP 端点 GET /v1/governance/convergence（收敛性看板）
# ---------------------------------------------------------------------------


class TestGovernanceConvergenceEndpoint:
    """GET /v1/governance/convergence HTTP 端点。

    覆盖：
    - happy path：注入服务后返回 200 + 收敛性快照
    - 服务未注入 → 503
    - 未注入依赖时返回 available=False（不抛异常）
    """

    def _build_app(self):
        from fastapi import FastAPI

        from server.governance.metrics import governance_router

        app = FastAPI()
        app.include_router(governance_router)
        return app

    def test_convergence_service_not_configured_returns_503(self, monkeypatch):
        """服务未注入时 GET /v1/governance/convergence 返回 503。"""
        from fastapi.testclient import TestClient

        monkeypatch.setattr(
            "server.governance.metrics._GOVERNANCE_CONVERGENCE", None
        )
        client = TestClient(self._build_app())
        resp = client.get("/v1/governance/convergence")
        assert resp.status_code == 503

    def test_convergence_service_configured_returns_snapshot(self, monkeypatch):
        """注入服务后返回 200 + 收敛性快照字段。"""
        from fastapi.testclient import TestClient

        from server.distill_team.promotion.dashboard_service import (
            ConvergenceDashboardService,
        )

        # 未注入 graph/scenarios，应返回 available=False（不抛异常）
        svc = ConvergenceDashboardService(graph=None, scenarios=None)
        monkeypatch.setattr(
            "server.governance.metrics._GOVERNANCE_CONVERGENCE", svc
        )
        client = TestClient(self._build_app())
        resp = client.get("/v1/governance/convergence")
        assert resp.status_code == 200
        data = resp.json()
        assert data["available"] is False
        assert data["rule_count"] == 0
        assert data["scenario_count"] == 0
        assert data["converged"] is None

    def test_convergence_service_with_real_metrics(self, monkeypatch, tmp_path):
        """注入完整 ConvergenceDashboardService 后返回真实指标。"""
        from fastapi.testclient import TestClient

        from server.distill_team.promotion.adapters.base import MemoryLayout
        from server.distill_team.promotion.dashboard_service import (
            ConvergenceDashboardService,
        )
        from server.distill_team.promotion.graph import GraphRegistry
        from server.distill_team.promotion.models import (
            GraphNode,
            ScenarioEntry,
        )
        from server.distill_team.promotion.scenarios import ScenarioStore

        layout = MemoryLayout(
            project_rules_dir=tmp_path / "project_rules",
            global_rules_dir=tmp_path / "global_rules",
            user_profile_path=tmp_path / "profile.md",
            archive_path=tmp_path / "archive.md",
            graph_path=tmp_path / "graph.md",
            scenarios_path=tmp_path / "scenarios.jsonl",
            cross_project_root=tmp_path / "cross",
        )
        graph = GraphRegistry(layout)
        scenarios = ScenarioStore(layout, graph)

        # 注册 2 个规则 + 3 个场景
        for rid in ("R001", "R002"):
            graph.register_node(GraphNode(
                node_id=rid,
                node_type="rule",
                name=rid,
                location="",
            ))
        for i in range(3):
            scenarios.add_scenario(ScenarioEntry(
                scenario_id=scenarios.get_next_id(),
                rule_id="R001",
                trigger_context=f"case {i}",
                expected_behavior="",
            ))

        svc = ConvergenceDashboardService(graph=graph, scenarios=scenarios)
        monkeypatch.setattr(
            "server.governance.metrics._GOVERNANCE_CONVERGENCE", svc
        )
        client = TestClient(self._build_app())
        resp = client.get("/v1/governance/convergence")
        assert resp.status_code == 200
        data = resp.json()
        assert data["available"] is True
        assert data["rule_count"] == 2
        assert data["scenario_count"] == 3
        assert data["avg_scenarios_per_rule"] == 1.5
        assert data["converged"] is None  # 单次快照无法判断收敛


# ---------------------------------------------------------------------------
# DashboardService.convergence_provider 集成测试
# ---------------------------------------------------------------------------


class TestDashboardConvergenceIntegration:
    """DashboardService 的 convergence_provider 集成。"""

    def test_dashboard_without_convergence_provider(
        self, database, archive_root
    ):
        """未注入 convergence_provider → convergence 字段为 None。"""
        svc = DashboardService(database, archive_root=archive_root)
        data = svc.get_dashboard()
        assert data.convergence is None

        d = data.to_dict()
        assert d["convergence"] is None

    def test_dashboard_with_convergence_provider(
        self, database, archive_root
    ):
        """注入 convergence_provider → convergence 字段为 dict。"""
        def provider():
            return {
                "available": True,
                "rule_count": 5,
                "scenario_count": 10,
                "avg_scenarios_per_rule": 2.0,
            }

        svc = DashboardService(
            database,
            archive_root=archive_root,
            convergence_provider=provider,
        )
        data = svc.get_dashboard()
        assert data.convergence is not None
        assert data.convergence["available"] is True
        assert data.convergence["rule_count"] == 5
        assert data.convergence["scenario_count"] == 10

    def test_dashboard_with_failing_provider_returns_error_dict(
        self, database, archive_root
    ):
        """provider 抛异常 → convergence 字段返回 {available:False, error:...}。"""
        def failing_provider():
            raise RuntimeError("test failure")

        svc = DashboardService(
            database,
            archive_root=archive_root,
            convergence_provider=failing_provider,
        )
        data = svc.get_dashboard()
        assert data.convergence is not None
        assert data.convergence["available"] is False
        assert "test failure" in data.convergence["error"]
