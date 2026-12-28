"""M10 记忆图谱侧车与扩展元数据测试。

覆盖：
1. 元数据扩展（status / confidence / scope / 有效期 / evidence / supersedes）解析、渲染、合并；
2. 图谱重建（资产节点、项目 / 标签 / 引用节点、确定性边）、幂等与自动重建；
3. 概念节点与推断边在重建中保留；
4. 混合检索（BM25 + 实体 + 图扩展）、过滤（类型 / 项目 / 范围 / 日期快照 / 失效）；
5. 实体查询、个人画像、时间线；
6. 短期观察 / 证据片段、TTL、消费与异常输入；
7. 数据库损坏隔离重建、重建失败回退到扫描 + BM25。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from server.vault import asset_meta, memory, memory_graph


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _seed_vault(root: Path) -> None:
    _write(
        root / "harness" / "memory" / "M001.md",
        "---\n"
        "title: 发布前检查\n"
        "category: preference\n"
        "tags: [发布, 质量]\n"
        "aliases: [上线前检查]\n"
        "related: [R001]\n"
        "status: inferred\n"
        "confidence: 0.86\n"
        "scope: [coding]\n"
        "valid_from: 2026-01-01\n"
        "evidence: [OBS-001]\n"
        "updated_at: 2026-01-02\n"
        "source: manual\n"
        "---\n"
        "发布前必须跑一遍全量回归\n",
    )
    _write(
        root / "harness" / "memory" / "M002.md",
        "---\n"
        "title: 汇报偏好\n"
        "category: preference\n"
        "tags: [沟通]\n"
        "aliases: [简洁汇报]\n"
        "related: [R002]\n"
        "scope: [communication]\n"
        "status: confirmed\n"
        "---\n"
        "汇报结论时先说结果再解释原因\n",
    )
    _write(
        root / "harness" / "memory" / "M003.md",
        "---\n"
        "title: 候选信息\n"
        "category: profile\n"
        "status: candidate\n"
        "confidence: 0.6\n"
        "---\n"
        "可能在武汉工作\n",
    )
    _write(
        root / "harness" / "memory" / "M004.md",
        "---\n"
        "title: 旧偏好\n"
        "category: preference\n"
        "status: deprecated\n"
        "valid_to: 2025-12-31\n"
        "---\n"
        "旧版偏好已失效\n",
    )
    _write(
        root / "projects" / "demo" / "rules" / "R001.md",
        "---\n"
        "title: 发布流程\n"
        "category: 发布\n"
        "tags: [发布, 流程]\n"
        "related: [G001]\n"
        "---\n"
        "发布前执行完整回归并打 tag\n",
    )
    _write(
        root / "projects" / "demo" / "rules" / "R002.md",
        "---\n"
        "title: 沟通规则\n"
        "category: 沟通\n"
        "tags: [沟通]\n"
        "related: [R001, 不存在资产]\n"
        "---\n"
        "同步进展时先说结论\n",
    )
    _write(
        root / "projects" / "demo" / "gotchas" / "G001.md",
        "---\n"
        "title: 连接池踩坑\n"
        "tags: [数据库]\n"
        "---\n"
        "连接池没有及时归还导致请求阻塞\n",
    )
    _write(
        root / "projects" / "other" / "rules" / "O001.md",
        "---\n"
        "title: 其他项目发布规则\n"
        "tags: [发布]\n"
        "---\n"
        "其他项目的发布步骤\n",
    )
    _write(
        root / "projects" / "demo" / "scenarios" / "S001.md",
        "---\n"
        "title: 数据库变更场景\n"
        "tags: [数据库]\n"
        "---\n"
        "涉及数据库迁移时先备份\n",
    )


# ---------------------------------------------------------------------------
# 元数据与个人档案字段
# ---------------------------------------------------------------------------


def test_meta_fields_extended_and_merge_rules() -> None:
    fields = asset_meta.meta_fields(
        "---\n"
        "title: 一条规则\n"
        "category: coding\n"
        "status: inferred\n"
        "confidence: 0.9\n"
        "scope: [coding, project:demo]\n"
        "valid_from: 2026-01-01\n"
        "valid_to: 2026-12-31\n"
        "evidence: [OBS-1, OBS-2]\n"
        "supersedes: [M001]\n"
        "---\n正文\n"
    )
    assert fields["status"] == "inferred"
    assert fields["confidence"] == 0.9
    assert fields["scope"] == ["coding", "project:demo"]
    assert fields["valid_from"] == "2026-01-01"
    assert fields["valid_to"] == "2026-12-31"
    assert fields["evidence"] == ["OBS-1", "OBS-2"]
    assert fields["supersedes"] == ["M001"]
    assert asset_meta.normalize_status("UNKNOWN") == ""
    assert asset_meta.normalize_status(" Deprecated ") == "deprecated"
    assert asset_meta.parse_confidence("1.5") == 1.0
    assert asset_meta.parse_confidence("-0.2") == 0.0
    assert asset_meta.parse_confidence("abc") is None
    assert asset_meta.parse_confidence(True) is None

    merged = asset_meta.merge_frontmatter(
        "---\n"
        "title: 合并正文\n"
        "category: preference\n"
        "status: inferred\n"
        "confidence: 0.7\n"
        "scope: [coding]\n"
        "evidence: [OBS-2]\n"
        "supersedes: [M002]\n"
        "---\n新的正文\n",
        source_raw=(
            "---\n"
            "title: 旧标题\n"
            "category: profile\n"
            "confidence: 0.9\n"
            "tags: [a]\n"
            "aliases: [x]\n"
            "related: [R001]\n"
            "scope: [writing]\n"
            "evidence: [OBS-1]\n"
            "supersedes: [M001]\n"
            "valid_from: 2026-01-01\n"
            "valid_to: 2026-06-30\n"
            "owner: alice\n"
            "---\n旧正文\n"
        ),
        extra_raw="---\nvalid_from: 2025-12-01\ntags: [b]\n---\n额外\n",
    )
    out_fields = asset_meta.meta_fields(merged)
    assert out_fields["title"] == "合并正文"
    assert out_fields["category"] == "preference"
    assert out_fields["status"] == "inferred"
    assert out_fields["confidence"] == 0.9
    assert out_fields["scope"] == ["coding", "writing"]
    assert out_fields["evidence"] == ["OBS-2", "OBS-1"]
    assert out_fields["supersedes"] == ["M002", "M001"]
    assert out_fields["tags"] == ["a", "b"]
    assert out_fields["valid_from"] == "2026-01-01"
    # content 侧没有 valid_to，不能让合并后的新事实继承旧有效期
    assert out_fields["valid_to"] == ""
    meta, _ = asset_meta.split_frontmatter(merged)
    assert meta["owner"] == "alice"
    assert "新的正文" in merged


def test_memory_extended_fields_roundtrip_update_and_dedupe(vault_root: Path) -> None:
    item, path, created = memory.add_memory(
        vault_root,
        "进行代码改动前先读现有实现",
        title="改动前先读",
        category="preference",
        tags=["coding"],
        aliases=["先读后改"],
        related=["R001"],
        status="inferred",
        confidence=0.86,
        scope=["coding", "project:demo"],
        valid_from="2026-01-01",
        evidence=["OBS-001"],
        supersedes=["M000"],
    )
    assert created is True
    assert item.status == "inferred"
    assert item.confidence == 0.86
    assert item.scope == ["coding", "project:demo"]
    assert item.evidence == ["OBS-001"]
    assert item.supersedes == ["M000"]
    assert item.to_dict()["status_label"] == "推断"
    raw = path.read_text(encoding="utf-8")
    assert "status: inferred" in raw
    assert "confidence: 0.86" in raw
    assert "scope:" in raw
    assert "evidence:" in raw

    parsed = memory.parse_memory(raw, asset_id=item.asset_id, rel_path=item.rel_path)
    assert parsed == item

    # 完全相同正文不重复建文件
    again, again_path, created_again = memory.add_memory(
        vault_root, "进行代码改动前先读现有实现", category="profile"
    )
    assert created_again is False
    assert again.asset_id == item.asset_id
    assert again_path == path

    # 越界置信度按 [0, 1] 夹紧，非数字拒绝
    clamped, _, _ = memory.add_memory(vault_root, "置信度越界", confidence="1.8")
    assert clamped.confidence == 1.0
    memory.update_memory_fields(vault_root, clamped.asset_id, valid_to="", evidence_add=[])

    updated = memory.update_memory_fields(
        vault_root,
        item.asset_id,
        confidence=0.92,
        scope=["coding", "review"],
        evidence_add=["OBS-002", "OBS-001"],
        tags_add=["规范"],
        aliases_add=["读代码"],
        related_add=["M002"],
        valid_to="2026-12-31",
        superseded_by="M999",
        status="confirmed",
        updated_at="2026-02-01",
    )
    assert updated.status == "confirmed"
    assert updated.confidence == 0.92
    assert updated.scope == ["coding", "project:demo", "review"]
    assert updated.evidence == ["OBS-001", "OBS-002"]
    assert updated.tags == ["coding", "规范"]
    assert updated.aliases == ["先读后改", "读代码"]
    assert updated.related == ["R001", "M002"]
    assert updated.valid_to == "2026-12-31"
    assert updated.superseded_by == "M999"
    assert updated.updated_at == "2026-02-01"

    cleared = memory.update_memory_fields(
        vault_root, item.asset_id, valid_to="", superseded_by="", updated_at="2026-02-02"
    )
    assert cleared.valid_to == ""
    assert cleared.superseded_by == ""

    # 失效条目不阻止同一陈述重新建立有效条目
    memory.update_memory_fields(vault_root, item.asset_id, status="deprecated")
    revived, _, created_revived = memory.add_memory(
        vault_root, "进行代码改动前先读现有实现", category="preference", status="confirmed"
    )
    assert created_revived is True
    assert revived.asset_id != item.asset_id
    assert memory.parse_memory(path.read_text(encoding="utf-8")).status == "deprecated"

    with pytest.raises(memory.MemoryError):
        memory.add_memory(vault_root, "非法状态", status="unknown")
    with pytest.raises(memory.MemoryError):
        memory.add_memory(vault_root, "非法置信度", confidence="abc")
    with pytest.raises(memory.MemoryError):
        memory.update_memory_fields(vault_root, "M404", status="inferred")
    with pytest.raises(memory.MemoryError):
        memory.update_memory_fields(vault_root, "R001", status="inferred")


# ---------------------------------------------------------------------------
# 重建 / 概念与推断边
# ---------------------------------------------------------------------------


def test_rebuild_index_creates_nodes_edges_and_is_idempotent(vault_root: Path) -> None:
    _seed_vault(vault_root)
    db_path = memory_graph.graph_db_path(vault_root)
    assert db_path.parts[-2:] == (".harness-cache", "memory.sqlite3")

    first = memory_graph.rebuild_index(vault_root)
    assert first["rebuilt"] is True
    assert first["assets_scanned"] == 9
    assert first["nodes_by_kind"]["memory"] == 4
    assert first["nodes_by_kind"]["rule"] == 3
    assert first["nodes_by_kind"]["gotcha"] == 1
    assert first["nodes_by_kind"]["scenario"] == 1
    assert first["nodes_by_kind"]["project"] == 2
    assert first["nodes_by_kind"]["tag"] >= 4
    assert first["nodes_by_kind"]["reference"] == 1
    # 项目 / 范围 / 关联边 + 标签边 + 未解析引用边
    assert first["edges_by_rel"]["related_to"] >= 3
    assert first["edges_by_rel"]["applies_to"] == 5  # demo 4 条 + other 1 条
    assert first["edges_by_rel"]["tagged_with"] >= 4

    nodes = memory_graph.graph_nodes(vault_root)
    by_id = {node["id"]: node for node in nodes}
    m1 = by_id["M001"]
    assert m1["status"] == "inferred"
    assert m1["status_label"] == "推断"
    assert m1["confidence"] == 0.86
    assert m1["scope"] == ["coding"]
    assert "发布前必须跑一遍全量回归" in m1["summary"]

    edges = memory_graph.graph_edges(vault_root)
    related = {
        (edge["src"], edge["dst"])
        for edge in edges
        if edge["rel"] == "related_to"
    }
    assert ("M001", "demo/R001") in related
    assert ("demo/R002", "demo/R001") in related
    assert ("demo/R001", "demo/G001") in related
    # 未解析引用生成 reference 节点与边
    assert any(edge["dst"].startswith("ref:") for edge in edges)

    second = memory_graph.rebuild_index(vault_root)
    assert second["nodes"] == first["nodes"]
    assert second["edges"] == first["edges"]
    assert second["built_at"]

    status = memory_graph.graph_status(vault_root)
    assert status["exists"] is True
    assert status["ok"] is True
    assert status["stale"] is False
    assert status["nodes"] == first["nodes"]
    assert status["edges"] == first["edges"]
    assert status["episodes"] == 0

    # 新增文件后状态变过期，ensure_index 自动重建并纳入新规则
    _write(
        vault_root / "projects" / "demo" / "rules" / "R003.md",
        "---\ntitle: 新规则\n---\n新增一条规则\n",
    )
    assert memory_graph.graph_status(vault_root)["stale"] is True
    rebuilt = memory_graph.ensure_index(vault_root)
    assert rebuilt["rebuilt"] is True
    ids = {node["asset_id"] for node in memory_graph.graph_nodes(vault_root, kinds=["rule"])}
    assert {"R001", "R002", "R003"} <= ids

    # 删除文件后重建，确定性节点被移除
    (vault_root / "projects" / "demo" / "rules" / "R003.md").unlink()
    memory_graph.rebuild_index(vault_root)
    ids_after = {
        node["asset_id"] for node in memory_graph.graph_nodes(vault_root, kinds=["rule"])
    }
    assert "R003" not in ids_after


def test_rebuild_preserves_concepts_inferred_edges_and_observations(vault_root: Path) -> None:
    _seed_vault(vault_root)
    memory_graph.rebuild_index(vault_root)

    concept_id = memory_graph.upsert_concept_node(
        vault_root,
        "Graphiti",
        summary="时序知识图谱参考项目",
        aliases=["时序图谱"],
        confidence=0.7,
        evidence=["OBS-A"],
    )
    assert concept_id == "concept:Graphiti"
    # 已有资产名称解析到已有节点，不新建概念
    existing = memory_graph.resolve_or_create_entity(vault_root, "R001")
    assert existing == "demo/R001"
    assert len(memory_graph.graph_nodes(vault_root, kinds=["concept"])) == 1

    edge = memory_graph.add_inferred_edge(
        vault_root,
        "demo/R001",
        "derived_from",
        "Graphiti",
        confidence=0.82,
        evidence=["OBS-A"],
        valid_from="2026-01-05",
    )
    assert edge["rel"] == "derived_from"
    assert edge["source"] == "inferred"
    assert edge["confidence"] == 0.82

    with pytest.raises(memory_graph.GraphError):
        memory_graph.add_inferred_edge(vault_root, "不存在源", "uses", "Graphiti")
    with pytest.raises(memory_graph.GraphError):
        memory_graph.add_inferred_edge(vault_root, "Graphiti", "uses", "不存在目标")
    with pytest.raises(memory_graph.GraphError):
        memory_graph.add_inferred_edge(vault_root, "", "uses", "Graphiti")

    created = memory_graph.add_inferred_edge(
        vault_root,
        "新实体甲",
        "depends_on",
        "新实体乙",
        confidence=0.66,
        evidence=["OBS-B"],
        create_missing=True,
    )
    assert created["src_id"] == "concept:新实体甲"
    assert created["dst_id"] == "concept:新实体乙"

    obs = memory_graph.add_observation(
        vault_root,
        "用户希望默认给出可执行命令",
        category="preference",
        scope=["coding"],
        evidence=["OBS-C"],
    )
    assert obs["status"] == "pending"

    again = memory_graph.upsert_concept_node(
        vault_root,
        "Graphiti",
        summary="新的摘要",
        aliases=["Temporal Graph"],
        confidence=0.9,
        evidence=["OBS-D", "OBS-A"],
    )
    assert again == concept_id
    rebuild = memory_graph.rebuild_index(vault_root)
    assert rebuild["preserved_concepts"] == 3
    assert rebuild["preserved_inferred_edges"] == 2

    concepts = {
        node["id"]: node
        for node in memory_graph.graph_nodes(vault_root, kinds=["concept"])
    }
    assert concepts[concept_id]["summary"] == "新的摘要"
    assert concepts[concept_id]["confidence"] == 0.9
    assert concepts[concept_id]["aliases"] == ["时序图谱", "Temporal Graph"]
    assert concepts[concept_id]["evidence"] == ["OBS-A", "OBS-D"]
    inferred_edges = [
        edge
        for edge in memory_graph.graph_edges(vault_root)
        if edge["source"] == "inferred"
    ]
    assert len(inferred_edges) == 2
    assert memory_graph.list_observations(vault_root)[0]["id"] == obs["id"]


def test_rebuild_quarantines_corrupt_db_and_queries_auto_heal(vault_root: Path) -> None:
    _seed_vault(vault_root)
    db_path = memory_graph.graph_db_path(vault_root)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db_path.write_bytes(b"not a sqlite database" * 10)

    # graph_status 如实报告损坏，不抛异常
    status = memory_graph.graph_status(vault_root)
    assert status["exists"] is True
    assert status["ok"] is False
    assert status["stale"] is True
    assert status["error"]

    result = memory_graph.search_memory(vault_root, "全量回归")
    assert result["backend"] == "sqlite"
    assert result["hits"][0]["asset_id"] == "M001"
    quarantined = list(db_path.parent.glob("memory.sqlite3.corrupt-*"))
    assert len(quarantined) == 1
    assert db_path.is_file()

    # 第二次损坏：直接 rebuild 也能隔离并重建（自愈路径至少两次）
    db_path.write_bytes(b"broken again")
    rebuilt = memory_graph.rebuild_index(vault_root)
    assert rebuilt["rebuilt"] is True
    assert len(list(db_path.parent.glob("memory.sqlite3.corrupt-*"))) == 2
    assert memory_graph.graph_status(vault_root)["ok"] is True


def test_search_falls_back_when_graph_unavailable(
    vault_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_vault(vault_root)

    def _explode(*args, **kwargs):  # noqa: ANN002, ANN003
        raise memory_graph.GraphError("模拟图谱不可用")

    monkeypatch.setattr(memory_graph, "ensure_index", _explode)

    result = memory_graph.search_memory(vault_root, "全量回归")
    assert result["backend"] == "fallback"
    assert "回退" in result["warning"]
    assert result["hits"][0]["asset_id"] == "M001"
    assert result["hits"][0]["score"] > 0

    entity = memory_graph.search_memory(vault_root, entity="上线前检查")
    assert entity["backend"] == "fallback"
    assert entity["hits"][0]["asset_id"] == "M001"

    lookup = memory_graph.entity_lookup(vault_root, "M001")
    assert lookup["backend"] == "fallback"
    assert lookup["found"] is True
    assert lookup["matches"][0]["asset_id"] == "M001"

    profile = memory_graph.profile_view(vault_root, "全量回归")
    assert profile["backend"] == "fallback"
    assert profile["items"][0]["asset_id"] == "M001"
    scope_profile = memory_graph.profile_view(vault_root, "coding")
    assert scope_profile["backend"] == "fallback"
    assert [item["asset_id"] for item in scope_profile["items"]] == ["M001"]


# ---------------------------------------------------------------------------
# 混合检索 / 过滤
# ---------------------------------------------------------------------------


def test_search_hybrid_graph_expansion_and_entity_seed(vault_root: Path) -> None:
    _seed_vault(vault_root)
    result = memory_graph.search_memory(vault_root, "全量", depth=0)
    assert result["backend"] == "sqlite"
    assert result["hits"][0]["asset_id"] == "M001"
    assert result["hits"][0]["score"] > 0
    assert result["hits"][0]["neighbors"]
    ids_depth0 = [hit["asset_id"] for hit in result["hits"]]
    assert ids_depth0 == ["M001"]

    expanded = memory_graph.search_memory(vault_root, "全量", depth=1, limit=10)
    ids_depth1 = [hit["asset_id"] for hit in expanded["hits"]]
    assert "M001" in ids_depth1
    assert "R001" in ids_depth1
    r001 = next(hit for hit in expanded["hits"] if hit["asset_id"] == "R001")
    assert r001["score"] > 0
    assert any(
        edge["node_id"] == "demo/R001"
        and edge["relation"] == "related_to"
        and edge["direction"] == "out"
        for edge in expanded["hits"][0]["neighbors"]
    )

    # depth=2 通过 R001 的 related_to 继续扩展到 G001
    expanded2 = memory_graph.search_memory(
        vault_root, "全量", depth=2, limit=20
    )
    ids_depth2 = [hit["asset_id"] for hit in expanded2["hits"]]
    assert "G001" in ids_depth2

    # 实体别名精确匹配作为种子，且图扩展带出相关规则
    by_alias = memory_graph.search_memory(vault_root, entity="上线前检查", depth=1)
    assert by_alias["hits"][0]["asset_id"] == "M001"
    assert by_alias["hits"][0]["score"] == 10.0
    assert "R001" in [hit["asset_id"] for hit in by_alias["hits"]]

    # query + entity 同时给
    combined = memory_graph.search_memory(vault_root, "沟通", entity="M001")
    assert combined["hits"][0]["asset_id"] == "M001"

    missing = memory_graph.search_memory(vault_root, entity="不存在的实体xyz")
    assert missing["count"] == 0
    assert missing["hits"] == []


def test_search_filters_by_kind_project_scope_as_of_and_inactive(vault_root: Path) -> None:
    _seed_vault(vault_root)
    _write(
        vault_root / "harness" / "memory" / "M005.md",
        "---\n"
        "title: 未来才生效的偏好\n"
        "category: preference\n"
        "valid_from: 2027-01-01\n"
        "---\n未来偏好：默认使用波形括号\n",
    )
    _write(
        vault_root / "harness" / "memory" / "M006.md",
        "---\n"
        "title: 已过期偏好\n"
        "category: preference\n"
        "valid_to: 2026-01-01\n"
        "---\n过期偏好：默认使用制表符\n",
    )

    only_rules = memory_graph.search_memory(vault_root, kinds="rule", limit=20)
    assert only_rules["hits"]
    assert {hit["kind"] for hit in only_rules["hits"]} == {"rule"}

    demo_only = memory_graph.search_memory(
        vault_root, query="", kinds="rule", project="demo", limit=20
    )
    demo_ids = {hit["asset_id"] for hit in demo_only["hits"]}
    assert {"R001", "R002"} <= demo_ids
    # 另一个项目的同名规则被过滤
    assert all(hit["project"] in ("demo", "") for hit in demo_only["hits"])

    coding = memory_graph.search_memory(vault_root, scope="coding", limit=30)
    coding_ids = {hit["asset_id"] for hit in coding["hits"]}
    # 有明确 scope=communication 的 M002 被排除；无 scope 的规则仍保留
    assert "M002" not in coding_ids
    assert "M001" in coding_ids
    assert "R001" in coding_ids

    future_snapshot = memory_graph.search_memory(
        vault_root, query="", kinds=["memory"], as_of="2026-06-01", limit=20
    )
    future_ids = {hit["asset_id"] for hit in future_snapshot["hits"]}
    assert "M005" not in future_ids
    assert "M006" not in future_ids
    assert "M004" not in future_ids
    assert {"M001", "M002", "M003"} <= future_ids

    later_snapshot = memory_graph.search_memory(
        vault_root, query="", kinds=["memory"], as_of="2027-02-01", limit=20
    )
    later_ids = {hit["asset_id"] for hit in later_snapshot["hits"]}
    assert "M005" in later_ids
    assert "M006" not in later_ids
    assert "M001" in later_ids

    with_inactive = memory_graph.search_memory(
        vault_root,
        query="",
        kinds=["memory"],
        include_inactive=True,
        limit=50,
    )
    inactive_ids = {hit["asset_id"] for hit in with_inactive["hits"]}
    assert {"M001", "M002", "M003", "M004", "M005", "M006"} <= inactive_ids

    active_memories = memory_graph.search_memory(
        vault_root, query="", kinds=["memory"], limit=50
    )
    active_ids = {hit["asset_id"] for hit in active_memories["hits"]}
    assert "M004" not in active_ids
    assert "M005" not in active_ids
    assert "M006" not in active_ids
    assert "M003" in active_ids  # candidate 仍属当前有效，只是画像默认不列

    no_kinds = memory_graph.search_memory(vault_root, kinds="不存在的类型")
    assert no_kinds["count"] == 0


# ---------------------------------------------------------------------------
# 实体 / 画像 / 时间线
# ---------------------------------------------------------------------------


def test_entity_lookup_match_modes_depth_and_errors(vault_root: Path) -> None:
    _seed_vault(vault_root)
    by_id = memory_graph.entity_lookup(vault_root, "M001", depth=1)
    assert by_id["backend"] == "sqlite"
    assert by_id["found"] is True
    assert by_id["matches"][0]["asset_id"] == "M001"
    assert any(node["asset_id"] == "R001" for node in by_id["nodes"])
    assert by_id["edges"]

    by_alias = memory_graph.entity_lookup(vault_root, "上线前检查", depth=0)
    assert by_alias["matches"][0]["asset_id"] == "M001"
    assert len(by_alias["edges"]) == 0

    by_title = memory_graph.entity_lookup(vault_root, "发布流程", depth=0, kinds=["rule"])
    assert by_title["matches"][0]["asset_id"] == "R001"

    # 部分匹配兜底
    partial = memory_graph.entity_lookup(vault_root, "检查", depth=0)
    assert partial["found"] is True
    assert any(match["asset_id"] == "M001" for match in partial["matches"])

    # 两跳可到 tag 节点
    deep = memory_graph.entity_lookup(vault_root, "M001", depth=2, limit=50)
    kinds = {node["kind"] for node in deep["nodes"]}
    assert "tag" in kinds

    missing = memory_graph.entity_lookup(vault_root, "完全不存在XYZ")
    assert missing["found"] is False
    assert missing["nodes"] == []

    # 已失效节点默认查不到
    assert memory_graph.entity_lookup(vault_root, "M004")["found"] is False
    assert memory_graph.entity_lookup(
        vault_root, "M004", include_inactive=True
    )["found"] is True

    with pytest.raises(memory_graph.GraphError):
        memory_graph.entity_lookup(vault_root, "  ")


def test_profile_view_topic_candidate_and_two_hop_related_rules(vault_root: Path) -> None:
    _seed_vault(vault_root)
    # R002 -> R001；M001 -> R001，因此 M001 两跳内可到 R002
    all_items = memory_graph.profile_view(vault_root)
    ids = {item["asset_id"] for item in all_items["items"]}
    assert {"M001", "M002"} <= ids
    assert "M003" not in ids  # candidate 默认不列
    assert "M004" not in ids  # deprecated 不列
    assert all_items["counts"]["total"] == len(all_items["items"])
    assert all_items["counts"]["by_category"]["preference"] == 2
    assert all_items["counts"]["by_status"]["inferred"] == 1

    with_candidate = memory_graph.profile_view(vault_root, include_candidate=True)
    assert "M003" in {item["asset_id"] for item in with_candidate["items"]}

    topic = memory_graph.profile_view(vault_root, "全量回归")
    topic_ids = [item["asset_id"] for item in topic["items"]]
    assert topic_ids[0] == "M001"
    related_ids = {rule["asset_id"] for rule in topic["related_rules"]}
    assert "R001" in related_ids
    assert "R002" in related_ids  # 两跳
    assert "G001" in related_ids  # 两跳经 R001 -> G001

    alias_topic = memory_graph.profile_view(vault_root, "简洁汇报")
    assert alias_topic["items"][0]["asset_id"] == "M002"
    assert "R002" in {rule["asset_id"] for rule in alias_topic["related_rules"]}

    # 按适用范围也能作为主题命中（scope 参与检索文本）
    scope_topic = memory_graph.profile_view(vault_root, "coding")
    assert [item["asset_id"] for item in scope_topic["items"]] == ["M001"]
    assert "R001" in {rule["asset_id"] for rule in scope_topic["related_rules"]}
    scope_search = memory_graph.search_memory(vault_root, "communication", kinds="memory")
    assert scope_search["hits"][0]["asset_id"] == "M002"

    no_match = memory_graph.profile_view(vault_root, "zzzz-no-match")
    assert no_match["items"] == []
    assert no_match["related_rules"] == []

    # 日期快照：在 M001 valid_from 之前应看不到 M001
    before = memory_graph.profile_view(vault_root, as_of="2025-12-31")
    assert "M001" not in {item["asset_id"] for item in before["items"]}


def test_timeline_events_edges_observations_and_errors(vault_root: Path) -> None:
    _seed_vault(vault_root)
    obs = memory_graph.add_observation(
        vault_root,
        "发布流程记录：用户希望发布前检查更严格",
        category="context",
        evidence=["M001"],
        occurred_at="2026-01-03T09:00:00",
    )

    result = memory_graph.timeline(vault_root, "M001")
    assert result["backend"] == "sqlite"
    assert result["found"] is True
    types = {event["type"] for event in result["events"]}
    assert "node" in types
    assert "edge" in types
    assert "observation" in types
    node_event = next(event for event in result["events"] if event["type"] == "node")
    assert node_event["status"] == "inferred"
    assert node_event["valid_from"] == "2026-01-01"
    obs_event = next(event for event in result["events"] if event["type"] == "observation")
    assert obs_event["id"] == obs["id"]

    # 日期倒序
    dates = [event["date"] for event in result["events"] if event["date"]]
    assert dates == sorted(dates, reverse=True)

    limited = memory_graph.timeline(vault_root, "M001", limit=1)
    assert len(limited["events"]) == 1

    # 失效节点在默认 include_inactive=True 下仍可见
    deprecated = memory_graph.timeline(vault_root, "M004")
    assert deprecated["found"] is True

    missing = memory_graph.timeline(vault_root, "无任何匹配zzz")
    assert missing["found"] is False
    assert missing["events"] == []

    with pytest.raises(memory_graph.GraphError):
        memory_graph.timeline(vault_root, "")


# ---------------------------------------------------------------------------
# 短期观察 / 证据片段 / 路径
# ---------------------------------------------------------------------------


def test_observations_ttl_consume_and_validation(vault_root: Path) -> None:
    base_time = "2026-06-01T10:00:00"
    obs = memory_graph.add_observation(
        vault_root,
        "用户倾向直接给结论",
        category="preference",
        scope=["coding", "writing"],
        source="cli",
        evidence=["conv-1"],
        occurred_at=base_time,
        meta={"channel": "test"},
    )
    assert obs["id"].startswith("OBS-20260601-100000-")
    expected_expiry = (
        datetime.fromisoformat(base_time) + timedelta(days=memory_graph.OBSERVATION_TTL_DAYS)
    ).isoformat(timespec="seconds")
    assert obs["expires_at"] == expected_expiry
    assert obs["scope"] == ["coding", "writing"]
    assert obs["evidence"] == ["conv-1"]
    assert obs["meta"] == {"channel": "test"}

    second = memory_graph.add_observation(
        vault_root,
        "第二条观察",
        category="profile",
        occurred_at="2026-06-02T08:00:00",
    )
    pending = memory_graph.list_observations(vault_root, now="2026-06-03T00:00:00")
    assert [item["id"] for item in pending] == [obs["id"], second["id"]]

    # 第一条过期后默认不返回
    expired = memory_graph.list_observations(vault_root, now="2026-06-16T07:00:00")
    assert [item["id"] for item in expired] == [second["id"]]
    with_expired = memory_graph.list_observations(
        vault_root, now="2026-06-16T07:00:00", include_expired=True
    )
    assert len(with_expired) == 2

    consumed = memory_graph.consume_observation(
        vault_root,
        obs["id"],
        status="consolidated",
        result_ids=["M009"],
        consumed_at="2026-06-04T00:00:00",
    )
    assert consumed is not None
    assert consumed["status"] == "consolidated"
    assert consumed["result_ids"] == ["M009"]
    assert consumed["consumed_at"] == "2026-06-04T00:00:00"
    remaining_pending = memory_graph.list_observations(
        vault_root, now="2026-06-03T00:00:00"
    )
    assert [item["id"] for item in remaining_pending] == [second["id"]]
    done = memory_graph.list_observations(
        vault_root, status="consolidated", include_expired=True
    )
    assert [item["id"] for item in done] == [obs["id"]]

    assert memory_graph.consume_observation(vault_root, "OBS-NOPE") is None
    with pytest.raises(memory_graph.GraphError):
        memory_graph.consume_observation(vault_root, obs["id"], status="weird")
    with pytest.raises(memory_graph.GraphError):
        memory_graph.add_observation(vault_root, "   ")
    with pytest.raises(memory_graph.GraphError):
        memory_graph.add_observation(vault_root, "坏分类", category="unknown")


def test_episodes_ttl_limit_and_validation(vault_root: Path) -> None:
    first = memory_graph.add_episode(
        vault_root,
        "用户说：以后汇报先给结论",
        source="chat",
        occurred_at="2026-06-01T09:00:00",
        tags=["沟通"],
        meta={"turn": 3},
    )
    second = memory_graph.add_episode(
        vault_root,
        "第二条证据",
        source="chat",
        occurred_at="2026-06-02T09:00:00",
        expires_at="2026-06-10T00:00:00",
    )
    assert first["id"].startswith("EP-20260601-090000-")
    assert first["meta"] == {"turn": 3}
    items = memory_graph.list_episodes(vault_root, include_expired=True)
    assert [item["id"] for item in items] == [second["id"], first["id"]]
    limited = memory_graph.list_episodes(vault_root, include_expired=True, limit=1)
    assert [item["id"] for item in limited] == [second["id"]]

    with pytest.raises(memory_graph.GraphError):
        memory_graph.add_episode(vault_root, "")


def test_graph_db_path_override_and_env(
    vault_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom = tmp_path / "custom" / "graph.sqlite3"
    _seed_vault(vault_root)
    rebuilt = memory_graph.rebuild_index(vault_root, db_path=custom)
    assert rebuilt["db_path"] == str(custom)
    assert custom.is_file()
    assert not memory_graph.graph_db_path(vault_root).exists()

    env_db = tmp_path / "env" / "memory.sqlite3"
    monkeypatch.setenv("HARNESS_MEMORY_DB", str(env_db))
    assert memory_graph.graph_db_path(vault_root) == env_db
    memory_graph.rebuild_index(vault_root)
    assert env_db.is_file()
    assert memory_graph.search_memory(vault_root, "全量回归")["backend"] == "sqlite"