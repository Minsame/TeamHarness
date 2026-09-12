"""收敛性看板模块。

计算提炼循环的健康度指标，判断循环是良性（收敛）还是恶性（空转/回流/过度泛化/过度坍缩）。

三个核心指标：
1. 规则总数 × 平均场景覆盖率：良性循环中两者稳定或上升
2. 信息增益：新规则与已有规则的最大相似度。增益≈0 → 空转循环信号
3. 升维链健康度：图谱中 PROMOTED_FROM 链的内容变更率。链上不变只改元数据 = 空转

用法：
    metrics = ConvergenceMetrics(graph, scenarios)
    snapshot = metrics.snapshot()
    gain = metrics.compute_info_gain(new_rule, existing_rules, embedding_func)
    chains = metrics.compute_promotion_chain_health()
"""

from __future__ import annotations

import difflib
from collections.abc import Callable
from dataclasses import dataclass, field

from server.distill_team.promotion.adapters.base import RuleEntry
from server.distill_team.promotion.graph import GraphRegistry
from server.distill_team.promotion.models import GraphRelationType
from server.distill_team.promotion.scenarios import ScenarioStore
from server.distill_team.promotion.retest import _cosine_similarity


@dataclass
class ConvergenceSnapshot:
    """收敛性看板快照（某个时间点的指标切片）。"""

    rule_count: int = 0  # 规则总数
    scenario_count: int = 0  # 场景总数（不含继承）
    avg_scenarios_per_rule: float = 0.0  # 平均场景数/规则
    # 升维链长度分布：{链长度: 链数量}
    promotion_chain_lengths: dict[int, int] = field(default_factory=dict)
    # 是否有 embedding_func 可用于信息增益计算
    info_gain_available: bool = False
    # 收敛判断（需要历史快照对比，单次快照无法判断）
    converged: bool | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "rule_count": self.rule_count,
            "scenario_count": self.scenario_count,
            "avg_scenarios_per_rule": round(self.avg_scenarios_per_rule, 2),
            "promotion_chain_lengths": self.promotion_chain_lengths,
            "info_gain_available": self.info_gain_available,
            "converged": self.converged,
        }


