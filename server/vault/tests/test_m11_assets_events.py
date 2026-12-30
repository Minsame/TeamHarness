"""M11：通用资产写入、规则事件 / 证据摘要、健康度审计核心测试。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from server.vault import assets, memory, memory_consolidate, memory_graph, rule_events, rule_health
from server.vault.asset_meta import meta_fields, split_frontmatter
from server.vault.context import build_injection, vault_context, write_injection
from server.vault.layout import CURATION_SKILL_RELPATH, ensure_layout, ensure_project


class _FakeLLM:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.calls = 0

    def chat(self, messages, *, schema=None, **kwargs):  # noqa: ANN001
        self.calls += 1
        return {
            "content": json.dumps(self.payload, ensure_ascii=False),
            "usage": {"total_tokens": 10},
            "model": "fake",
        }


def _init(root: Path) -> Path:
    ensure_layout(root, account="alice")
    return root


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return path


# ---------------------------------------------------------------------------
# asset add
# ---------------------------------------------------------------------------


def test_asset_add_rule_auto_id_dedupe_and_graph_refresh(vault_root: Path) -> None:
    _init(vault_root)

    first = assets.add_asset(
        vault_root,
        "rule",
        "发版前必须跑全量回归",
        title="发版回归",
        tags=["release", "testing"],
        aliases=["发布前测试", "回归"],
        evidence=["conv-1"],
        evidence_notes=["用户明确要求发版前跑回归"],
    )
    assert first["created"] is True
    assert first["asset_id"] == "R001"
    assert first["qualified_id"] == "R001"
    assert first["path"] == "harness/rules/R001.md"
    assert first["graph_refreshed"] is True

    text = (vault_root / "harness/rules/R001.md").read_text(encoding="utf-8")
    raw, body = split_frontmatter(text)
    assert raw["title"] == "发版回归"
    assert raw["tags"] == ["release", "testing"]
    assert raw["aliases"] == ["发布前测试", "回归"]
    assert raw["evidence"] == ["conv-1"]
    assert raw["evidence_notes"] == ["用户明确要求发版前跑回归"]
    assert "发版前必须跑全量回归" in body

    duplicate = assets.add_asset(vault_root, "rule", "  发版前必须跑全量回归 ")
    assert duplicate["created"] is False
    assert duplicate["asset_id"] == "R001"
    assert len(list((vault_root / "harness/rules").glob("R*.md"))) == 1

    second = assets.add_asset(vault_root, "rule", "禁止直接推送到 main")
    assert second["created"] is True
    assert second["asset_id"] == "R002"

    hits = memory_graph.search_memory(vault_root, "全量回归", kinds=["rule"], limit=5)
    assert any(hit["id"] == "R001" for hit in hits["hits"])


def test_asset_add_project_assets_scenario_gotcha_and_twice_flow(vault_root: Path) -> None:
    _init(vault_root)

    with pytest.raises(assets.AssetWriteError, match="项目"):
        assets.add_asset(vault_root, "gotcha", "没写项目", scenario="S0001")
    with pytest.raises(assets.AssetWriteError, match="场景编号"):
        assets.add_asset(vault_root, "gotcha", "缺场景", project="demo")

    scenario1 = assets.add_asset(
        vault_root,
        "scenario",
        "部署脚本缺少依赖时进程直接退出",
        project="demo",
        title="缺依赖启动失败",
        trigger_context="执行部署脚本且环境未安装依赖",
        expected_behavior="脚本先检查依赖并给出明确错误提示",
    )
    assert scenario1["created"] is True
    assert scenario1["asset_id"] == "S0001"
    assert scenario1["qualified_id"] == "demo/S0001"
    assert scenario1["path"] == "projects/demo/scenarios/S0001.md"
    scenario_meta, _ = split_frontmatter(
        (vault_root / "projects/demo/scenarios/S0001.md").read_text(encoding="utf-8")
    )
    assert scenario_meta["trigger_context"].startswith("执行部署脚本")
    assert scenario_meta["expected_behavior"].startswith("脚本先检查依赖")

    with pytest.raises(assets.AssetWriteError, match="场景不存在"):
        assets.add_asset(vault_root, "gotcha", "不存在的场景", project="demo", scenario="S9999")

    gotcha1 = assets.add_asset(
        vault_root,
        "gotcha",
        "忘记检查依赖导致部署脚本静默退出",
        project="demo",
        title="部署脚本静默退出",
        scenario="S0001",
    )
    assert gotcha1["created"] is True
    assert gotcha1["asset_id"] == "G001"
    assert gotcha1["qualified_id"] == "demo/G001"
    gotcha_meta, _ = split_frontmatter(
        (vault_root / "projects/demo/gotchas/G001.md").read_text(encoding="utf-8")
    )
    assert gotcha_meta["scenario"] == "S0001"
    assert "S0001" in gotcha_meta["related"]

    scenario2 = assets.add_asset(vault_root, "scenario", "第二个场景", project="demo")
    gotcha2 = assets.add_asset(
        vault_root, "gotcha", "第二个踩坑", project="demo", scenario=scenario2["asset_id"]
    )
    assert scenario2["asset_id"] == "S0002"
    assert gotcha2["asset_id"] == "G002"

    project_rule = assets.add_asset(
        vault_root, "rule", "项目内只跑单元测试", project="demo", tags=["demo"]
    )
    assert project_rule["asset_id"] == "R001"
    assert project_rule["qualified_id"] == "demo/R001"
    global_rule = assets.add_asset(vault_root, "rule", "全局规则一条")
    assert global_rule["asset_id"] == "R001"
    assert global_rule["qualified_id"] == "R001"

    found = memory_graph.search_memory(vault_root, "静默退出", kinds=["gotcha"], project="demo")
    assert any(hit["id"] == "demo/G001" for hit in found["hits"])


def test_asset_add_memory_evidence_notes_and_validation(vault_root: Path, tmp_path: Path) -> None:
    _init(vault_root)

    created = assets.add_asset(
        vault_root,
        "memory",
        "用户偏好简洁的列表汇报",
        category="preference",
        title="汇报偏好",
        aliases=["列表汇报"],
        evidence=["OBS-1"],
        evidence_notes=["OBS-1: 用户多次要求分点汇报"],
    )
    assert created["created"] is True
    assert created["asset_id"] == "M001"
    assert created["qualified_id"] == "M001"
    item = memory.list_memories(vault_root)[0]
    assert item.evidence_notes == ["OBS-1: 用户多次要求分点汇报"]

    with pytest.raises(assets.AssetWriteError, match="不支持项目"):
        assets.add_asset(vault_root, "memory", "项目内档案", project="demo")
    with pytest.raises(assets.AssetWriteError, match="YYYY-MM-DD"):
        assets.add_asset(vault_root, "rule", "坏日期", valid_from="2026/01/01")
    with pytest.raises(assets.AssetWriteError, match="不能早于"):
        assets.add_asset(vault_root, "rule", "倒置日期", valid_from="2026-02-01", valid_to="2026-01-01")
    with pytest.raises(assets.AssetWriteError, match="未知资产类型"):
        assets.add_asset(vault_root, "unknown", "正文")
    with pytest.raises(assets.AssetWriteError, match="正文不能为空"):
        assets.add_asset(vault_root, "rule", "   ")
    with pytest.raises(assets.AssetWriteError, match="置信度"):
        assets.add_asset(vault_root, "rule", "坏置信度", confidence="not-a-number")
    assets.add_asset(vault_root, "rule", "占位规则")
    with pytest.raises(assets.AssetWriteError, match="资产已存在"):
        assets.add_asset(vault_root, "rule", "显式重号", asset_id="R001")
    with pytest.raises(assets.AssetWriteError, match="资产 ID"):
        assets.add_asset(vault_root, "rule", "前缀不对", asset_id="M009")
    with pytest.raises(assets.AssetWriteError, match="vault 目录不存在"):
        assets.add_asset(tmp_path / "missing", "rule", "无目录")


def test_asset_add_over_project_path_validation(vault_root: Path) -> None:
    _init(vault_root)
    for bad in ("../evil", "a/b", "a\\b", "c:d"):
        with pytest.raises(assets.AssetWriteError, match="项目名不合法"):
            assets.add_asset(vault_root, "scenario", "坏项目", project=bad)
    with pytest.raises(assets.AssetWriteError, match="只有踩坑"):
        assets.add_asset(vault_root, "rule", "规则带场景", scenario="S0001")


# ---------------------------------------------------------------------------
# rule events
# ---------------------------------------------------------------------------


def test_rule_events_local_synced_dedupe_and_validation(app_home: Path, vault_root: Path) -> None:
    _init(vault_root)
    vault_root = vault_root.resolve()

    count = rule_events.record_surfaced(
        vault_root,
        ["R001", "R001", "", "bad id"],
        source="test.context",
    )
    assert count == 1
    local = rule_events.local_log_path(vault_root)
    assert local.is_file()
    device_id = rule_events.device_id_for_vault(vault_root)
    assert device_id.startswith("local-")
    synced = rule_events.synced_log_path(vault_root, device_id)
    assert synced.is_file()

    events = rule_events.list_events(vault_root)
    assert len(events) == 1
    assert events[0]["asset_id"] == "R001"
    assert events[0]["event"] == "surfaced"

    feedback = rule_events.record_event(
        vault_root,
        "R001",
        "failed",
        project="demo",
        task_id="task-1",
        note="规则写得太宽泛 " + "x" * 400,
        source="model",
    )
    assert len(feedback["note"]) == 240
    synced_text = synced.read_text(encoding="utf-8")
    assert "task-1" not in synced_text
    assert feedback["note"] not in synced_text
    assert "failed" in synced_text
    # 本地明细 + 同步副本同一 eid 只算一条
    assert len(rule_events.list_events(vault_root)) == 2

    # 模拟另一台设备贡献同步汇总
    other = vault_root / "usage" / "device-b.jsonl"
    other.write_text(
        json.dumps(
            {"eid": "other-1", "ts": "2099-01-01T10:00:00+08:00", "asset_id": "demo/R001",
             "event": "success", "project": "demo", "source": "mcp"},
            ensure_ascii=False,
        )
        + "\nnot-json\n",
        encoding="utf-8",
    )
    merged = rule_events.list_events(vault_root)
    assert len(merged) == 3
    assert any(item["event"] == "success" and item["asset_id"] == "demo/R001" for item in merged)
    assert len(rule_events.list_events(vault_root, asset_id="R001", event="failed")) == 1
    assert [item["event"] for item in rule_events.list_events(vault_root, limit=1)] == ["success"]

    with pytest.raises(rule_events.RuleEventError, match="不能为空"):
        rule_events.record_event(vault_root, " ", "applied")
    with pytest.raises(rule_events.RuleEventError, match="未知事件类型"):
        rule_events.record_event(vault_root, "R001", "unknown")
    with pytest.raises(rule_events.RuleEventError, match="非法字符"):
        rule_events.record_event(vault_root, "R 001", "applied")
    with pytest.raises(rule_events.RuleEventError, match="device_id"):
        rule_events.record_event(vault_root, "R001", "applied", device_id="bad/id")


def test_surfacing_entrypoints_are_opt_in_and_budget_aware(vault_root: Path) -> None:
    _init(vault_root)
    assets.add_asset(vault_root, "rule", "规则甲", tags=["alpha"])
    assets.add_asset(vault_root, "memory", "档案乙", category="profile", tags=["beta"])

    # 纯库函数默认不记事件，避免测试或内部构造产生副作用
    build_injection(vault_root, top_k=10, budget_chars=4000)
    assert rule_events.list_events(vault_root) == []

    text = build_injection(vault_root, top_k=10, budget_chars=4000, surface_source="test.inject")
    assert "规则甲" in text
    first_events = rule_events.list_events(vault_root, event="surfaced")
    assert {item["asset_id"] for item in first_events} == {"R001", "M001"}

    # 预算极小：至少索引标题能放下，只记录实际保留下来的资产
    tiny = build_injection(vault_root, top_k=10, budget_chars=200, surface_source="test.tiny")
    assert "TeamHarness" in tiny
    all_after_tiny = rule_events.list_events(vault_root, event="surfaced")
    assert len(all_after_tiny) >= len(first_events)

    payload = vault_context(vault_root, top_k=10, surface_source="test.context")
    assert payload["index"]
    assert len(rule_events.list_events(vault_root, event="surfaced")) >= len(first_events) + 2

    path = write_injection(vault_root, top_k=10, budget_chars=4000, surface_source="test.write")
    assert path.is_file()
    assert len(rule_events.list_events(vault_root, event="surfaced")) >= len(first_events) + 4


def test_events_merge_by_eid_and_ignore_corrupt_lines(tmp_path: Path) -> None:
    root = _init(tmp_path / "v")
    local = rule_events.local_log_path(root)
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text(
        json.dumps({"eid": "e1", "ts": "2026-12-28T01:00:00+08:00", "asset_id": "R001",
                    "event": "surfaced", "project": "", "source": "test"})
        + "\n{bad json\n",
        encoding="utf-8",
    )
    usage = root / "usage"
    usage.mkdir()
    (usage / "d1.jsonl").write_text(
        json.dumps({"eid": "e1", "ts": "2026-12-28T01:00:00+08:00", "asset_id": "R001",
                    "event": "surfaced", "project": "", "source": "test"})
        + "\n"
        + json.dumps({"ts": "2026-12-28T02:00:00+08:00", "asset_id": "R002",
                      "event": "applied", "project": "", "source": "mcp"})
        + "\n",
        encoding="utf-8",
    )
    events = rule_events.list_events(root)
    assert len(events) == 2
    assert events[0]["asset_id"] == "R001"
    assert events[1]["asset_id"] == "R002"
    assert len(rule_events.list_events(root, include_synced=False)) == 1


# ---------------------------------------------------------------------------
# evidence notes + consolidation
# ---------------------------------------------------------------------------


def test_consolidate_persists_evidence_notes_for_created_and_updated(vault_root: Path) -> None:
    _init(vault_root)
    obs1 = memory_graph.add_observation(
        vault_root, "用户明确说过汇报要分点", category="preference"
    )
    obs2 = memory_graph.add_observation(
        vault_root, "用户再次确认偏好分点汇报", category="preference"
    )
    llm = _FakeLLM(
        {
            "items": [
                {
                    "action": "create",
                    "category": "preference",
                    "title": "分点汇报",
                    "statement": "用户偏好分点汇报",
                    "confidence": 0.92,
                    "evidence": [obs1["id"], obs2["id"]],
                    "reason": "两次明确表达",
                }
            ]
        }
    )
    report = memory_consolidate.consolidate_memories(vault_root, llm=llm)
    assert report["ok"] is True
    assert len(report["created"]) == 1
    item = memory.list_memories(vault_root)[0]
    assert item.evidence == [obs1["id"], obs2["id"]]
    assert len(item.evidence_notes) == 2
    assert any("汇报要分点" in note for note in item.evidence_notes)
    assert "evidence_notes:" in (vault_root / item.rel_path).read_text(encoding="utf-8")

    # 无模型确定性去重也补证据摘要
    assets.add_asset(vault_root, "memory", "喜欢喝黑咖啡", category="preference")
    obs3 = memory_graph.add_observation(vault_root, "喜欢喝黑咖啡", category="preference")
    report2 = memory_consolidate.consolidate_memories(vault_root, llm=None)
    assert report2["updated"]
    coffee = next(m for m in memory.list_memories(vault_root) if "黑咖啡" in m.body)
    assert obs3["id"] in coffee.evidence
    assert any(obs3["id"] in note for note in coffee.evidence_notes)


# ---------------------------------------------------------------------------
# audit
# ---------------------------------------------------------------------------


def test_audit_detects_orphan_failing_stale_scenario_duplicate_and_deprecated(
    vault_root: Path,
) -> None:
    _init(vault_root)
    # 孤岛：无标签/别名/关联，且很久没更新
    orphan = assets.add_asset(
        vault_root,
        "rule",
        "孤立规则",
        title="孤立规则",
        updated_at="2020-01-01",
    )

    # 效果异常：两次失败
    failing = assets.add_asset(
        vault_root, "rule", "会失败的规则", tags=["alpha"], title="失败规则"
    )
    rule_events.record_event(vault_root, failing["qualified_id"], "surfaced", source="test")
    rule_events.record_event(vault_root, failing["qualified_id"], "failed", source="test")
    rule_events.record_event(vault_root, failing["qualified_id"], "scenario_fail", source="test")

    # trigger_miss / misleading / conflict
    for idx, event_name in enumerate(("trigger_miss", "misleading", "conflict"), start=1):
        added = assets.add_asset(
            vault_root, "rule", f"事件规则{idx}", tags=["events"], title=f"事件规则{idx}"
        )
        rule_events.record_event(vault_root, added["qualified_id"], event_name, source="test")

    # 过时：valid_to 临近
    assets.add_asset(
        vault_root,
        "rule",
        "即将过期的规则",
        tags=["lifecycle"],
        title="即将过期",
        valid_to="2026-12-30",
    )
    # 证据只剩 ID
    assets.add_asset(
        vault_root,
        "rule",
        "只有证据 ID 的规则",
        tags=["evidence"],
        title="证据悬空",
        evidence=["OBS-999"],
    )
    # 重复标题
    assets.add_asset(vault_root, "rule", "重复正文一", tags=["dup"], title="同名规则")
    assets.add_asset(vault_root, "rule", "重复正文二", tags=["dup"], title="同名规则")
    # 踩坑缺场景（手写绕过 writer 的强制校验）
    ensure_project(vault_root, "demo")
    _write(
        vault_root / "projects/demo/gotchas/G001.md",
        "---\ntitle: 无场景踩坑\ntags: [demo]\n---\n踩坑正文\n",
    )
    # 已失效归档跳过
    assets.add_asset(
        vault_root, "rule", "旧归档规则", tags=["old"], title="归档", status="deprecated"
    )
    # 短 ID + project 事件应归到 demo/R001
    demo_rule = assets.add_asset(
        vault_root, "rule", "项目规则", project="demo", tags=["demo"], title="项目规则"
    )
    rule_events.record_event(
        vault_root, "R001", "success", project="demo", source="test"
    )

    report = rule_health.audit_vault(vault_root, as_of="2026-12-28", orphan_days=30)
    assert report["ok"] is True
    assert report["counts"]["skipped_deprecated"] == 1
    by_id = {item["id"]: item for item in report["assets"]}
    assert orphan["asset_id"] not in by_id or by_id[orphan["asset_id"]]["health"] == "orphan"
    orphan_item = by_id[orphan["asset_id"]]
    assert orphan_item["health"] == "orphan"
    assert {"structural_orphan", "unused_orphan"} <= set(orphan_item["reasons"])

    failing_item = by_id[failing["qualified_id"]]
    assert failing_item["health"] == "review"
    assert "effect_failing" in failing_item["reasons"]
    assert failing_item["metrics"]["failed"] == 1
    assert failing_item["metrics"]["scenario_fail"] == 1

    all_reasons = {
        reason for item in report["assets"] for reason in item["reasons"]
    }
    assert {"trigger_miss", "effect_misleading", "conflict_reported", "valid_to_soon",
            "evidence_ids_only", "possible_duplicate", "missing_scenario"} <= all_reasons
    assert by_id[demo_rule["qualified_id"]]["metrics"]["success"] == 1
    assert any(
        item["id"] == "demo/G001" and item["health"] == "review" for item in report["assets"]
    )
    # 文本报告也能渲染
    rendered = rule_health.render_audit_report(report, limit=5)
    assert "资产健康度审计" in rendered and "待复核" in rendered


def test_audit_handles_empty_deprecated_and_broken_files(vault_root: Path, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="vault 目录不存在"):
        rule_health.audit_vault(tmp_path / "missing")

    root = _init(vault_root)
    report = rule_health.audit_vault(root)
    assert report["counts"]["total"] == 0
    assert "没有需要关注的资产" in rule_health.render_audit_report(report)

    _write(root / "harness/rules/R001.md", "---\n: [broken\n---\n坏 frontmatter\n")
    rule_events.record_event(root, "R999", "applied", source="test")
    report2 = rule_health.audit_vault(root, orphan_days=999999, review_days=999999)
    assert report2["counts"]["total"] == 1
    assert report2["unmatched_event_assets"] == ["R999"]
    assert report2["assets"][0]["id"] == "R001"
    assert report2["assets"][0]["metadata_status"] == "confirmed"


def test_skill_template_and_materialize_source(vault_root: Path) -> None:
    _init(vault_root)
    skill = vault_root / CURATION_SKILL_RELPATH
    assert skill.is_file()
    content = skill.read_text(encoding="utf-8")
    assert "name: vault-curation" in content
    assert "asset_add" in content and "rule_feedback" in content
    assert "harness/rules" in content and "harness/memory" in content
    # ensure_layout 不覆盖用户修改过的 skill
    skill.write_text("自定义 skill\n", encoding="utf-8")
    ensure_layout(vault_root, account="alice")
    assert skill.read_text(encoding="utf-8") == "自定义 skill\n"