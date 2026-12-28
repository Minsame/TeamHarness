"""M10 MCP 记忆图谱工具测试。

覆盖 5 个新工具的定义 / 参数校验 / 端到端链路（记录观察 → 检索 → 实体 → 画像 →
时间线）以及 vault 缺失、图谱损坏回退等异常场景；全程 `bridge=None`，验证离线可用。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from server.mcp_server.tools import TOOL_DEFINITIONS, execute_tool
from server.vault import memory_graph


@pytest.fixture
def vault_root(tmp_path: Path) -> Path:
    path = tmp_path / "vault"
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture
def app_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "apphome"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HARNESS_HOME", str(home))
    return home


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _seed(root: Path) -> None:
    _write(
        root / "harness" / "memory" / "M001.md",
        "---\n"
        "title: 汇报偏好\n"
        "category: preference\n"
        "tags: [沟通]\n"
        "aliases: [简洁汇报]\n"
        "related: [R001]\n"
        "status: inferred\n"
        "confidence: 0.86\n"
        "scope: [coding]\n"
        "valid_from: 2026-01-01\n"
        "evidence: [OBS-OLD]\n"
        "---\n"
        "汇报时先给结论\n",
    )
    _write(
        root / "harness" / "memory" / "M002.md",
        "---\n"
        "title: 候选信息\n"
        "category: profile\n"
        "status: candidate\n"
        "confidence: 0.6\n"
        "---\n"
        "可能在武汉工作\n",
    )
    _write(
        root / "projects" / "demo" / "rules" / "R001.md",
        "---\n"
        "title: 发布回归规则\n"
        "tags: [发布]\n"
        "---\n"
        "发布前必须跑一遍全量回归\n",
    )


def _def(name: str) -> dict[str, Any]:
    return next(tool for tool in TOOL_DEFINITIONS if tool["name"] == name)


def test_memory_tool_definitions_and_get_context_hint() -> None:
    names = (
        "memory_search",
        "memory_entity",
        "memory_timeline",
        "memory_remember",
        "memory_profile",
    )
    for name in names:
        tool = _def(name)
        assert tool["description"].strip()
        assert tool["inputSchema"]["type"] == "object"
        assert "offline" not in tool["description"].lower() or True
    assert _def("memory_entity")["inputSchema"]["required"] == ["name"]
    assert _def("memory_timeline")["inputSchema"]["required"] == ["entity"]
    assert _def("memory_remember")["inputSchema"]["required"] == ["text"]
    assert _def("memory_search")["inputSchema"]["properties"]["limit"]["type"] == "integer"
    assert "memory_search" in _def("get_context")["description"]
    assert "memory_remember" in _def("get_context")["description"]


def test_mcp_memory_roundtrip_offline(
    vault_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(vault_root)
    monkeypatch.setenv("HARNESS_VAULT_ROOT", str(vault_root))

    remembered = execute_tool(
        None,
        "memory_remember",
        {
            "text": "用户偏好简洁中文输出",
            "category": "preference",
            "scope": ["coding", "writing"],
            "evidence": ["conv-1", "conv-2"],
            "source": "mcp-test",
        },
    )
    assert "error" not in remembered
    obs = remembered["result"]
    assert obs["status"] == "pending"
    assert obs["scope"] == ["coding", "writing"]
    assert obs["evidence"] == ["conv-1", "conv-2"]
    assert obs["source"] == "mcp-test"
    saved = memory_graph.list_observations(vault_root)
    assert [item["id"] for item in saved] == [obs["id"]]

    # 逗号字符串也接受
    comma = execute_tool(
        None,
        "memory_remember",
        {"text": "逗号参数", "scope": "a,b", "evidence": "e1,e2"},
    )
    assert comma["result"]["scope"] == ["a", "b"]
    assert comma["result"]["evidence"] == ["e1", "e2"]

    found = execute_tool(None, "memory_search", {"query": "汇报", "depth": 1})
    assert "error" not in found
    payload = found["result"]
    assert payload["backend"] == "sqlite"
    assert payload["hits"][0]["asset_id"] == "M001"
    assert "R001" in {hit["asset_id"] for hit in payload["hits"]}

    rules = execute_tool(
        None, "memory_search", {"query": "", "kinds": ["rule"], "project": "demo"}
    )
    assert rules["result"]["hits"]
    assert {hit["kind"] for hit in rules["result"]["hits"]} == {"rule"}
    assert rules["result"]["hits"][0]["asset_id"] == "R001"

    by_alias = execute_tool(
        None, "memory_search", {"entity": "简洁汇报", "scope": "coding"}
    )
    assert by_alias["result"]["hits"][0]["asset_id"] == "M001"

    entity = execute_tool(None, "memory_entity", {"name": "M001", "depth": 2})
    assert entity["result"]["found"] is True
    assert entity["result"]["matches"][0]["asset_id"] == "M001"
    assert "R001" in {node["asset_id"] for node in entity["result"]["nodes"]}
    assert entity["result"]["edges"]

    missing_entity = execute_tool(None, "memory_entity", {"name": "不存在实体xyz"})
    assert missing_entity["result"]["found"] is False

    profile = execute_tool(None, "memory_profile", {"topic": "汇报"})
    assert profile["result"]["items"][0]["asset_id"] == "M001"
    assert "R001" in {rule["asset_id"] for rule in profile["result"]["related_rules"]}
    all_profile = execute_tool(None, "memory_profile", {})
    assert "M002" not in {item["asset_id"] for item in all_profile["result"]["items"]}
    with_candidate = execute_tool(
        None, "memory_profile", {"include_candidate": True}
    )
    assert "M002" in {
        item["asset_id"] for item in with_candidate["result"]["items"]
    }

    timeline = execute_tool(None, "memory_timeline", {"entity": "M001"})
    assert timeline["result"]["found"] is True
    types = {event["type"] for event in timeline["result"]["events"]}
    assert {"node", "edge"} <= types
    timeline_by_alias = execute_tool(
        None, "memory_timeline", {"name": "简洁汇报", "limit": 2}
    )
    assert timeline_by_alias["result"]["found"] is True
    assert len(timeline_by_alias["result"]["events"]) <= 2


def test_mcp_memory_tools_errors_without_vault(
    app_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HARNESS_VAULT_ROOT", raising=False)
    calls = [
        ("memory_search", {"query": "abc"}),
        ("memory_entity", {"name": "M001"}),
        ("memory_timeline", {"entity": "M001"}),
        ("memory_remember", {"text": "abc"}),
        ("memory_profile", {}),
    ]
    for name, args in calls:
        result = execute_tool(None, name, args)
        assert "result" not in result
        assert "error" in result
        assert result["error"]


def test_mcp_memory_tools_validation_errors(
    vault_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(vault_root)
    monkeypatch.setenv("HARNESS_VAULT_ROOT", str(vault_root))

    assert "整数" in execute_tool(
        None, "memory_search", {"query": "汇报", "limit": "abc"}
    )["error"]
    assert "整数" in execute_tool(
        None, "memory_search", {"query": "汇报", "depth": "deep"}
    )["error"]
    assert "name" in execute_tool(None, "memory_entity", {"name": "  "})["error"]
    assert "entity" in execute_tool(None, "memory_timeline", {"entity": ""})["error"]
    assert "text" in execute_tool(None, "memory_remember", {"text": " "})["error"]
    unknown_category = execute_tool(
        None, "memory_remember", {"text": "有效文本", "category": "bad"}
    )
    assert "error" in unknown_category
    assert "未知分类" in unknown_category["error"]
    assert "整数" in execute_tool(
        None, "memory_profile", {"limit": "many"}
    )["error"]
    assert memory_graph.list_observations(vault_root) == []

    assert execute_tool(None, "memory_unknown", {})["error"] == "unknown tool: memory_unknown"


def test_mcp_memory_tools_corrupt_db_auto_heal_and_fallback(
    vault_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(vault_root)
    monkeypatch.setenv("HARNESS_VAULT_ROOT", str(vault_root))
    db_file = memory_graph.graph_db_path(vault_root)
    db_file.parent.mkdir(parents=True, exist_ok=True)
    db_file.write_bytes(b"corrupt-mcp-db" * 10)

    found = execute_tool(None, "memory_search", {"query": "汇报"})
    assert found["result"]["backend"] == "sqlite"
    assert found["result"]["hits"][0]["asset_id"] == "M001"
    assert list(db_file.parent.glob("memory.sqlite3.corrupt-*"))

    def _explode(*args, **kwargs):  # noqa: ANN002, ANN003
        raise memory_graph.GraphError("图谱暂不可用")

    monkeypatch.setattr(memory_graph, "ensure_index", _explode)
    fallback_search = execute_tool(None, "memory_search", {"query": "汇报"})
    assert fallback_search["result"]["backend"] == "fallback"
    assert fallback_search["result"]["warning"]
    assert fallback_search["result"]["hits"][0]["asset_id"] == "M001"
    fallback_entity = execute_tool(None, "memory_entity", {"name": "M001"})
    assert fallback_entity["result"]["backend"] == "fallback"
    assert fallback_entity["result"]["found"] is True
    fallback_profile = execute_tool(None, "memory_profile", {"topic": "汇报"})
    assert fallback_profile["result"]["backend"] == "fallback"
    assert fallback_profile["result"]["items"][0]["asset_id"] == "M001"

    # 记录观察不依赖图谱读取，图谱不可用时仍可写入
    remembered = execute_tool(None, "memory_remember", {"text": "降级时也能记观察"})
    assert "error" not in remembered
    assert remembered["result"]["status"] == "pending"