class ConvergenceMetrics:
    """收敛性指标计算器。

    基于 GraphRegistry + ScenarioStore 计算提炼循环健康度指标。
    """

    def __init__(
        self,
        graph: GraphRegistry,
        scenarios: ScenarioStore,
    ) -> None:
        self._graph = graph
        self._scenarios = scenarios

    # ------------------------------------------------------------------
    # 快照
    # ------------------------------------------------------------------

    def snapshot(self) -> ConvergenceSnapshot:
        """计算当前收敛性快照。"""
        # 规则总数
        nodes = self._graph.list_nodes()
        rule_nodes = [n for n in nodes if n.node_type == "rule"]
        rule_count = len(rule_nodes)

        # 场景总数（直接场景，不含继承）
        all_scenarios = self._scenarios.list_all_scenarios()
        scenario_count = len(all_scenarios)

        # 平均场景数/规则
        avg = scenario_count / rule_count if rule_count > 0 else 0.0

        # 升维链长度分布
        chains = self._compute_promotion_chains()
        chain_lengths: dict[int, int] = {}
        for chain in chains.values():
            length = len(chain)
            chain_lengths[length] = chain_lengths.get(length, 0) + 1

        return ConvergenceSnapshot(
            rule_count=rule_count,
            scenario_count=scenario_count,
            avg_scenarios_per_rule=avg,
            promotion_chain_lengths=chain_lengths,
            info_gain_available=False,
            converged=None,
        )

    # ------------------------------------------------------------------
    # 信息增益
    # ------------------------------------------------------------------

    def compute_info_gain(
        self,
        new_rule_content: str,
        existing_rules: list[RuleEntry],
        embedding_func: Callable[[str], list[float]] | None = None,
    ) -> float:
        """计算信息增益：新规则与已有规则的最大相似度。

        增益≈0 → 空转循环信号（新规则与已有规则语义等价）
        增益≈1 → 完全新信息（与已有规则无语义重叠）

        Args:
            new_rule_content: 新规则的文本内容
            existing_rules: 已有规则列表
            embedding_func: 可选 embedding 函数。无则降级用 difflib 字面相似度

        Returns:
            最大相似度（0~1）。值越低信息增益越高（越不重复）。
            注意：这里返回的是"最大相似度"，即"最像的已有规则"。
            值高 = 像已有规则 = 增益低（空转信号）
            值低 = 不像已有规则 = 增益高（新信息）
        """
        if not existing_rules:
            return 0.0  # 无已有规则，信息增益最大

        if embedding_func is not None:
            new_vec = embedding_func(new_rule_content)
            max_sim = 0.0
            for rule in existing_rules:
                rule_text = rule.title + "\n" + rule.content
                rule_vec = embedding_func(rule_text)
                sim = _cosine_similarity(new_vec, rule_vec)
                if sim > max_sim:
                    max_sim = sim
            return max_sim

        # 降级：difflib 字面相似度
        max_ratio = 0.0
        for rule in existing_rules:
            rule_text = (rule.title + "\n" + rule.content).lower()
            ratio = difflib.SequenceMatcher(
                None, new_rule_content.lower(), rule_text
            ).ratio()
            if ratio > max_ratio:
                max_ratio = ratio
        return max_ratio

    # ------------------------------------------------------------------
    # 升维链健康度
    # ------------------------------------------------------------------

    def _compute_promotion_chains(self) -> dict[str, list[str]]:
        """从图谱中追溯所有 PROMOTED_FROM 升维链。

        返回 {终点规则ID: [规则ID, ...]}，列表从源（归档经验）到终点（最高维规则）。
        """
        relations = self._graph._load_relations()
        # 构建 PROMOTED_FROM 邻接表：规则 → 归档经验
        # PROMOTED_FROM 是 rule → experience，反向追溯
        promoted_from: dict[str, list[str]] = {}
        for r in relations:
            if r.relation_type == GraphRelationType.PROMOTED_FROM:
                promoted_from.setdefault(r.source_id, []).append(r.target_id)

        # 从每个规则出发，追溯 PROMOTED_FROM 链
        chains: dict[str, list[str]] = {}
        nodes = self._graph.list_nodes()
        rule_ids = [n.node_id for n in nodes if n.node_type == "rule"]

        for rule_id in rule_ids:
            chain = self._trace_chain(rule_id, promoted_from)
            if len(chain) > 1:  # 只记录有升维历史的链
                chains[rule_id] = chain

        return chains

    @staticmethod
    def _trace_chain(
        rule_id: str,
        promoted_from: dict[str, list[str]],
    ) -> list[str]:
        """追溯升维链：从规则出发，沿 PROMOTED_FROM 边到归档经验。"""
        chain = [rule_id]
        current = rule_id
        visited: set[str] = {rule_id}
        while current in promoted_from:
            next_ids = promoted_from[current]
            if not next_ids:
                break
            # 取第一个（通常只有一条 PROMOTED_FROM）
            next_id = next_ids[0]
            if next_id in visited:
                break  # 防环
            chain.append(next_id)
            visited.add(next_id)
            current = next_id
        return chain

    def compute_promotion_chain_health(self) -> dict[str, list[str]]:
        """计算升维链健康度。

        返回每条升维链的节点序列。
        链上 hash 不变只改元数据 = 空转（需调用方对比内容 hash 判断）。
        """
        return self._compute_promotion_chains()

    # ------------------------------------------------------------------
    # 收敛判断
    # ------------------------------------------------------------------

    @staticmethod
    def is_converging(
        current: ConvergenceSnapshot,
        previous: ConvergenceSnapshot | None,
    ) -> bool | None:
        """判断提炼循环是否收敛（良性）。

        判据：
        - 无历史快照 → None（无法判断）
        - 规则总数稳定或上升 + 场景覆盖率稳定或上升 → True（收敛）
        - 规则总数单调下降且场景覆盖率下降 → False（过度坍缩）
        - 规则总数爆炸增长 → False（空转循环，不断产出等价规则）

        Returns:
            True = 收敛中，False = 恶性循环，None = 数据不足
        """
        if previous is None:
            return None

        rule_trend = current.rule_count - previous.rule_count
        scenario_trend = current.scenario_count - previous.scenario_count

        # 规则总数爆炸增长（空转循环信号）
        if rule_trend > 0 and scenario_trend == 0:
            return False

        # 规则数和场景数都下降（过度坍缩）
        if rule_trend < 0 and scenario_trend < 0:
            return False

        # 稳定或上升 → 收敛
        return True


__all__ = ["ConvergenceMetrics", "ConvergenceSnapshot"]
