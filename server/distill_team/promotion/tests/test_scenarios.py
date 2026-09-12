"""ScenarioStore 测试。

覆盖：增删查 + 子规则场景继承（COVERS 关系追溯）+ 边界情况。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from server.distill_team.promotion.adapters.base import MemoryLayout
from server.distill_team.promotion.graph import GraphRegistry
from server.distill_team.promotion.models import (
    GraphNode,
    GraphRelation,
    GraphRelationType,
    ScenarioEntry,
    ScenarioSource,
)
from server.distill_team.promotion.scenarios import ScenarioStore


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
def store(make_layout: MemoryLayout) -> ScenarioStore:
    return ScenarioStore(make_layout, GraphRegistry(make_layout))


# ---------------------------------------------------------------------------
# 增删查
# ---------------------------------------------------------------------------


class TestAddGetRemove:
    def test_add_and_get_scenario(self, store: ScenarioStore):
        sid = store.get_next_id()
        entry = ScenarioEntry(
            scenario_id=sid,
            rule_id="R001",
            trigger_context="用户用自身 Key 传入 owner=user_b 检索他人资产",
            expected_behavior="返回 403",
        )
        store.add_scenario(entry)

        result = store.get_scenarios("R001")
        assert len(result) == 1
        assert result[0].scenario_id == sid
        assert result[0].trigger_context == "用户用自身 Key 传入 owner=user_b 检索他人资产"
        assert result[0].expected_behavior == "返回 403"
        assert result[0].source_type == ScenarioSource.ERROR_CASE

    def test_get_scenarios_empty(self, store: ScenarioStore):
        assert store.get_scenarios("R999") == []

    def test_get_scenarios_unrelated_rule(self, store: ScenarioStore):
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R001",
            trigger_context="case A",
            expected_behavior="",
        ))
        assert store.get_scenarios("R002") == []

    def test_remove_scenarios(self, store: ScenarioStore):
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R001",
            trigger_context="case A",
            expected_behavior="",
        ))
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R002",
            trigger_context="case B",
            expected_behavior="",
        ))

        removed = store.remove_scenarios("R001")
        assert removed == 1
        assert store.get_scenarios("R001") == []
        assert len(store.get_scenarios("R002")) == 1

    def test_remove_nonexistent_returns_zero(self, store: ScenarioStore):
        assert store.remove_scenarios("R999") == 0


# ---------------------------------------------------------------------------
# ID 生成
# ---------------------------------------------------------------------------


class TestNextId:
    def test_first_id(self, store: ScenarioStore):
        assert store.get_next_id() == "S0001"

    def test_incremental_id(self, store: ScenarioStore):
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R001",
            trigger_context="case A",
            expected_behavior="",
        ))
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R001",
            trigger_context="case B",
            expected_behavior="",
        ))
        assert store.get_next_id() == "S0003"

    def test_id_after_removal(self, store: ScenarioStore):
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R001",
            trigger_context="case A",
            expected_behavior="",
        ))
        store.remove_scenarios("R001")
        # 删除后覆写文件，ID 从文件内容扫描，回退到 S0001（可复用）
        assert store.get_next_id() == "S0001"


# ---------------------------------------------------------------------------
# 子规则场景继承
# ---------------------------------------------------------------------------


class TestScenarioInheritance:
    def test_no_inheritance_without_graph(self, make_layout: MemoryLayout):
        """无 GraphRegistry 时，get_all_scenarios 等于 get_scenarios。"""
        store = ScenarioStore(make_layout, graph=None)
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R001",
            trigger_context="case A",
            expected_behavior="",
        ))
        all_scenarios = store.get_all_scenarios("R001")
        assert len(all_scenarios) == 1
        assert all_scenarios[0].source_type == ScenarioSource.ERROR_CASE

    def test_no_inheritance_without_covers_relation(self, store: ScenarioStore):
        """无 COVERS 关系时，get_all_scenarios 等于 get_scenarios。"""
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R001",
            trigger_context="case A",
            expected_behavior="",
        ))
        all_scenarios = store.get_all_scenarios("R001")
        assert len(all_scenarios) == 1

    def test_inherit_scenarios_from_child(self, store: ScenarioStore, make_layout: MemoryLayout):
        """高维规则 R001 COVERS r1, r2 → 继承 r1, r2 的场景。"""
        graph = store._graph
        # 注册图谱节点
        for nid in ("R001", "r1", "r2"):
            graph.register_node(GraphNode(
                node_id=nid,
                node_type="rule",
                name=nid,
                location="",
            ))
        # 添加 COVERS 关系：R001 覆盖 r1, r2
        graph.add_relation(GraphRelation(
            source_id="R001",
            target_id="r1",
            relation_type=GraphRelationType.COVERS,
        ))
        graph.add_relation(GraphRelation(
            source_id="R001",
            target_id="r2",
            relation_type=GraphRelationType.COVERS,
        ))

        # r1 有 2 个场景，r2 有 1 个场景，R001 有 1 个直接场景
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="r1",
            trigger_context="r1 场景 A",
            expected_behavior="行为 A",
        ))
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="r1",
            trigger_context="r1 场景 B",
            expected_behavior="行为 B",
        ))
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="r2",
            trigger_context="r2 场景 A",
            expected_behavior="行为 C",
        ))
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R001",
            trigger_context="R001 直接场景",
            expected_behavior="行为 D",
        ))

        all_scenarios = store.get_all_scenarios("R001")
        # 1 直接 + 2(r1) + 1(r2) = 4
        assert len(all_scenarios) == 4

        # 直接场景
        direct = [s for s in all_scenarios if s.source_type != ScenarioSource.INHERITED]
        assert len(direct) == 1
        assert direct[0].trigger_context == "R001 直接场景"

        # 继承场景
        inherited = [s for s in all_scenarios if s.source_type == ScenarioSource.INHERITED]
        assert len(inherited) == 3
        source_rules = {s.source_rule_id for s in inherited}
        assert source_rules == {"r1", "r2"}

    def test_multi_hop_inheritance(self, store: ScenarioStore):
        """多跳继承：R001 COVERS r1, r1 COVERS r2 → R001 继承 r1 + r2 的场景。"""
        graph = store._graph
        for nid in ("R001", "r1", "r2"):
            graph.register_node(GraphNode(
                node_id=nid,
                node_type="rule",
                name=nid,
                location="",
            ))
        graph.add_relation(GraphRelation(
            source_id="R001",
            target_id="r1",
            relation_type=GraphRelationType.COVERS,
        ))
        graph.add_relation(GraphRelation(
            source_id="r1",
            target_id="r2",
            relation_type=GraphRelationType.COVERS,
        ))

        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="r1",
            trigger_context="r1 场景",
            expected_behavior="",
        ))
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="r2",
            trigger_context="r2 场景",
            expected_behavior="",
        ))

        all_scenarios = store.get_all_scenarios("R001")
        # 0 直接 + 1(r1) + 1(r2) = 2
        assert len(all_scenarios) == 2

    def test_no_circular_inheritance(self, store: ScenarioStore):
        """循环 COVERS 关系不导致无限循环。"""
        graph = store._graph
        for nid in ("R001", "r1"):
            graph.register_node(GraphNode(
                node_id=nid,
                node_type="rule",
                name=nid,
                location="",
            ))
        # 注意：COVERS 不做环检测（只有 DEPENDS_ON 做），所以可以添加
        graph.add_relation(GraphRelation(
            source_id="R001",
            target_id="r1",
            relation_type=GraphRelationType.COVERS,
        ))
        # 手动添加反向 COVERS（绕过环检测）
        graph.add_relation(GraphRelation(
            source_id="r1",
            target_id="R001",
            relation_type=GraphRelationType.COVERS,
            note="测试用反向关系",
        ))

        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R001",
            trigger_context="R001 场景",
            expected_behavior="",
        ))
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="r1",
            trigger_context="r1 场景",
            expected_behavior="",
        ))

        # 不应无限循环
        all_scenarios = store.get_all_scenarios("R001")
        # R001 直接 1 + r1 继承 1 + （r1 COVERS R001 → 但 R001 已访问，跳过）
        assert len(all_scenarios) == 2


# ---------------------------------------------------------------------------
# 批量操作
# ---------------------------------------------------------------------------


class TestBatchOperations:
    def test_add_scenarios_from_cases(self, store: ScenarioStore):
        cases = ["案例 A", "案例 B", "案例 C"]
        count = store.add_scenarios_from_cases("R001", cases)
        assert count == 3
        assert len(store.get_scenarios("R001")) == 3

    def test_add_scenarios_skip_empty(self, store: ScenarioStore):
        cases = ["案例 A", "", "  ", "案例 B"]
        count = store.add_scenarios_from_cases("R001", cases)
        assert count == 2

    def test_add_scenarios_empty_list(self, store: ScenarioStore):
        assert store.add_scenarios_from_cases("R001", []) == 0


# ---------------------------------------------------------------------------
# 文件持久化
# ---------------------------------------------------------------------------


class TestPersistence:
    def test_reload_from_file(self, make_layout: MemoryLayout):
        """重新加载场景文件后数据持久。"""
        store1 = ScenarioStore(make_layout, GraphRegistry(make_layout))
        store1.add_scenario(ScenarioEntry(
            scenario_id=store1.get_next_id(),
            rule_id="R001",
            trigger_context="持久化测试",
            expected_behavior="",
        ))

        # 重新加载
        store2 = ScenarioStore(make_layout, GraphRegistry(make_layout))
        result = store2.get_scenarios("R001")
        assert len(result) == 1
        assert result[0].trigger_context == "持久化测试"

    def test_empty_file_not_exists(self, store: ScenarioStore):
        """文件不存在时返回空列表，不抛异常。"""
        assert store.get_scenarios("R001") == []
        assert store.get_next_id() == "S0001"


# ---------------------------------------------------------------------------
# 场景计数
# ---------------------------------------------------------------------------


class TestScenarioCount:
    def test_count_direct_only(self, store: ScenarioStore):
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R001",
            trigger_context="case A",
            expected_behavior="",
        ))
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R001",
            trigger_context="case B",
            expected_behavior="",
        ))
        assert store.scenario_count("R001") == 2

    def test_count_with_inheritance(self, store: ScenarioStore):
        graph = store._graph
        for nid in ("R001", "r1"):
            graph.register_node(GraphNode(
                node_id=nid,
                node_type="rule",
                name=nid,
                location="",
            ))
        graph.add_relation(GraphRelation(
            source_id="R001",
            target_id="r1",
            relation_type=GraphRelationType.COVERS,
        ))

        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R001",
            trigger_context="R001 场景",
            expected_behavior="",
        ))
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="r1",
            trigger_context="r1 场景",
            expected_behavior="",
        ))

        # 1 直接 + 1 继承 = 2
        assert store.scenario_count("R001") == 2


# ---------------------------------------------------------------------------
# 阶段3：血统标记 + 回流识别
# ---------------------------------------------------------------------------


class TestOriginAndReplayDetection:
    """血统标记 origin + 回流识别 get_independent_scenarios。"""

    def test_default_origin_member(self, store: ScenarioStore):
        """默认 origin=member。"""
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R001",
            trigger_context="case A",
            expected_behavior="",
        ))
        result = store.get_scenarios("R001")
        assert len(result) == 1
        assert result[0].origin == "member"

    def test_center_origin_excluded_from_independent(self, store: ScenarioStore):
        """origin=center 的场景被 get_independent_scenarios 排除。"""
        # member 场景
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R001",
            trigger_context="member 场景",
            expected_behavior="",
            origin="member",
        ))
        # center 场景（回流副本）
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R001",
            trigger_context="center 回流场景",
            expected_behavior="",
            origin="center",
        ))

        # get_all_scenarios 含全部
        all_scenarios = store.get_all_scenarios("R001")
        assert len(all_scenarios) == 2

        # get_independent_scenarios 排除 center
        independent = store.get_independent_scenarios("R001")
        assert len(independent) == 1
        assert independent[0].origin == "member"

    def test_center_origin_in_all_scenarios(self, store: ScenarioStore):
        """origin=center 的场景仍在 get_all_scenarios 中（回测需要）。"""
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R001",
            trigger_context="center 场景",
            expected_behavior="",
            origin="center",
        ))
        all_scenarios = store.get_all_scenarios("R001")
        assert len(all_scenarios) == 1
        assert all_scenarios[0].origin == "center"

    def test_inherited_origin_preserved(self, store: ScenarioStore):
        """继承场景保留子规则场景的 origin。"""
        graph = store._graph
        for nid in ("R001", "r1"):
            graph.register_node(GraphNode(
                node_id=nid, node_type="rule", name=nid, location="",
            ))
        graph.add_relation(GraphRelation(
            source_id="R001", target_id="r1",
            relation_type=GraphRelationType.COVERS,
        ))

        # r1 有 center origin 场景
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="r1",
            trigger_context="center 产出场景",
            expected_behavior="",
            origin="center",
        ))

        all_scenarios = store.get_all_scenarios("R001")
        # 继承场景保留 origin=center
        assert len(all_scenarios) == 1
        assert all_scenarios[0].origin == "center"
        assert all_scenarios[0].source_type == ScenarioSource.INHERITED

        # get_independent_scenarios 排除 center 继承场景
        independent = store.get_independent_scenarios("R001")
        assert len(independent) == 0

    def test_add_scenarios_with_center_origin(self, store: ScenarioStore):
        """add_scenarios_from_cases 可以设 origin=center。"""
        store.add_scenarios_from_cases(
            "R001", ["回流场景 A", "回流场景 B"],
            origin="center",
        )
        scenarios = store.get_scenarios("R001")
        assert len(scenarios) == 2
        assert all(s.origin == "center" for s in scenarios)

    def test_mixed_origins_independent_only_member(self, store: ScenarioStore):
        """混合 origin 时，independent 只含 member。"""
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R001",
            trigger_context="member 场景 1",
            expected_behavior="",
        ))
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R001",
            trigger_context="member 场景 2",
            expected_behavior="",
        ))
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R001",
            trigger_context="center 回流场景",
            expected_behavior="",
            origin="center",
        ))

        independent = store.get_independent_scenarios("R001")
        assert len(independent) == 2
        assert all(s.origin == "member" for s in independent)
