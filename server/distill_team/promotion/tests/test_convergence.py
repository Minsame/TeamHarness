"""收敛性看板测试。

覆盖：
- snapshot 基础指标（规则数 / 场景数 / 平均场景数）
- 升维链长度分布（PROMOTED_FROM 追溯）
- 信息增益（embedding / difflib 降级）
- is_converging 收敛判断（无历史 / 收敛 / 过度坍缩 / 空转）
"""

from __future__ import annotations

from pathlib import Path

import pytest

from server.distill_team.promotion.adapters.base import MemoryLayout, RuleEntry
from server.distill_team.promotion.convergence import (
    ConvergenceMetrics,
    ConvergenceSnapshot,
)
from server.distill_team.promotion.graph import GraphRegistry
from server.distill_team.promotion.models import (
    GraphNode,
    GraphRelation,
    GraphRelationType,
    ScenarioEntry,
)
from server.distill_team.promotion.scenarios import ScenarioStore


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def make_layout(tmp_path: Path) -> MemoryLayout:
    return MemoryLayout(
        project_rules_dir=tmp_path / "project_rules",
        global_rules_dir=tmp_path / "global_rules",
        user_profile_path=tmp_path / "profile.md",
        archive_path=tmp_path / "archive.md",
        graph_path=tmp_path / "graph.md",
        scenarios_path=tmp_path / "scenarios.jsonl",
        cross_project_root=tmp_path / "cross",
    )


@pytest.fixture
def graph(make_layout: MemoryLayout) -> GraphRegistry:
    return GraphRegistry(make_layout)


@pytest.fixture
def store(make_layout: MemoryLayout, graph: GraphRegistry) -> ScenarioStore:
    return ScenarioStore(make_layout, graph)


@pytest.fixture
def metrics(graph: GraphRegistry, store: ScenarioStore) -> ConvergenceMetrics:
    return ConvergenceMetrics(graph, store)


def _register_rule(graph: GraphRegistry, rule_id: str) -> None:
    """注册规则节点到图谱。"""
    graph.register_node(GraphNode(
        node_id=rule_id,
        node_type="rule",
        name=rule_id,
        location="",
    ))


def _add_scenario(store: ScenarioStore, rule_id: str, context: str) -> None:
    """添加场景到 store。"""
    store.add_scenario(ScenarioEntry(
        scenario_id=store.get_next_id(),
        rule_id=rule_id,
        trigger_context=context,
        expected_behavior="",
    ))


# ---------------------------------------------------------------------------
# snapshot 基础指标
# ---------------------------------------------------------------------------


class TestSnapshot:
    def test_empty_metrics(self, metrics: ConvergenceMetrics):
        """空图谱 + 空场景集 → 全零快照。"""
        snap = metrics.snapshot()
        assert snap.rule_count == 0
        assert snap.scenario_count == 0
        assert snap.avg_scenarios_per_rule == 0.0
        assert snap.promotion_chain_lengths == {}
        assert snap.converged is None

    def test_rule_count(self, metrics: ConvergenceMetrics, graph: GraphRegistry):
        """注册 3 个规则 → rule_count=3。"""
        for rid in ("R001", "R002", "R003"):
            _register_rule(graph, rid)
        snap = metrics.snapshot()
        assert snap.rule_count == 3

    def test_scenario_count(self, metrics: ConvergenceMetrics, store: ScenarioStore):
        """添加 4 个场景 → scenario_count=4。"""
        _register_rule(metrics._graph, "R001")
        _add_scenario(store, "R001", "case A")
        _add_scenario(store, "R001", "case B")
        _add_scenario(store, "R001", "case C")
        _add_scenario(store, "R001", "case D")
        snap = metrics.snapshot()
        assert snap.scenario_count == 4

    def test_avg_scenarios_per_rule(self, metrics: ConvergenceMetrics, store: ScenarioStore):
        """2 规则 + 5 场景 → avg=2.5。"""
        _register_rule(metrics._graph, "R001")
        _register_rule(metrics._graph, "R002")
        _add_scenario(store, "R001", "case A")
        _add_scenario(store, "R001", "case B")
        _add_scenario(store, "R001", "case C")
        _add_scenario(store, "R002", "case D")
        _add_scenario(store, "R002", "case E")
        snap = metrics.snapshot()
        assert snap.rule_count == 2
        assert snap.scenario_count == 5
        assert snap.avg_scenarios_per_rule == 2.5

    def test_to_dict_serializable(self, metrics: ConvergenceMetrics):
        """to_dict 返回可序列化字典。"""
        snap = metrics.snapshot()
        d = snap.to_dict()
        assert isinstance(d, dict)
        assert "rule_count" in d
        assert "scenario_count" in d
        assert "avg_scenarios_per_rule" in d
        assert "promotion_chain_lengths" in d
        assert "info_gain_available" in d
        assert "converged" in d


