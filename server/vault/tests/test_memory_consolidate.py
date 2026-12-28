"""M10 夜间记忆整理与画像推演测试。

覆盖：
1. 无观察 / 无模型确定性去重 / 预演不落盘；
2. 高置信新建、相似去重更新、已确认档案不降级；
3. 冲突替代：旧条目 deprecated + valid_to + superseded_by，新条目 supersedes；
4. 低置信、缺 statement / evidence、非法分类 / 动作、非法 target 转待确认；
5. relate 关系边、概念节点创建与规则正文不被修改；
6. 部分关系失败时观察仍进 needs_review（保守优先）；
7. 模型异常 / schema 不通过不消费观察；
8. 未覆盖观察转待确认、审计文件、幂等重复运行。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from server.vault import memory, memory_consolidate, memory_graph


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


class _FakeLLM:
    def __init__(self, payload: Any = None, *, error: Exception | None = None) -> None:
        self.payload = payload
        self.error = error
        self.calls = 0
        self.messages: list[list[dict[str, str]]] = []

    def chat(self, messages, *, schema=None, **kwargs):  # noqa: ANN001
        self.calls += 1
        self.messages.append(messages)
        if self.error is not None:
            raise self.error
        return {
            "content": json.dumps(self.payload, ensure_ascii=False),
            "usage": {"total_tokens": 1},
            "model": "fake",
        }


def _item(**overrides: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "action": "create",
        "category": "preference",
        "title": "测试条目",
        "statement": "测试陈述",
        "confidence": 0.9,
        "evidence": [],
        "reason": "测试",
    }
    item.update(overrides)
    return item


def _rules_unchanged(root: Path) -> None:
    _write(root / "projects" / "demo" / "rules" / "R001.md", RULE_TEXT)


RULE_TEXT = (
    "---\n"
    "title: 回归规则\n"
    "tags: [发布]\n"
    "---\n"
    "发布前必须跑一遍全量回归\n"
)


def test_consolidate_empty_returns_without_audit(vault_root: Path) -> None:
    report = memory_consolidate.consolidate_memories(vault_root, llm=None)
    assert report["ok"] is True
    assert report["status"] == "empty"
    assert report["observations"] == 0
    assert report["message"]
    audit = vault_root / memory_consolidate.CONSOLIDATE_DIR_RELPATH
    assert not audit.exists()


def test_consolidate_no_llm_deterministic_dedupe_and_dry_run(vault_root: Path) -> None:
    _write(vault_root / "projects" / "demo" / "rules" / "R001.md", RULE_TEXT)
    existing, _, _ = memory.add_memory(
        vault_root,
        "汇报时先给结论",
        title="汇报偏好",
        evidence=["OBS-OLD"],
    )
    matched = memory_graph.add_observation(
        vault_root, "汇报时先给结论", category="preference"
    )
    unmatched = memory_graph.add_observation(
        vault_root, "用户可能偏好深色主题", category="preference"
    )

    dry = memory_consolidate.consolidate_memories(vault_root, llm=None, write=False)
    assert dry["status"] == "skipped"
    assert dry["needs_llm"] == [unmatched["id"]]
    assert dry["planned"] == [
        {
            "action": "update",
            "target_id": existing.asset_id,
            "evidence": [matched["id"]],
        }
    ]
    assert dry["updated"] == []
    assert (vault_root / memory_consolidate.CONSOLIDATE_DIR_RELPATH).exists() is False
    assert memory_graph.list_observations(vault_root, include_expired=True)
    assert memory.list_memories(vault_root)[0].evidence == ["OBS-OLD"]
    assert (vault_root / "projects" / "demo" / "rules" / "R001.md").read_text(
        encoding="utf-8"
    ) == RULE_TEXT

    result = memory_consolidate.consolidate_memories(vault_root, llm=None, write=True)
    assert result["status"] == "skipped"
    assert result["updated"] == [existing.asset_id]
    assert result["needs_llm"] == [unmatched["id"]]
    updated = memory.list_memories(vault_root)[0]
    assert updated.evidence == ["OBS-OLD", matched["id"]]
    assert updated.status == "confirmed"

    consolidated = memory_graph.list_observations(
        vault_root, status="consolidated", include_expired=True
    )
    assert [item["id"] for item in consolidated] == [matched["id"]]
    remaining = memory_graph.list_observations(vault_root)
    assert [item["id"] for item in remaining] == [unmatched["id"]]
    assert remaining[0]["status"] == "pending"  # 没模型不标 needs_review
    # 确定性更新后图谱同步刷新，不留下 stale 状态
    assert memory_graph.graph_status(vault_root)["stale"] is False
    hit = memory_graph.search_memory(vault_root, "汇报")["hits"][0]
    assert hit["asset_id"] == existing.asset_id
    assert matched["id"] in hit["evidence"]

    audit_dir = vault_root / memory_consolidate.CONSOLIDATE_DIR_RELPATH
    last = json.loads((audit_dir / "last.json").read_text(encoding="utf-8"))
    pending = json.loads((audit_dir / "pending.json").read_text(encoding="utf-8"))
    assert last["status"] == "skipped"
    assert last["needs_llm"] == [unmatched["id"]]
    assert pending["items"] == []

    # 同状态再跑一次：已合并观察不再重复处理
    again = memory_consolidate.consolidate_memories(vault_root, llm=None, write=True)
    assert again["status"] == "skipped"
    assert again["updated"] == []
    assert memory.list_memories(vault_root)[0].evidence == ["OBS-OLD", matched["id"]]


def test_consolidate_create_similar_update_and_confirmed_not_downgraded(
    vault_root: Path,
) -> None:
    confirmed, _, _ = memory.add_memory(
        vault_root,
        "用户固定使用深色主题",
        title="主题偏好",
        category="preference",
        status="confirmed",
        evidence=["OBS-OLD"],
    )
    obs1 = memory_graph.add_observation(
        vault_root,
        "用户偏好简洁的中文汇报",
        category="preference",
        scope=["coding"],
    )
    obs2 = memory_graph.add_observation(
        vault_root,
        "用户偏好简洁的中文汇报。",
        category="preference",
        scope=["writing"],
    )
    obs3 = memory_graph.add_observation(
        vault_root,
        "用户也常用深色主题",
        category="preference",
    )
    payload = {
        "items": [
            _item(
                title="汇报简洁",
                statement="用户偏好简洁的中文汇报",
                category="preference",
                confidence=0.86,
                scope=["coding"],
                tags=["沟通"],
                aliases=["简洁汇报"],
                evidence=[obs1["id"]],
                reason="稳定偏好",
            ),
            _item(
                title="汇报简洁",
                statement="用户偏好简洁的中文汇报。",
                category="preference",
                confidence=0.92,
                scope=["writing"],
                evidence=[obs2["id"]],
                reason="同义补充",
            ),
            _item(
                title="深色主题",
                statement="用户固定使用深色主题",
                category="preference",
                confidence=0.8,
                scope=["coding"],
                evidence=[obs3["id"]],
                reason="已有档案补充",
            ),
        ]
    }
    llm = _FakeLLM(payload)
    report = memory_consolidate.consolidate_memories(vault_root, llm=llm, write=True)

    assert report["ok"] is True
    assert llm.calls == 1
    # 提示词里同时带了已有档案目录和观察
    prompt_text = llm.messages[0][1]["content"]
    assert "用户固定使用深色主题" in prompt_text
    assert obs1["id"] in prompt_text and obs2["id"] in prompt_text

    assert len(report["created"]) == 1
    new_id = report["created"][0]
    assert new_id.startswith("M")
    assert confirmed.asset_id in report["updated"]
    assert new_id in report["updated"]

    items = {item.asset_id: item for item in memory.list_memories(vault_root)}
    created = items[new_id]
    assert created.status == "inferred"
    assert created.confidence == 0.92
    assert created.category == "preference"
    assert created.scope == ["coding", "writing"]
    assert created.tags == ["沟通"]
    assert created.aliases == ["简洁汇报"]
    assert created.evidence == [obs1["id"], obs2["id"]]
    assert created.source == "nightly-consolidate"
    assert created.valid_from == memory_consolidate.datetime.now().strftime("%Y-%m-%d")

    # 已确认的人工档案只补证据与置信度，不被降级成 inferred
    kept = items[confirmed.asset_id]
    assert kept.status == "confirmed"
    assert kept.confidence == 0.8
    assert kept.scope == ["coding"]
    assert kept.evidence == ["OBS-OLD", obs3["id"]]

    statuses = {
        item["id"]: item
        for item in memory_graph.list_observations(
            vault_root, status="consolidated", include_expired=True
        )
    }
    assert set(statuses) == {obs1["id"], obs2["id"], obs3["id"]}
    assert statuses[obs1["id"]]["result_ids"] == [new_id]
    assert statuses[obs2["id"]]["result_ids"] == [new_id]
    assert statuses[obs3["id"]]["result_ids"] == [confirmed.asset_id]

    graph = memory_graph.search_memory(vault_root, "简洁的中文汇报")
    assert graph["hits"][0]["asset_id"] == new_id
    assert memory_graph.graph_status(vault_root)["ok"] is True

    # 再跑一次没有 pending：不调模型、不重复建条目
    again_llm = _FakeLLM({"items": []})
    again = memory_consolidate.consolidate_memories(vault_root, llm=again_llm)
    assert again["status"] == "empty"
    assert again_llm.calls == 0
    assert len(memory.list_memories(vault_root)) == 2


def test_consolidate_supersede_marks_old_deprecated_and_links_new(
    vault_root: Path,
) -> None:
    old, _, _ = memory.add_memory(
        vault_root,
        "用户主要使用 Python 开发",
        title="主力语言",
        category="profile",
        status="confirmed",
        evidence=["OBS-OLD"],
    )
    obs = memory_graph.add_observation(
        vault_root,
        "用户现在主要使用 Go，不再以 Python 为主",
        category="profile",
        occurred_at="2026-06-02T09:00:00",
    )
    llm = _FakeLLM(
        {
            "items": [
                _item(
                    action="supersede",
                    target_id=old.asset_id,
                    category="profile",
                    title="主力语言",
                    statement="用户现在主要使用 Go 开发",
                    confidence=0.9,
                    scope=["coding"],
                    evidence=[obs["id"]],
                    reason="技术栈变更",
                )
            ]
        }
    )
    now = memory_consolidate.datetime(2026, 6, 3, 3, 0, 0)
    report = memory_consolidate.consolidate_memories(
        vault_root, llm=llm, write=True, now=now
    )

    assert report["ok"] is True
    assert len(report["created"]) == 1
    new_id = report["created"][0]
    assert report["superseded"] == [
        {"old": old.asset_id, "new": new_id, "valid_to": "2026-06-03"}
    ]

    items = {item.asset_id: item for item in memory.list_memories(vault_root)}
    assert items[old.asset_id].status == "deprecated"
    assert items[old.asset_id].valid_to == "2026-06-03"
    assert items[old.asset_id].superseded_by == new_id
    new = items[new_id]
    assert new.status == "inferred"
    assert new.supersedes == [old.asset_id]
    assert new.valid_from == "2026-06-03"
    assert new.body == "用户现在主要使用 Go 开发"

    # 默认检索/画像只看当前有效事实；时间线仍保留旧条目
    current = memory_graph.search_memory(vault_root, "Python")
    assert old.asset_id not in {hit["asset_id"] for hit in current["hits"]}
    profile_hits = memory_graph.profile_view(vault_root)
    assert old.asset_id not in {item["asset_id"] for item in profile_hits["items"]}
    assert new_id in {item["asset_id"] for item in profile_hits["items"]}
    history = memory_graph.timeline(vault_root, old.asset_id)
    node_event = next(event for event in history["events"] if event["type"] == "node")
    assert node_event["status"] == "deprecated"
    assert node_event["valid_to"] == "2026-06-03"
    old_edges = memory_graph.search_memory(
        vault_root, query="", kinds=["memory"], include_inactive=True
    )
    assert old.asset_id in {hit["asset_id"] for hit in old_edges["hits"]}
    # 新条目带 supersedes 边
    edges = memory_graph.graph_edges(vault_root)
    assert any(
        edge["rel"] == "supersedes"
        and edge["src"] == new_id
        and edge["dst"] == old.asset_id
        for edge in edges
    )

    consumed = memory_graph.list_observations(
        vault_root, status="consolidated", include_expired=True
    )
    assert consumed[0]["result_ids"] == [new_id]


def test_consolidate_supersede_similar_updates_without_deprecating(vault_root: Path) -> None:
    _write(vault_root / "projects" / "demo" / "rules" / "R001.md", RULE_TEXT)
    target, _, _ = memory.add_memory(
        vault_root,
        "用户偏好在 Windows 上开发",
        title="开发环境",
        category="preference",
        status="confirmed",
        evidence=["OBS-OLD"],
    )
    obs = memory_graph.add_observation(
        vault_root,
        "用户偏好在 Windows 上开发（重申）",
        category="preference",
    )
    llm = _FakeLLM(
        {
            "items": [
                _item(
                    action="supersede",
                    target_id=target.asset_id,
                    category="preference",
                    title="开发环境",
                    statement="用户偏好在 Windows 上开发",
                    confidence=0.8,
                    scope=["coding"],
                    evidence=[obs["id"]],
                    relations=[
                        {
                            "src": target.asset_id,
                            "rel": "prefers",
                            "dst": "Windows",
                            "confidence": 0.85,
                            "evidence": [obs["id"]],
                        }
                    ],
                    reason="与已有条目基本一致，只补证据与关系",
                )
            ]
        }
    )
    report = memory_consolidate.consolidate_memories(vault_root, llm=llm)

    assert report["created"] == []
    assert report["superseded"] == []
    assert report["updated"] == [target.asset_id]
    assert len(report["relations"]) == 1
    assert report["relations"][0]["src"] == target.asset_id
    assert report["relations"][0]["dst"] == "concept:Windows"
    updated = memory.list_memories(vault_root)[0]
    assert updated.status == "confirmed"
    assert updated.confidence == 0.8
    assert updated.scope == ["coding"]
    assert updated.evidence == ["OBS-OLD", obs["id"]]
    assert memory_graph.list_observations(
        vault_root, status="consolidated", include_expired=True
    )[0]["result_ids"] == [target.asset_id]


def test_consolidate_relate_creates_concept_edge_and_never_edits_rule(
    vault_root: Path,
) -> None:
    rule_path = _write(vault_root / "projects" / "demo" / "rules" / "R001.md", RULE_TEXT)
    obs = memory_graph.add_observation(
        vault_root,
        "发布前检查依赖发布流程概念",
        category="context",
    )
    llm = _FakeLLM(
        {
            "items": [
                _item(
                    action="relate",
                    category="context",
                    confidence=0.85,
                    evidence=[obs["id"]],
                    relations=[
                        {
                            "src": "demo/R001",
                            "rel": "depends_on",
                            "dst": "发布流程",
                            "confidence": 0.82,
                            "evidence": [obs["id"]],
                        }
                    ],
                    reason="建立规则与概念关系",
                )
            ]
        }
    )
    report = memory_consolidate.consolidate_memories(vault_root, llm=llm)

    assert report["ok"] is True
    assert len(report["relations"]) == 1
    relation = report["relations"][0]
    assert relation["src"] == "demo/R001"
    assert relation["dst"] == "concept:发布流程"
    assert relation["rel"] == "depends_on"
    assert relation["confidence"] == 0.82
    assert rule_path.read_text(encoding="utf-8") == RULE_TEXT

    edges = memory_graph.graph_edges(vault_root)
    inferred = [edge for edge in edges if edge["source"] == "inferred"]
    assert len(inferred) == 1
    assert inferred[0]["src"] == "demo/R001"
    assert inferred[0]["dst"] == "concept:发布流程"
    assert inferred[0]["confidence"] == 0.82
    assert inferred[0]["evidence"] == [obs["id"]]
    assert memory_graph.list_observations(
        vault_root, status="consolidated", include_expired=True
    )[0]["result_ids"] == []

    # 下次重建仍保留概念与推断边
    rebuilt = memory_graph.rebuild_index(vault_root)
    assert rebuilt["preserved_concepts"] == 1
    assert rebuilt["preserved_inferred_edges"] == 1
    assert rule_path.read_text(encoding="utf-8") == RULE_TEXT


def test_consolidate_low_confidence_and_invalid_items_go_to_review(vault_root: Path) -> None:
    _write(vault_root / "projects" / "demo" / "rules" / "R001.md", RULE_TEXT)
    obs1 = memory_graph.add_observation(vault_root, "低置信线索")
    obs2 = memory_graph.add_observation(vault_root, "另一条线索")
    payload = {
        "items": [
            _item(confidence=0.74, evidence=[obs1["id"]], statement="低置信偏好"),
            _item(
                confidence=0.9,
                evidence=[obs1["id"]],
                category="unknown",
                statement="非法分类",
            ),
            _item(confidence=0.9, evidence=[obs1["id"]], statement=""),
            _item(
                action="supersede",
                target_id="demo/R001",
                confidence=0.95,
                evidence=[obs1["id"]],
                statement="试图覆盖规则",
            ),
            _item(
                action="supersede",
                target_id="M999",
                confidence=0.95,
                evidence=[obs1["id"]],
                statement="替代不存在档案",
            ),
            _item(
                action="supersede",
                target_id="",
                confidence=0.95,
                evidence=[obs1["id"]],
                statement="缺少 target",
            ),
            _item(
                action="relate",
                confidence=0.9,
                evidence=[obs2["id"]],
                relations=[],
            ),
            _item(
                action="weird",
                confidence=0.9,
                evidence=[obs2["id"]],
                statement="未知动作",
            ),
            _item(
                action="create",
                confidence=0.9,
                evidence=[],
                statement="二选一时缺证据",
            ),
            _item(
                action="discard",
                confidence=0.9,
                evidence=[],
                reason="丢弃但不能缺证据",
            ),
        ]
    }
    report = memory_consolidate.consolidate_memories(
        vault_root, llm=_FakeLLM(payload)
    )

    assert report["ok"] is True
    assert report["created"] == []
    assert report["updated"] == []
    assert report["superseded"] == []
    assert report["relations"] == []
    assert memory.list_memories(vault_root) == []
    assert (vault_root / "projects" / "demo" / "rules" / "R001.md").read_text(
        encoding="utf-8"
    ) == RULE_TEXT

    reasons = [entry["reason"] for entry in report["pending"]]
    assert any("置信度阈值" in reason for reason in reasons)
    assert any("未知分类" in reason for reason in reasons)
    assert any("缺少 statement" in reason for reason in reasons)
    assert any("不是个人档案" in reason for reason in reasons)
    assert any("不存在" in reason for reason in reasons)
    assert any("缺少 target_id" in reason for reason in reasons)
    assert any("relate 未提供 relations" in reason for reason in reasons)
    assert any("未知动作" in reason for reason in reasons)
    assert any("缺少有效 observation evidence" in reason for reason in reasons)
    assert any("缺少有效 evidence" in reason for reason in reasons)

    for obs in (obs1, obs2):
        reviewed = memory_graph.list_observations(
            vault_root, status="needs_review", include_expired=True
        )
        assert obs["id"] in {item["id"] for item in reviewed}
    audit_dir = vault_root / memory_consolidate.CONSOLIDATE_DIR_RELPATH
    pending_doc = json.loads((audit_dir / "pending.json").read_text(encoding="utf-8"))
    assert len(pending_doc["items"]) == len(report["pending"])
    assert report["errors"]


def test_consolidate_uncovered_observation_marked_needs_review(vault_root: Path) -> None:
    obs = memory_graph.add_observation(vault_root, "模型没提的观察")
    report = memory_consolidate.consolidate_memories(
        vault_root, llm=_FakeLLM({"items": []})
    )
    assert report["created"] == []
    assert any(entry["action"] == "uncovered" for entry in report["pending"])
    reviewed = memory_graph.list_observations(
        vault_root, status="needs_review", include_expired=True
    )
    assert [item["id"] for item in reviewed] == [obs["id"]]
    assert memory_graph.list_observations(vault_root) == []


def test_consolidate_discard_noop_and_partial_relation_failure(
    vault_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(vault_root / "projects" / "demo" / "rules" / "R001.md", RULE_TEXT)
    noise = memory_graph.add_observation(vault_root, "一次性的噪声")
    nothing = memory_graph.add_observation(vault_root, "没有可沉淀内容")

    payload = {
        "items": [
            _item(action="discard", evidence=[noise["id"]], reason="噪声"),
            _item(action="noop", evidence=[nothing["id"]], reason="无信息"),
        ]
    }
    report = memory_consolidate.consolidate_memories(
        vault_root, llm=_FakeLLM(payload)
    )
    assert report["discarded"] == [noise["id"]]
    assert report["noop"] == [nothing["id"]]
    assert report["pending"] == []
    discarded = memory_graph.list_observations(
        vault_root, status="discarded", include_expired=True
    )
    assert [item["id"] for item in discarded] == [noise["id"]]
    consolidated = memory_graph.list_observations(
        vault_root, status="consolidated", include_expired=True
    )
    assert [item["id"] for item in consolidated] == [nothing["id"]]
    assert consolidated[0]["result_ids"] == []

    # 部分关系失败：同一条观察既被成功关系标记，也进待确认，最终必须以 needs_review 收口
    first = memory_graph.add_observation(vault_root, "关系线索一")
    second = memory_graph.add_observation(vault_root, "关系线索二")
    original = memory_graph.add_inferred_edge
    calls = {"count": 0}

    def flaky_add_edge(root, src, rel, dst, **kwargs):  # noqa: ANN001, ANN002
        calls["count"] += 1
        if "Beta" in str(dst):
            raise memory_graph.GraphError("模拟第二条关系写入失败")
        return original(root, src, rel, dst, **kwargs)

    monkeypatch.setattr(memory_graph, "add_inferred_edge", flaky_add_edge)
    relate_payload = {
        "items": [
            _item(
                action="relate",
                confidence=0.9,
                evidence=[first["id"], second["id"]],
                relations=[
                    {
                        "src": "demo/R001",
                        "rel": "uses",
                        "dst": "Alpha",
                        "confidence": 0.85,
                        "evidence": [first["id"]],
                    },
                    {
                        "src": "demo/R001",
                        "rel": "uses",
                        "dst": "Beta",
                        "confidence": 0.85,
                        "evidence": [second["id"]],
                    },
                ],
                reason="两条关系",
            )
        ]
    }
    relate_report = memory_consolidate.consolidate_memories(
        vault_root, llm=_FakeLLM(relate_payload)
    )
    assert calls["count"] >= 2
    assert len(relate_report["relations"]) == 1
    assert relate_report["relations"][0]["dst"] == "concept:Alpha"
    assert any(
        entry.get("relation", {}).get("dst") == "Beta"
        for entry in relate_report["pending"]
    )
    reviewed = memory_graph.list_observations(
        vault_root, status="needs_review", include_expired=True
    )
    # 第二条观察支撑失败关系 -> 待确认；第一条观察支撑已成功关系 -> 已整理
    assert {item["id"] for item in reviewed} == {second["id"]}
    consolidated_relations = memory_graph.list_observations(
        vault_root, status="consolidated", include_expired=True
    )
    assert first["id"] in {item["id"] for item in consolidated_relations}


def test_consolidate_model_exception_and_schema_failure_keep_observations(
    vault_root: Path,
) -> None:
    obs = memory_graph.add_observation(vault_root, "模型异常也不能丢的观察")

    broken = _FakeLLM(error=RuntimeError("网络中断"))
    failed = memory_consolidate.consolidate_memories(vault_root, llm=broken)
    assert failed["ok"] is False
    assert failed["status"] == "error"
    assert "网络中断" in failed["errors"][0]
    assert [item["id"] for item in memory_graph.list_observations(vault_root)] == [obs["id"]]
    audit_dir = vault_root / memory_consolidate.CONSOLIDATE_DIR_RELPATH
    assert json.loads((audit_dir / "last.json").read_text(encoding="utf-8"))["status"] == "error"

    invalid = _FakeLLM({"items": [{"action": "not-in-enum"}]})
    bad = memory_consolidate.consolidate_memories(vault_root, llm=invalid)
    assert bad["ok"] is False
    assert bad["status"] == "error"
    assert "schema" in bad["errors"][0].lower() or "schema" in bad["errors"][0]
    assert invalid.calls >= 1
    assert [item["id"] for item in memory_graph.list_observations(vault_root)] == [obs["id"]]
    assert memory.list_memories(vault_root) == []

    # 恢复后同一条观察仍可正常整理
    good = _FakeLLM(
        {
            "items": [
                _item(
                    confidence=0.9,
                    title="恢复",
                    statement="模型恢复后能整理这条观察",
                    evidence=[obs["id"]],
                )
            ]
        }
    )
    recovered = memory_consolidate.consolidate_memories(vault_root, llm=good)
    assert recovered["ok"] is True
    assert len(recovered["created"]) == 1
    assert memory_graph.list_observations(vault_root) == []


def test_consolidate_dry_run_and_batch_limit(vault_root: Path) -> None:
    base = datetime.now().replace(microsecond=0)
    first = memory_graph.add_observation(
        vault_root,
        "第一条观察",
        occurred_at=(base - timedelta(minutes=2)).isoformat(timespec="seconds"),
    )
    second = memory_graph.add_observation(
        vault_root,
        "第二条观察",
        occurred_at=(base - timedelta(minutes=1)).isoformat(timespec="seconds"),
    )
    payload = {
        "items": [
            _item(
                statement="第一条观察可以沉淀",
                evidence=[first["id"]],
                confidence=0.9,
            ),
            _item(
                statement="第二条观察可以沉淀",
                evidence=[second["id"]],
                confidence=0.9,
            ),
        ]
    }
    dry_llm = _FakeLLM(payload)
    dry = memory_consolidate.consolidate_memories(
        vault_root, llm=dry_llm, write=False
    )
    assert dry["dry_run"] is True
    assert dry["planned"] == payload["items"]
    assert dry["created"] == []
    assert dry_llm.calls == 1
    assert memory.list_memories(vault_root) == []
    assert len(memory_graph.list_observations(vault_root)) == 2
    audit_dir = vault_root / memory_consolidate.CONSOLIDATE_DIR_RELPATH
    assert not audit_dir.exists()

    # 限量只处理最近一条，其余保持 pending
    limited = memory_consolidate.consolidate_memories(
        vault_root, llm=_FakeLLM(payload), write=True, max_observations=1
    )
    assert limited["observations"] == 1
    assert len(limited["created"]) == 1
    pending = memory_graph.list_observations(vault_root)
    assert len(pending) == 1
    # 被处理的那条进入 consolidated；另一次仍 pending 且不丢
    consumed = memory_graph.list_observations(
        vault_root, status="consolidated", include_expired=True
    )
    assert len(consumed) == 1
    assert {pending[0]["id"], consumed[0]["id"]} == {first["id"], second["id"]}