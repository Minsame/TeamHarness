"""场景测试集管理模块。

实现"高维规则必须通过子规则场景测试"的回测地基：
- 场景持久积累：随子规则持久存储在 scenarios.jsonl，不随提炼轮次丢失
- 子规则场景继承：通过 GraphRegistry 的 COVERS 关系追溯合并链，聚合所有子规则场景
- 查询时聚合：不复制场景数据，通过图谱关系在查询时动态聚合（子规则更新自动反映）

文件格式：JSONL（每行一个场景条目），UTF-8 无 BOM，append-only。
"""

from __future__ import annotations

import json
from collections import deque
from datetime import datetime

from server.distill_team.promotion.adapters.base import MemoryLayout
from server.distill_team.promotion.graph import GraphRegistry
from server.distill_team.promotion.models import (
    GraphRelationType,
    ScenarioEntry,
    ScenarioSource,
)


class ScenarioStore:
    """场景测试集管理器。

    管理 scenarios.jsonl 文件，提供场景的增删查 + 子规则场景继承。

    用法：
        store = ScenarioStore(layout, graph)
        store.add_scenario(ScenarioEntry(
            scenario_id=store.get_next_id(),
            rule_id="R041",
            trigger_context="用户用自身 Key 传入 owner=user_b 检索他人资产",
            expected_behavior="返回 403，禁止跨用户访问",
        ))
        # 获取 R041 的所有场景（含子规则继承）
        all_scenarios = store.get_all_scenarios("R041")
    """

    def __init__(
        self,
        layout: MemoryLayout,
        graph: GraphRegistry | None = None,
    ) -> None:
        self._layout = layout
        self._graph = graph

    # ------------------------------------------------------------------
    # 文件读写
    # ------------------------------------------------------------------

    def _read_all(self) -> list[ScenarioEntry]:
        """读取所有场景条目。文件不存在返回空列表。"""
        path = self._layout.scenarios_path
        if not path.is_file():
            return []
        entries: list[ScenarioEntry] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
                entries.append(ScenarioEntry.from_dict(data))
            except (json.JSONDecodeError, KeyError):
                continue
        return entries

    def _write_all(self, entries: list[ScenarioEntry]) -> None:
        """覆写所有场景条目。UTF-8 无 BOM。"""
        path = self._layout.scenarios_path
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            json.dumps(entry.to_dict(), ensure_ascii=False)
            for entry in entries
        ]
        path.write_text("\n".join(lines) + "\n" if lines else "", encoding="utf-8")

    def _append(self, entry: ScenarioEntry) -> None:
        """追加单条场景。UTF-8 无 BOM。"""
        path = self._layout.scenarios_path
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(entry.to_dict(), ensure_ascii=False)
        with path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    # ------------------------------------------------------------------
    # 场景管理
    # ------------------------------------------------------------------

    def add_scenario(self, entry: ScenarioEntry) -> None:
        """添加场景条目（append-only）。"""
        if entry.created_at is None:
            entry.created_at = datetime.now()
        self._append(entry)

    def get_scenarios(self, rule_id: str) -> list[ScenarioEntry]:
        """获取规则的直接场景（不含继承）。"""
        return [e for e in self._read_all() if e.rule_id == rule_id]

    def list_all_scenarios(self) -> list[ScenarioEntry]:
        """列出所有场景条目（直接场景，不含继承）。

        供收敛性看板等外部消费者调用，避免依赖私有 _read_all。
        """
        return self._read_all()

    def remove_scenarios(self, rule_id: str) -> int:
        """删除规则的所有直接场景（不含继承），返回删除数。"""
        entries = self._read_all()
        kept = [e for e in entries if e.rule_id != rule_id]
        removed = len(entries) - len(kept)
        if removed > 0:
            self._write_all(kept)
        return removed

    def get_next_id(self) -> str:
        """生成下一个场景 ID（S0001, S0002, ...）。"""
        entries = self._read_all()
        max_num = 0
        for e in entries:
            sid = e.scenario_id
            if sid.startswith("S"):
                try:
                    num = int(sid[1:])
                    max_num = max(max_num, num)
                except ValueError:
                    continue
        return f"S{max_num + 1:04d}"

    # ------------------------------------------------------------------
    # 子规则场景继承
    # ------------------------------------------------------------------

    def _collect_child_rules(self, rule_id: str) -> set[str]:
        """通过图谱 COVERS 关系追溯所有子规则（BFS）。

        高维规则 R COVERS r1, r2 表示 R 从 r1, r2 合并/升维而来。
        递归追溯：r1 本身也可能从更低维规则升维，继续沿 COVERS 边遍历。

        Returns:
            所有子规则 ID 的集合（不含 rule_id 自身）
        """
        if self._graph is None:
            return set()

        visited: set[str] = set()
        queue: deque[str] = deque([rule_id])
        children: set[str] = set()

        while queue:
            current = queue.popleft()
            if current in visited:
                continue
            visited.add(current)
            relations = self._graph.get_relations(current)
            for r in relations:
                if (
                    r.relation_type == GraphRelationType.COVERS
                    and r.source_id == current
                ):
                    child = r.target_id
                    if child not in visited:
                        children.add(child)
                        queue.append(child)

        children.discard(rule_id)
        return children

    def get_all_scenarios(self, rule_id: str) -> list[ScenarioEntry]:
        """获取规则的所有场景（含子规则继承）。

        通过图谱 COVERS 关系追溯合并链，聚合所有子规则的场景。
        继承的场景标记 source_rule_id 指向原始规则。

        这是高维回测的数据源——高维规则必须在所有子规则场景下成立。
        """
        # 直接场景
        direct = self.get_scenarios(rule_id)

        # 继承场景
        child_rules = self._collect_child_rules(rule_id)
        inherited: list[ScenarioEntry] = []
        for child_id in child_rules:
            for entry in self.get_scenarios(child_id):
                # 标记继承来源，保留子规则场景的 origin（血统标记）
                inherited.append(ScenarioEntry(
                    scenario_id=entry.scenario_id,
                    rule_id=rule_id,
                    trigger_context=entry.trigger_context,
                    expected_behavior=entry.expected_behavior,
                    source_type=ScenarioSource.INHERITED,
                    source_rule_id=child_id,
                    origin=entry.origin,
                    created_at=entry.created_at,
                ))

        return direct + inherited

    def scenario_count(self, rule_id: str) -> int:
        """获取规则的场景总数（含继承）。"""
        return len(self.get_all_scenarios(rule_id))

    def get_independent_scenarios(self, rule_id: str) -> list[ScenarioEntry]:
        """获取规则的独立场景（排除回流副本）。

        回流副本（origin=center）是中心产出被子机采纳后的副本，
        不构成"跨成员独立出现"的证据，聚类时应排除。

        这是斩断回流循环的核心：中心规则 R 被子机 A 采纳后，
        R 在 A 的场景集中标记 origin=center。下次聚类时，
        R（来自 A）不会被当作独立证据，避免"跨成员重复出现"的误判。
        """
        all_scenarios = self.get_all_scenarios(rule_id)
        return [s for s in all_scenarios if s.origin != "center"]

    # ------------------------------------------------------------------
    # 批量操作
    # ------------------------------------------------------------------

    def add_scenarios_from_cases(
        self,
        rule_id: str,
        cases: list[str],
        source_type: str = ScenarioSource.ERROR_CASE,
        origin: str = "member",
    ) -> int:
        """从案例文本列表批量添加场景。

        每条案例的 trigger_context 为文本本身，expected_behavior 为空
        （由调用方后续补充，或由 LLM 回测时推断）。

        Args:
            origin: 场景血统标记。center 表示中心产出的回流副本，
                    聚类时不作为独立证据。默认 member。

        Returns:
            添加的场景数
        """
        count = 0
        for case_text in cases:
            if not case_text.strip():
                continue
            sid = self.get_next_id()
            self.add_scenario(ScenarioEntry(
                scenario_id=sid,
                rule_id=rule_id,
                trigger_context=case_text,
                expected_behavior="",
                source_type=source_type,
                origin=origin,
            ))
            count += 1
        return count


__all__ = ["ScenarioStore"]