# ---------------------------------------------------------------------------
# 升维链长度分布
# ---------------------------------------------------------------------------


class TestPromotionChains:
    def test_no_chains_without_promoted_from(self, metrics: ConvergenceMetrics, graph: GraphRegistry):
        """无 PROMOTED_FROM 关系 → 无链。"""
        for rid in ("R001", "R002"):
            _register_rule(graph, rid)
        snap = metrics.snapshot()
        assert snap.promotion_chain_lengths == {}

    def test_single_chain_length_2(self, metrics: ConvergenceMetrics, graph: GraphRegistry):
        """R001 PROMOTED_FROM E001 → 链长度 2，分布 {2: 1}。"""
        for nid in ("R001", "E001"):
            graph.register_node(GraphNode(
                node_id=nid,
                node_type="rule" if nid.startswith("R") else "experience",
                name=nid,
                location="",
            ))
        graph.add_relation(GraphRelation(
            source_id="R001",
            target_id="E001",
            relation_type=GraphRelationType.PROMOTED_FROM,
        ))
        snap = metrics.snapshot()
        assert snap.promotion_chain_lengths == {2: 1}

    def test_multiple_chains_different_lengths(
        self, metrics: ConvergenceMetrics, graph: GraphRegistry
    ):
        """两条链：R001→E001（长度2）, R002→E002→E003（长度3）。"""
        for nid in ("R001", "R002", "E001", "E002", "E003"):
            graph.register_node(GraphNode(
                node_id=nid,
                node_type="rule" if nid.startswith("R") else "experience",
                name=nid,
                location="",
            ))
        graph.add_relation(GraphRelation(
            source_id="R001",
            target_id="E001",
            relation_type=GraphRelationType.PROMOTED_FROM,
        ))
        graph.add_relation(GraphRelation(
            source_id="R002",
            target_id="E002",
            relation_type=GraphRelationType.PROMOTED_FROM,
        ))
        graph.add_relation(GraphRelation(
            source_id="E002",
            target_id="E003",
            relation_type=GraphRelationType.PROMOTED_FROM,
        ))
        snap = metrics.snapshot()
        assert snap.promotion_chain_lengths == {2: 1, 3: 1}

    def test_compute_promotion_chain_health(
        self, metrics: ConvergenceMetrics, graph: GraphRegistry
    ):
        """compute_promotion_chain_health 返回 {终点: 链节点列表}。"""
        for nid in ("R001", "E001"):
            graph.register_node(GraphNode(
                node_id=nid,
                node_type="rule" if nid.startswith("R") else "experience",
                name=nid,
                location="",
            ))
        graph.add_relation(GraphRelation(
            source_id="R001",
            target_id="E001",
            relation_type=GraphRelationType.PROMOTED_FROM,
        ))
        chains = metrics.compute_promotion_chain_health()
        assert "R001" in chains
        assert chains["R001"] == ["R001", "E001"]


# ---------------------------------------------------------------------------
# 信息增益
# ---------------------------------------------------------------------------


