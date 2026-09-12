"""收敛性看板服务（promotion 模块对外暴露的 Service）。

将 ConvergenceMetrics 包装为可注入 governance 看板的服务。

用法：
    svc = ConvergenceDashboardService(graph, scenarios)
    snapshot_dict = svc.get_snapshot_dict()
"""

from __future__ import annotations

from typing import Any

from server.distill_team.promotion.convergence import ConvergenceMetrics
from server.distill_team.promotion.graph import GraphRegistry
from server.distill_team.promotion.scenarios import ScenarioStore


class ConvergenceDashboardService:
    """收敛性看板服务。

    包装 ConvergenceMetrics，提供 to_dict 接口供 governance 看板聚合。
    未注入 graph / scenarios 时返回空快照（不阻塞 governance 看板其他字段）。
    """

    def __init__(
        self,
        graph: GraphRegistry | None = None,
        scenarios: ScenarioStore | None = None,
        *,
        embedding_func: Any | None = None,
    ) -> None:
        self._graph = graph
        self._scenarios = scenarios
        self._embedding_func = embedding_func

    @property
    def available(self) -> bool:
        """是否已注入足够的依赖以计算收敛性指标。"""
        return self._graph is not None and self._scenarios is not None

    def get_snapshot_dict(self) -> dict[str, Any]:
        """返回收敛性快照字典。

        未注入依赖时返回空快照（不抛异常，不阻塞看板聚合）。
        """
        if not self.available:
            return {
                "available": False,
                "rule_count": 0,
                "scenario_count": 0,
                "avg_scenarios_per_rule": 0.0,
                "promotion_chain_lengths": {},
                "info_gain_available": False,
                "converged": None,
            }

        metrics = ConvergenceMetrics(self._graph, self._scenarios)  # type: ignore[arg-type]
        snap = metrics.snapshot()
        data = snap.to_dict()
        data["available"] = True
        return data

    def get_info_gain(
        self,
        new_rule_content: str,
        existing_rules: list,
    ) -> float:
        """计算信息增益（供前端实时查询用）。

        未注入依赖时返回 0.0（不抛异常）。
        """
        if not self.available:
            return 0.0
        metrics = ConvergenceMetrics(self._graph, self._scenarios)  # type: ignore[arg-type]
        return metrics.compute_info_gain(
            new_rule_content,
            existing_rules,
            embedding_func=self._embedding_func,
        )


__all__ = ["ConvergenceDashboardService"]
