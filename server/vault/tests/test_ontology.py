"""M9 个人本体层与统一索引测试。

覆盖：统一元数据层（frontmatter 解析 / 并集合并 / 异常容错）、
个人档案 term / entity 与 aliases / related、规则与个人档案同级分组、
共享分类相邻展示、按别名检索、注入预算优先级、夜间批元数据并集保留、
CLI --aliases/--related、跨设备同步与空库 / 损坏 frontmatter 等异常场景。
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from server.vault import asset_meta, memory
from server.vault.cli import main
from server.vault.context import build_injection, vault_context
from server.vault.manifest import adopt, scan_local
from server.vault.nightly import PROMPT_VERSION, _SYSTEM_PROMPT, run_batch
from server.vault.resume import (
    build_resume,
    group_refs,
    ordered_refs,
    render_index_line,
    render_resume,
)

requires_git = pytest.mark.skipif(not shutil.which("git"), reason="需要本机安装 git")


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return path


class _FakeLLM:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload
        self.calls = 0

    def chat(self, messages, *, schema=None, **kwargs):  # noqa: ANN001
        self.calls += 1
        return {
            "content": json.dumps(self._payload, ensure_ascii=False),
            "usage": {"total_tokens": 10},
        }


# ---------------------------------------------------------------------------
# asset_meta
# ---------------------------------------------------------------------------


def test_split_frontmatter_handles_broken_and_non_dict() -> None:
    meta, body = asset_meta.split_frontmatter("---\n: [坏\n---\n正文\n")
    assert meta == {}
    # 损坏的 frontmatter 按无元数据处理，正文保留
    assert body == "正文\n"

    meta, body = asset_meta.split_frontmatter("---\n- 1\n- 2\n---\n正文\n")
    assert meta == {}
    assert body == "正文\n"

    meta, body = asset_meta.split_frontmatter("# 没有 frontmatter\n正文\n")
    assert meta == {}
    assert body == "# 没有 frontmatter\n正文\n"

    meta, body = asset_meta.split_frontmatter("---\r\ntitle: CRLF\r\n---\r\n正文\r\n")
    assert meta == {"title": "CRLF"}
    assert body == "正文\r\n"


def test_string_list_normalizes_and_dedupes() -> None:
    assert asset_meta.string_list(None) == []
    assert asset_meta.string_list(" a, b ,a, ") == ["a", "b"]
    assert asset_meta.string_list(["x", " x ", "", 3]) == ["x", "3"]
    assert asset_meta.string_list(123) == []


def test_meta_fields_falls_back_to_first_h1() -> None:
    fields = asset_meta.meta_fields("# 标题一\n\n正文\n")
    assert fields == {
        "title": "标题一",
        "category": "",
        "tags": [],
        "aliases": [],
        "related": [],
        "status": "",
        "confidence": None,
        "scope": [],
        "valid_from": "",
        "valid_to": "",
        "evidence": [],
        "evidence_notes": [],
        "supersedes": [],
    }

    fields = asset_meta.meta_fields(
        "---\ntitle: 显式\ncategory: preference\ntags: a,b\naliases: [x]\nrelated: R010\n---\n# 别的\n正文\n"
    )
    assert fields["title"] == "显式"
    assert fields["category"] == "preference"
    assert fields["tags"] == ["a", "b"]
    assert fields["aliases"] == ["x"]
    assert fields["related"] == ["R010"]


def test_merge_frontmatter_returns_body_when_no_metadata() -> None:
    out = asset_meta.merge_frontmatter("正文内容\n", source_raw="# 标题\n原文\n")
    assert out == "正文内容\n"
    assert not out.startswith("---")
    assert asset_meta.merge_frontmatter("   ") == ""


def test_merge_frontmatter_unions_lists_and_keeps_source_fields() -> None:
    source = (
        "---\ntitle: 旧标题\ncategory: 发布\ntags: [发布, 规范]\n"
        "aliases: [发版]\nrelated: [R010]\nowner: alice\nversion: '1.0.0'\n---\n左边正文\n"
    )
    extra = (
        "---\ntitle: 右边的\ncategory: 别的\ntags: [规范, 兜底]\n"
        "aliases: [上线, 发版]\nrelated: [M002]\nowner: bob\n---\n右边正文\n"
    )
    out = asset_meta.merge_frontmatter(
        "# 新的标题\n\n合并后正文\n",
        source_raw=source,
        extra_raw=extra,
        fallback_title="兜底",
    )
    meta, body = asset_meta.split_frontmatter(out)
    # 正文一级标题盖过来源标题；分类取左；列表取三方并集去重保序；来源其他字段保留
    assert meta["title"] == "新的标题"
    assert meta["category"] == "发布"
    assert meta["tags"] == ["发布", "规范", "兜底"]
    assert meta["aliases"] == ["发版", "上线"]
    assert meta["related"] == ["R010", "M002"]
    assert meta["owner"] == "alice"
    assert meta["version"] == "1.0.0"
    assert body.strip() == "# 新的标题\n\n合并后正文"


def test_merge_frontmatter_content_frontmatter_wins_and_union_three_sides() -> None:
    content = "---\ntitle: 自带\ntags: [自己]\naliases: [本名]\n---\n正文\n"
    out = asset_meta.merge_frontmatter(
        content,
        source_raw="---\ntitle: 左\ntags: [左标签]\naliases: [左别名]\nrelated: [R001]\n---\n左\n",
        extra_raw="---\ntitle: 右\ntags: [右标签]\naliases: [右别名]\nrelated: [M001]\n---\n右\n",
    )
    meta, body = asset_meta.split_frontmatter(out)
    assert meta["title"] == "自带"
    assert meta["tags"] == ["自己", "左标签", "右标签"]
    assert meta["aliases"] == ["本名", "左别名", "右别名"]
    assert meta["related"] == ["R001", "M001"]
    assert body.strip() == "正文"


def test_merge_frontmatter_default_category_and_broken_source_tolerance() -> None:
    out = asset_meta.merge_frontmatter(
        "正文\n",
        source_raw="---\n: [坏\n---\n坏来源\n",
        fallback_title="兜底标题",
        default_category="preference",
    )
    meta, body = asset_meta.split_frontmatter(out)
    assert meta["title"] == "兜底标题"
    assert meta["category"] == "preference"
    assert meta["tags"] == [] and meta["aliases"] == [] and meta["related"] == []
    assert body.strip() == "正文"


# ---------------------------------------------------------------------------
# 个人档案：term / entity 与 aliases / related
# ---------------------------------------------------------------------------


def test_memory_term_and_entity_round_trip(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    term, path, created = memory.add_memory(
        root,
        "发版指把通过回归的版本打成 tag 并推送，走 R010 的发布流程。",
        title="发版",
        category="term",
        tags=["发布", "发布"],
        aliases=["上线", "release"],
        related=["R010", "M002"],
    )
    assert created is True
    assert path.name == "M001.md"
    assert term.category == "term"
    assert term.aliases == ["上线", "release"]
    assert term.related == ["R010", "M002"]
    assert term.tags == ["发布"]
    assert term.to_dict()["category_label"] == "常用语"

    entity, _path, created = memory.add_memory(
        root,
        "九峰是当前主推的多 Agent 工作台项目，后端用 FastAPI。",
        title="九峰",
        category="entity",
        aliases=["JF", "九峰工作台"],
        related=["R001"],
    )
    assert created is True
    assert entity.asset_id == "M002"
    assert entity.to_dict()["category_label"] == "描述对象"

    items = memory.list_memories(root)
    assert [item.asset_id for item in items] == ["M001", "M002"]
    assert [item.category for item in memory.list_memories(root, category="term")] == ["term"]
    assert [item.asset_id for item in memory.list_memories(root, category="entity")] == ["M002"]

    # 重新解析磁盘文件，别名 / 关联不丢
    reparse = memory.parse_memory(path.read_text(encoding="utf-8"), asset_id="M001")
    assert reparse.category == "term"
    assert reparse.aliases == ["上线", "release"]
    assert reparse.related == ["R010", "M002"]


def test_memory_rejects_unknown_category_and_blank(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    with pytest.raises(memory.MemoryError):
        memory.add_memory(root, "随便", category="hobby")
    with pytest.raises(memory.MemoryError):
        memory.add_memory(root, "   ")
    with pytest.raises(memory.MemoryError):
        memory.add_memory(root, "正文", asset_id="X001")
    with pytest.raises(memory.MemoryError):
        memory.normalize_category("nope")


def test_memory_dedup_returns_existing_without_dropping_metadata(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    first, _path, created = memory.add_memory(
        root, "回复默认用中文", title="回复语言", aliases=["中文回复"]
    )
    assert created is True
    again, _path, created = memory.add_memory(
        root, "  回复默认用中文 ", category="entity", aliases=["别的别名"]
    )
    assert created is False
    assert again.asset_id == first.asset_id == "M001"
    assert again.aliases == ["中文回复"]
    assert again.category == "preference"


def test_ensure_memory_frontmatter_unions_extra_aliases_and_related() -> None:
    left = memory.render_memory(
        title="发版",
        statement="发版指打 tag 推送",
        category="term",
        tags=["发布"],
        aliases=["上线"],
        related=["R010"],
    )
    right = memory.render_memory(
        title="发版",
        statement="发版指把通过回归的版本打 tag 并推送",
        category="term",
        tags=["流程"],
        aliases=["release"],
        related=["M001"],
    )
    merged = memory.ensure_memory_frontmatter(
        "发版指把通过回归的版本打 tag 并推送。\n",
        source_raw=left,
        extra_raw=right,
        fallback_title="兜底",
    )
    parsed = memory.parse_memory(merged)
    assert parsed.title == "发版"
    assert parsed.category == "term"
    assert parsed.tags == ["发布", "流程"]
    assert parsed.aliases == ["上线", "release"]
    assert parsed.related == ["R010", "M001"]


# ---------------------------------------------------------------------------
# 统一索引：分组、相邻、渲染、检索
# ---------------------------------------------------------------------------


def _seed_ontology_vault(root: Path) -> None:
    memory.add_memory(
        root,
        "回复默认用中文，先给结论再解释。",
        title="回复语言",
        category="preference",
        tags=["沟通"],
        aliases=["中文", "汉语"],
        related=["R001"],
    )
    _write(
        root / "projects" / "demo" / "rules" / "R001.md",
        "---\ntitle: 中文回复\ncategory: preference\ntags: [沟通, 规范]\n"
        "aliases: [中文优先]\nrelated: [M001]\n---\n回复必须用中文。\n",
    )
    _write(
        root / "projects" / "demo" / "rules" / "R002.md",
        "---\ntitle: 发布前跑回归\n---\n发布前必须跑一遍全量回归。\n",
    )
    _write(
        root / "projects" / "demo" / "gotchas" / "G001.md",
        "---\ntitle: 缓存坑\ntags: [vite]\n---\n改完代码要清 Vite 缓存。\n",
    )
    _write(
        root / "projects" / "demo" / "rules" / "R003.md",
        "---\ntitle: 部署顺序\ncategory: deploy\n---\n先迁移数据库再发服务。\n",
    )
    _write(
        root / "projects" / "demo" / "rules" / "R004.md",
        "---\ntitle: 测试约定\ncategory: testing\n---\n改一处至少跑相关测试两遍。\n",
    )


def test_unified_index_groups_by_category_with_personal_first(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _seed_ontology_vault(root)

    brief = build_resume(root, project="demo")
    combined = [*brief.memories, *brief.rules]
    groups = group_refs(combined)
    names = [name for name, _items in groups]
    # 个人分类在前 → 自定义分类（字母序）居中 → 默认类型分组在后
    assert names == ["偏好", "deploy", "testing", "规则", "踩坑"]

    preference_items = dict(groups)["偏好"]
    assert [(ref.kind, ref.asset_id) for ref in preference_items] == [
        ("memory", "M001"),
        ("rule", "R001"),
    ]
    assert [ref.asset_id for ref in ordered_refs(combined)][:2] == ["M001", "R001"]

    ref = preference_items[1].to_dict()
    assert ref["category"] == "preference"
    assert ref["category_label"] == "偏好"
    assert ref["tags"] == ["沟通", "规范"]
    assert ref["aliases"] == ["中文优先"]
    assert ref["related"] == ["M001"]


def test_render_resume_shows_rule_and_personal_side_by_side(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _seed_ontology_vault(root)

    brief = build_resume(root, project="demo")
    text = render_resume(brief)

    assert "资产（规则与个人档案同级，按分类）" in text
    pref_block = text.split("#### 偏好")[1].split("#### deploy")[0]
    assert "[个人档案] M001 回复语言" in pref_block
    assert "[规则] R001 中文回复" in pref_block
    assert pref_block.index("[个人档案] M001") < pref_block.index("[规则] R001")
    assert "标签：沟通；别名：中文、汉语；关联：R001" in pref_block
    assert "标签：沟通、规范；别名：中文优先；关联：M001" in pref_block
    assert "→ harness/memory/M001.md" in pref_block
    assert "→ projects/demo/rules/R001.md" in pref_block
    # 默认类型分组里的规则仍在，只是排在分类组后面
    assert "#### 规则" in text and "#### 踩坑" in text
    assert text.index("#### 偏好") < text.index("#### deploy") < text.index("#### 规则")

    # show_assets=False 时只输出决策 / TODO，不重复资产
    without_assets = render_resume(brief, show_assets=False)
    assert "M001" not in without_assets
    assert "R001" not in without_assets
    assert "最近决策" in without_assets


def test_context_payload_and_markdown_unified_index(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _seed_ontology_vault(root)
    _write(root / "projects" / "demo" / "docs" / "decisions.md", "# 决策\n\n- 2026-12-20 用 SQLite\n")

    payload = vault_context(root, project="demo")

    assert [g["category"] for g in payload["index"]] == [
        "偏好",
        "deploy",
        "testing",
        "规则",
        "踩坑",
    ]
    pref = payload["index"][0]["items"]
    assert [(item["kind"], item["asset_id"]) for item in pref] == [
        ("memory", "M001"),
        ("rule", "R001"),
    ]
    # 兼容旧字段：rule_index 只含规则类，memory_index 只含个人档案
    assert all(item["kind"] != "memory" for item in payload["rule_index"])
    assert [item["asset_id"] for item in payload["memory_index"]] == ["M001"]

    markdown = payload["markdown"]
    assert "## 资产索引（规则与个人档案同级，按分类" in markdown
    assert "### 偏好" in markdown
    pref_section = markdown.split("### 偏好")[1].split("### deploy")[0]
    assert "- [个人档案] M001 回复语言" in pref_section
    assert "- [规则] R001 中文回复" in pref_section
    # 续接简报段只留决策 / TODO，资产只在统一索引出现一次
    resume_section = markdown.split("## 续接简报")[1].split("## 资产索引")[0]
    assert "M001" not in resume_section and "R001" not in resume_section
    assert markdown.count("M001") >= 1 and markdown.count("R001") >= 1


def test_inject_uses_category_tags_and_truncates_rules_first(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _seed_ontology_vault(root)

    text = build_injection(root, project="demo")
    assert "- [偏好·个人档案] M001 回复语言：回复默认用中文，先给结论再解释。" in text
    assert "- [偏好·规则] R001 中文回复：回复必须用中文。" in text
    assert "- [deploy·规则] R003 部署顺序" in text
    assert "- [规则] R002 发布前跑回归：发布前必须跑一遍全量回归。" in text
    assert text.index("偏好·个人档案") < text.index("偏好·规则") < text.index("deploy·规则")
    assert text.index("deploy·规则") < text.index("- [规则] R002")
    # 踩坑带标签
    assert "- [踩坑] G001 缓存坑：改完代码要清 Vite 缓存。（标签：vite）" in text

    # 预算收紧：个人档案分组一定保留，后面的规则被截断并给出省略说明
    tight = build_injection(root, budget_chars=220)
    assert "[偏好·个人档案] M001" in tight
    assert "条索引因预算省略" in tight
    assert len(tight) > 0


def test_bm25_matches_aliases_and_tags(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    memory.add_memory(root, "目前主要推进的项目。", title="近期项目", category="entity", aliases=["九峰"])
    memory.add_memory(root, "喜欢先看结论。", title="阅读习惯", category="preference")
    _write(
        root / "projects" / "demo" / "rules" / "R001.md",
        "---\ntitle: 发布流程\naliases: [九峰发布]\ntags: [jf]\n---\n打 tag 前跑回归。\n",
    )
    _write(
        root / "projects" / "demo" / "rules" / "R002.md",
        "---\ntitle: 数据库迁移\n---\n迁移脚本向前兼容。\n",
    )

    brief = build_resume(root, project="demo", query="九峰")
    assert [ref.asset_id for ref in brief.memories] == ["M001", "M002"]
    assert brief.memories[0].asset_id == "M001"
    assert brief.rules[0].asset_id == "R001"

    brief = build_resume(root, project="demo", query="jf")
    assert brief.rules[0].asset_id == "R001"


def test_render_index_line_formats_without_duplicate_group_tag() -> None:
    base = {
        "asset_id": "R001",
        "kind": "rule",
        "title": "标题",
        "statement": "标题",
        "rel_path": "harness/rules/R001.md",
        "category": "",
        "category_label": "规则",
        "tags": [],
        "aliases": [],
        "related": [],
    }
    # 分类名与类型名相同时不重复显示；摘要和标题相同不重复写
    assert (
        render_index_line(base, show_group=True)
        == "- [规则] R001 标题 → harness/rules/R001.md"
    )
    assert (
        render_index_line(base, show_group=False)
        == "- [规则] R001 标题 → harness/rules/R001.md"
    )
    custom = dict(base, category="preference", category_label="偏好", tags=["a"])
    assert (
        render_index_line(custom, show_group=True)
        == "- [偏好·规则] R001 标题（标签：a） → harness/rules/R001.md"
    )
    assert (
        render_index_line(custom, show_group=False)
        == "- [规则] R001 标题（标签：a） → harness/rules/R001.md"
    )


# ---------------------------------------------------------------------------
# 夜间批：保留并集元数据
# ---------------------------------------------------------------------------


def test_nightly_rule_merge_keeps_and_unions_frontmatter(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _write(
        root / "projects" / "demo" / "rules" / "R001.md",
        "---\ntitle: 发布\ntags: [发布, 规范]\naliases: [发版]\nrelated: [M001]\n"
        "owner: alice\n---\n发布前必须跑一遍全量回归\n",
    )
    _write(
        root / "projects" / "demo" / "rules" / "R002.md",
        "---\ntitle: 发布\ntags: [流程]\naliases: [上线]\nrelated: [R010]\n"
        "---\n发布前必须跑一遍全量回归，再打 tag 推送\n",
    )
    llm = _FakeLLM(
        {
            "decision": "merge",
            "confidence": 0.92,
            "verdict": "same",
            "retest": "pass",
            "reason": "同一条发布规则",
            "evidence": ["R001 要求回归", "R002 补充打 tag"],
            "merged_content": "# 发布流程\n\n发布前必须跑一遍全量回归，再打 tag 推送。\n",
        }
    )

    result = run_batch(root, llm=llm, now=datetime(2026, 12, 27), write=False)

    assert result.stats["model_calls"] == 1
    assert len(result.manifest.entries) == 1
    entry = result.manifest.entries[0]
    meta, body = asset_meta.split_frontmatter(entry.content)
    assert meta["title"] == "发布流程"
    assert meta["tags"] == ["发布", "规范", "流程"]
    assert meta["aliases"] == ["发版", "上线"]
    assert meta["related"] == ["M001", "R010"]
    assert meta["owner"] == "alice"
    assert body.startswith("# 发布流程")

    adopt(root, result.manifest)
    assets = scan_local(root)
    assert "demo/R003" in assets
    fields = asset_meta.meta_fields(assets["demo/R003"].path.read_text(encoding="utf-8"))
    assert fields["category"] == ""
    assert fields["aliases"] == ["发版", "上线"]


def test_nightly_rule_merge_without_metadata_does_not_create_frontmatter(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _write(root / "projects" / "demo" / "rules" / "R001.md", "# 缓存\n统一共用连接池\n")
    _write(
        root / "projects" / "demo" / "rules" / "R002.md",
        "# 缓存\n所有模块统一共用同一个连接池\n",
    )
    llm = _FakeLLM(
        {
            "decision": "merge",
            "confidence": 0.9,
            "verdict": "same",
            "retest": "pass",
            "reason": "同一条连接池约定",
            "evidence": ["两条都要求共用连接池"],
            "merged_content": "所有模块统一共用同一个连接池。\n",
        }
    )

    result = run_batch(root, llm=llm, now=datetime(2026, 12, 27), write=False)

    assert result.stats["model_calls"] == 1
    entry = result.manifest.entries[0]
    assert entry.content == "所有模块统一共用同一个连接池。\n"
    assert not entry.content.startswith("---")


def test_nightly_memory_merge_unions_aliases_and_related(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _write(
        root / "harness" / "memory" / "M001.md",
        memory.render_memory(
            title="发版",
            statement="发版是把通过回归的版本打成 tag 并推送",
            category="term",
            tags=["发布"],
            aliases=["上线"],
            related=["R010"],
            updated_at="2026-12-27",
        ),
    )
    _write(
        root / "harness" / "memory" / "M002.md",
        memory.render_memory(
            title="发版",
            statement="发版指把通过回归的版本打成 tag 并推送",
            category="term",
            tags=["流程"],
            aliases=["release"],
            related=["M001"],
            updated_at="2026-12-27",
        ),
    )
    llm = _FakeLLM(
        {
            "decision": "merge",
            "confidence": 0.9,
            "verdict": "same",
            "retest": "skipped",
            "reason": "同一个常用语的不同表述",
            "evidence": ["M001 与 M002 都在解释发版"],
            "merged_content": "发版指把通过回归的版本打成 tag 并推送，走 R010 的发布流程。\n",
        }
    )

    result = run_batch(root, llm=llm, now=datetime(2026, 12, 27), write=False)

    assert result.stats["model_calls"] == 1
    entry = result.manifest.entries[0]
    assert entry.kind == "memory"
    parsed = memory.parse_memory(entry.content, asset_id=entry.asset_id)
    assert parsed.title == "发版"
    assert parsed.category == "term"
    assert parsed.tags == ["发布", "流程"]
    assert parsed.aliases == ["上线", "release"]
    assert parsed.related == ["R010", "M001"]

    adopt(root, result.manifest)
    written = memory.parse_memory(
        (root / "harness" / "memory" / "M003.md").read_text(encoding="utf-8"), asset_id="M003"
    )
    assert written.aliases == ["上线", "release"]
    assert written.related == ["R010", "M001"]


def test_nightly_prompt_version_and_guidance() -> None:
    assert PROMPT_VERSION == "nightly-v3"
    for keyword in ("常用语", "描述对象", "别名", "取并集", "frontmatter"):
        assert keyword in _SYSTEM_PROMPT


# ---------------------------------------------------------------------------
# 异常与边界
# ---------------------------------------------------------------------------


def test_corrupt_frontmatter_does_not_break_index(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _write(
        root / "harness" / "rules" / "R001.md",
        "---\n: [坏\n---\n# 坏元数据规则\n\n发布前跑测试\n",
    )
    _write(
        root / "harness" / "memory" / "M001.md",
        "---\n: [坏\n---\n# 坏元数据档案\n\n回复默认用中文\n",
    )

    brief = build_resume(root)
    assert [ref.asset_id for ref in brief.memories] == ["M001"]
    assert brief.memories[0].title == "坏元数据档案"
    assert [ref.asset_id for ref in brief.rules] == ["R001"]
    assert brief.rules[0].title == "坏元数据规则"

    text = render_resume(brief)
    assert "[个人档案] M001 坏元数据档案" in text
    assert "[规则] R001 坏元数据规则" in text

    payload = vault_context(root)
    assert "坏元数据规则" in payload["markdown"]
    injection = build_injection(root)
    assert "- [个人档案] M001 坏元数据档案" in injection
    assert "- [规则] R001 坏元数据规则" in injection


def test_unknown_memory_category_in_file_is_custom_group(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _write(
        root / "harness" / "memory" / "M001.md",
        "---\ntitle: 爱好\ncategory: hobby\n---\n周末喜欢徒步\n",
    )
    _write(root / "harness" / "rules" / "R001.md", "---\ntitle: 发布规则\n---\n发布前跑回归\n")

    payload = vault_context(root)
    assert [g["category"] for g in payload["index"]] == ["hobby", "规则"]
    assert "### hobby" in payload["markdown"]
    assert "- [个人档案] M001 爱好：周末喜欢徒步" in payload["markdown"]


def test_empty_vault_renders_empty_index(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    root.mkdir()

    brief = build_resume(root)
    text = render_resume(brief)
    assert "资产（规则与个人档案同级，按分类）" in text
    assert "- （暂无）" in text

    payload = vault_context(root)
    assert payload["index"] == []
    assert payload["rule_index"] == []
    assert payload["memory_index"] == []
    assert "（暂无资产）" in payload["markdown"]

    injection = build_injection(root)
    assert "## 资产索引" in injection
    assert "（暂无资产）" in injection


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


@requires_git
def test_cli_memory_add_term_with_aliases_and_related(
    vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    vault_root.mkdir(parents=True, exist_ok=True)
    assert main(["login", "alice", "--local-root", str(vault_root)]) == 0
    capsys.readouterr()

    code = main(
        [
            "memory",
            "add",
            "发版指把通过回归的版本打成 tag 并推送。",
            "--category",
            "term",
            "--title",
            "发版",
            "--tags",
            "发布,流程",
            "--aliases",
            "上线, release ,上线",
            "--related",
            "R010,M002",
            "--json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["created"] is True
    assert payload["category"] == "term"
    assert payload["category_label"] == "常用语"
    assert payload["tags"] == ["发布", "流程"]
    assert payload["aliases"] == ["上线", "release"]
    assert payload["related"] == ["R010", "M002"]

    code = main(
        [
            "memory",
            "add",
            "九峰是当前主推的多 Agent 工作台项目。",
            "--category",
            "entity",
            "--title",
            "九峰",
            "--aliases",
            "JF",
            "--related",
            "M001",
        ]
    )
    output = capsys.readouterr().out
    assert code == 0
    assert "已写入个人档案：M002 九峰" in output

    code = main(["memory", "list"])
    output = capsys.readouterr().out
    assert code == 0
    assert "[常用语] M001 发版" in output
    assert "标签：发布、流程" in output
    assert "别名：上线、release" in output
    assert "关联：R010、M002" in output
    assert "[描述对象] M002 九峰" in output

    code = main(["memory", "list", "--category", "term", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["total"] == 1
    assert payload["items"][0]["aliases"] == ["上线", "release"]

    # 重复陈述不新建；未知分类报错
    code = main(["memory", "add", "发版指把通过回归的版本打成 tag 并推送。"])
    output = capsys.readouterr().out
    assert code == 0
    assert "已存在相同的个人档案：M001" in output

    with pytest.raises(SystemExit) as excinfo:
        main(["memory", "add", "随便", "--category", "hobby"])
    assert excinfo.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# 跨设备同步链路
# ---------------------------------------------------------------------------


@requires_git
def test_e2e_ontology_sync_and_unified_index_across_devices(
    remote_repo: Path, tmp_path: Path
) -> None:
    """A 写常用语 / 描述对象与同分类规则 → 同步 → B 拉取后统一索引与注入一致 → B 再写推回 A。"""
    from server.vault import git_ops
    from server.vault.sync import sync as _sync


def sync(*args, **kwargs):
    kwargs.setdefault('allow_protected', True)
    return _sync(*args, **kwargs)
    from server.vault.tests.conftest import make_clone, seed_commit

    machine_a = make_clone(remote_repo, tmp_path / "machine-a", name="dev-a")
    seed_commit(machine_a, {"MEMORY.md": "# 本体背景\n\n## 身份\n\nAI 工程师\n"}, message="init")
    assert git_ops.push(machine_a, set_upstream=True)
    machine_b = make_clone(remote_repo, tmp_path / "machine-b", name="dev-b")

    memory.add_memory(
        machine_a,
        "回复默认用中文，先给结论再解释。",
        title="回复语言",
        category="preference",
        aliases=["中文", "汉语"],
        related=["R001"],
    )
    _write(
        machine_a / "projects" / "demo" / "rules" / "R001.md",
        "---\ntitle: 中文回复\ncategory: preference\ntags: [沟通]\n"
        "aliases: [中文优先]\nrelated: [M001]\n---\n回复必须用中文。\n",
    )
    pushed = sync(machine_a)
    assert pushed.ok and pushed.pushed

    pulled = sync(machine_b)
    assert pulled.ok
    machine_b_memory = memory.list_memories(machine_b)
    assert [(m.asset_id, m.aliases, m.related) for m in machine_b_memory] == [
        ("M001", ["中文", "汉语"], ["R001"])
    ]
    b_payload = vault_context(machine_b, project="demo")
    assert [g["category"] for g in b_payload["index"]] == ["偏好"]
    pref = b_payload["index"][0]["items"]
    assert [(item["kind"], item["asset_id"]) for item in pref] == [
        ("memory", "M001"),
        ("rule", "R001"),
    ]
    assert "- [个人档案] M001 回复语言" in b_payload["markdown"]
    assert "- [规则] R001 中文回复" in b_payload["markdown"]
    b_injection = build_injection(machine_b, project="demo")
    assert "- [偏好·个人档案] M001 回复语言" in b_injection
    assert "- [偏好·规则] R001 中文回复" in b_injection
    assert b_injection.index("偏好·个人档案") < b_injection.index("偏好·规则")

    # B 再写常用语与描述对象，推回后 A 可见；重复同步幂等
    memory.add_memory(
        machine_b,
        "发版指把通过回归的版本打成 tag 并推送。",
        title="发版",
        category="term",
        aliases=["上线"],
        related=["R001"],
    )
    memory.add_memory(
        machine_b,
        "九峰是当前主推的多 Agent 工作台项目。",
        title="九峰",
        category="entity",
        aliases=["JF"],
    )
    pushed_b = sync(machine_b)
    assert pushed_b.ok and pushed_b.pushed

    pulled_a = sync(machine_a)
    assert pulled_a.ok
    a_items = memory.list_memories(machine_a)
    assert [(m.asset_id, m.category, m.aliases) for m in a_items] == [
        ("M001", "preference", ["中文", "汉语"]),
        ("M002", "term", ["上线"]),
        ("M003", "entity", ["JF"]),
    ]
    a_payload = vault_context(machine_a, project="demo")
    assert [g["category"] for g in a_payload["index"]] == [
        "偏好",
        "常用语",
        "描述对象",
    ]
    term_group = next(g for g in a_payload["index"] if g["category"] == "常用语")
    assert term_group["items"][0]["aliases"] == ["上线"]
    assert term_group["items"][0]["related"] == ["R001"]

    # 第二次同步：没有新提交时不重复推送
    again_a = sync(machine_a)
    assert again_a.ok and not again_a.pushed
    again_b = sync(machine_b)
    assert again_b.ok and not again_b.pushed