class TestInfoGain:
    def test_no_existing_rules_returns_zero(self, metrics: ConvergenceMetrics):
        """无已有规则 → 返回 0.0（信息增益最大）。"""
        gain = metrics.compute_info_gain("new rule content", [])
        assert gain == 0.0

    def test_difflib_identical_content_high_similarity(
        self, metrics: ConvergenceMetrics
    ):
        """新规则与已有规则内容完全相同 → 相似度接近 1.0（增益低）。"""
        rule = RuleEntry(
            rule_id="R001",
            title="Test Rule",
            content="Always close database session after use",
            file_path=Path("/tmp/R001.md"),
        )
        gain = metrics.compute_info_gain(
            "Test Rule\nAlways close database session after use",
            [rule],
        )
        assert gain > 0.9  # 高度相似 = 低增益

    def test_difflib_unrelated_content_low_similarity(
        self, metrics: ConvergenceMetrics
    ):
        """新规则与已有规则完全不同 → 相似度低（增益高）。"""
        rule = RuleEntry(
            rule_id="R001",
            title="Database",
            content="Always close database session after use connection pool",
            file_path=Path("/tmp/R001.md"),
        )
        gain = metrics.compute_info_gain(
            "Frontend Vue component lifecycle hook onMounted async",
            [rule],
        )
        assert gain < 0.5  # 低相似 = 高增益

    def test_embedding_func_used_when_provided(
        self, metrics: ConvergenceMetrics
    ):
        """提供 embedding_func 时使用余弦相似度。"""
        # 模拟 embedding：相同文本 → 相同向量（sim=1.0）
        def mock_embed(text: str) -> list[float]:
            return [1.0, 0.0, 0.0]

        rule = RuleEntry(
            rule_id="R001",
            title="Test",
            content="some content",
            file_path=Path("/tmp/R001.md"),
        )
        gain = metrics.compute_info_gain(
            "different content",
            [rule],
            embedding_func=mock_embed,
        )
        # 相同向量 → 余弦相似度 = 1.0
        assert gain == 1.0

    def test_embedding_returns_max_similarity(
        self, metrics: ConvergenceMetrics
    ):
        """多个已有规则时，返回最大相似度。"""
        def mock_embed(text: str) -> list[float]:
            # 根据文本内容返回不同向量
            if "database" in text.lower():
                return [1.0, 0.0, 0.0]
            if "frontend" in text.lower():
                return [0.0, 1.0, 0.0]
            return [0.0, 0.0, 1.0]

        rules = [
            RuleEntry(
                rule_id="R001",
                title="Database Rule",
                content="database session management",
                file_path=Path("/tmp/R001.md"),
            ),
            RuleEntry(
                rule_id="R002",
                title="Frontend Rule",
                content="frontend Vue component",
                file_path=Path("/tmp/R002.md"),
            ),
        ]
        # 新规则含 "database" → 与 R001 向量相同（sim=1.0），与 R002 正交（sim=0.0）
        gain = metrics.compute_info_gain(
            "database connection",
            rules,
            embedding_func=mock_embed,
        )
        assert gain == 1.0  # 最大相似度

    def test_empty_vectors_return_zero(
        self, metrics: ConvergenceMetrics
    ):
        """embedding 返回空向量 → 相似度 0.0。"""
        def empty_embed(text: str) -> list[float]:
            return []

        rule = RuleEntry(
            rule_id="R001",
            title="Test",
            content="some content",
            file_path=Path("/tmp/R001.md"),
        )
        gain = metrics.compute_info_gain(
            "new content",
            [rule],
            embedding_func=empty_embed,
        )
        assert gain == 0.0


# ---------------------------------------------------------------------------
# is_converging 收敛判断
# ---------------------------------------------------------------------------


class TestIsConverging:
    def test_no_previous_returns_none(self):
        """无历史快照 → None（无法判断）。"""
        current = ConvergenceSnapshot(rule_count=5, scenario_count=10)
        assert ConvergenceMetrics.is_converging(current, None) is None

    def test_stable_converging(self):
        """规则数和场景数都稳定 → True。"""
        previous = ConvergenceSnapshot(rule_count=5, scenario_count=10)
        current = ConvergenceSnapshot(rule_count=5, scenario_count=10)
        assert ConvergenceMetrics.is_converging(current, previous) is True

    def test_growing_converging(self):
        """规则数和场景数都上升 → True。"""
        previous = ConvergenceSnapshot(rule_count=5, scenario_count=10)
        current = ConvergenceSnapshot(rule_count=6, scenario_count=12)
        assert ConvergenceMetrics.is_converging(current, previous) is True

    def test_rule_explosion_no_scenario_growth_diverging(self):
        """规则数增长但场景数不变 → False（空转循环）。"""
        previous = ConvergenceSnapshot(rule_count=5, scenario_count=10)
        current = ConvergenceSnapshot(rule_count=15, scenario_count=10)
        assert ConvergenceMetrics.is_converging(current, previous) is False

    def test_over_collapse_diverging(self):
        """规则数和场景数都下降 → False（过度坍缩）。"""
        previous = ConvergenceSnapshot(rule_count=10, scenario_count=20)
        current = ConvergenceSnapshot(rule_count=5, scenario_count=10)
        assert ConvergenceMetrics.is_converging(current, previous) is False

    def test_rule_decline_scenario_growth_converging(self):
        """规则数下降但场景数上升 → True（规则合并为更高维，场景积累）。"""
        previous = ConvergenceSnapshot(rule_count=10, scenario_count=20)
        current = ConvergenceSnapshot(rule_count=8, scenario_count=25)
        assert ConvergenceMetrics.is_converging(current, previous) is True

    def test_rule_growth_scenario_decline_converging(self):
        """规则数上升但场景数下降 → True（按 is_converging 当前实现：
        rule_trend>0 and scenario_trend==0 才算空转；scenario_trend<0 不算）。

        注：当前实现只在 scenario 完全不变时判定空转，scenario 下降不算空转。
        """
        previous = ConvergenceSnapshot(rule_count=5, scenario_count=10)
        current = ConvergenceSnapshot(rule_count=8, scenario_count=8)
        # rule_trend=+3, scenario_trend=-2 → 不触发空转条件，也不触发坍缩条件 → True
        assert ConvergenceMetrics.is_converging(current, previous) is True
