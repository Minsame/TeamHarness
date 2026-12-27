"""续接简报（resume）测试：文档解析、时间过滤、规则排序与渲染。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from server.vault.resume import (
    build_resume,
    identity_excerpt,
    parse_decisions,
    parse_since,
    parse_todos,
    render_resume,
)


def _seed(root: Path, rel: str, content: str) -> Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


# ---------------------------------------------------------------------------
# since 解析
# ---------------------------------------------------------------------------


def test_parse_since_empty_returns_none() -> None:
    assert parse_since("") is None


def test_parse_since_days_and_weeks() -> None:
    now = datetime(2026, 12, 26, 10, 0, 0)
    assert parse_since("7d", now=now).isoformat() == "2026-12-19"
    assert parse_since("2w", now=now).isoformat() == "2026-12-12"


def test_parse_since_iso_date() -> None:
    assert parse_since("2026-12-01").isoformat() == "2026-12-01"


def test_parse_since_invalid_raises() -> None:
    with pytest.raises(ValueError):
        parse_since("last-week")


# ---------------------------------------------------------------------------
# 决策解析
# ---------------------------------------------------------------------------


def test_parse_decisions_supports_headings_and_bullets() -> None:
    text = """# 决策记录

## 2026-12-20 决定用 SQLite 存索引
补充说明不算条目

- 2026-12-18 发布走 tag 而不是分支
- [2026-12-15] 客户端只读本机磁盘
- 没有日期的决策

### 背景
"""
    items = parse_decisions(text, source="projects/demo/docs/decisions.md")

    texts = [(d.date, d.text) for d in items]
    assert ("2026-12-20", "决定用 SQLite 存索引") in texts
    assert ("2026-12-18", "发布走 tag 而不是分支") in texts
    assert ("2026-12-15", "客户端只读本机磁盘") in texts
    assert ("", "没有日期的决策") in texts
    # 一级标题、补充说明段落都不是决策
    assert all("补充说明" not in d.text for d in items)
    # 有日期的按日期倒序排在前面，无日期的跟在后面
    assert items[0].date == "2026-12-20"
    assert items[-1].date == ""
    assert items[-1].text == "没有日期的决策"


def test_parse_decisions_skips_placeholders() -> None:
    items = parse_decisions("# 决策记录\n\n- （暂无）\n- TODO\n")

    assert items == []


def test_parse_decisions_dedupes_identical_lines() -> None:
    items = parse_decisions("- 2026-12-20 同一条\n- 2026-12-20 同一条\n")

    assert len(items) == 1


def test_parse_decisions_filters_by_since_but_keeps_undated() -> None:
    text = "- 2026-12-01 旧决策\n- 2026-12-20 新决策\n- 没有日期\n"
    since = parse_since("7d", now=datetime(2026, 12, 26))

    items = parse_decisions(text, since=since)

    assert [d.text for d in items] == ["新决策", "没有日期"]


# ---------------------------------------------------------------------------
# 待办解析
# ---------------------------------------------------------------------------


def test_parse_todos_counts_open_and_done() -> None:
    text = """# 待办

- [ ] 补迁移脚本
- [x] 建表
- [ ] 2026-12-24 写回归用例
- 普通列表不是待办
"""
    open_items, done = parse_todos(text)

    assert done == 1
    assert [t.text for t in open_items] == ["补迁移脚本", "写回归用例"]
    assert open_items[1].date == "2026-12-24"


def test_parse_todos_filters_by_since() -> None:
    text = "- [ ] 2026-11-01 陈旧待办\n- [ ] 2026-12-25 近期待办\n- [ ] 无日期待办\n"
    since = parse_since("7d", now=datetime(2026, 12, 26))

    open_items, _done = parse_todos(text, since=since)

    assert [t.text for t in open_items] == ["近期待办", "无日期待办"]


# ---------------------------------------------------------------------------
# 本体背景
# ---------------------------------------------------------------------------


def test_identity_excerpt_strips_title_and_blockquote(vault_root: Path) -> None:
    _seed(
        vault_root,
        "MEMORY.md",
        "# 本体背景\n\n> 模板说明\n\n我是后端工程师，主要用 Python。\n",
    )

    excerpt = identity_excerpt(vault_root)

    assert "我是后端工程师" in excerpt
    assert "模板说明" not in excerpt
    assert not excerpt.startswith("# ")


def test_identity_excerpt_truncates(vault_root: Path) -> None:
    _seed(vault_root, "MEMORY.md", "# 背景\n\n" + "很长" * 500 + "\n")

    excerpt = identity_excerpt(vault_root, max_chars=50)

    assert "已截断" in excerpt
    assert len(excerpt) < 200


# ---------------------------------------------------------------------------
# 组装与排序
# ---------------------------------------------------------------------------


def _seed_demo_project(root: Path) -> None:
    _seed(
        root,
        "MEMORY.md",
        "# 本体背景\n\n我是 AI 工程师，主要写 Python 与 FastAPI。\n",
    )
    _seed(
        root,
        "projects/demo/rules/R001.md",
        "---\ntitle: 发布前跑全量\n---\n发布前必须跑一遍全量回归\n",
    )
    _seed(
        root,
        "projects/demo/gotchas/G001.md",
        "---\ntitle: 前端缓存坑\n---\nVite 依赖预构建缓存没清理导致改了代码不生效\n",
    )
    _seed(
        root,
        "projects/demo/docs/decisions.md",
        "# 决策记录\n\n## 2026-12-20 决定用 SQLite 存索引\n\n- 2026-12-10 早期决策\n",
    )
    _seed(
        root,
        "projects/demo/docs/todo.md",
        "# 待办\n\n- [ ] 补迁移脚本\n- [x] 建表\n",
    )
    _seed(
        root,
        "harness/rules/R010.md",
        "---\ntitle: 顶层规则\n---\n跨项目通用规则\n",
    )
    _seed(
        root,
        "projects/other/rules/R001.md",
        "---\ntitle: 别的项目规则\n---\nVite 缓存\n",
    )


def test_build_resume_collects_decisions_todos_and_rules(vault_root: Path) -> None:
    _seed_demo_project(vault_root)

    brief = build_resume(vault_root, project="demo", top_k=5)

    assert [d.text for d in brief.decisions] == ["决定用 SQLite 存索引", "早期决策"]
    assert [t.text for t in brief.open_todos] == ["补迁移脚本"]
    assert brief.done_todos == 1
    # 只收本项目与顶层规则，其他项目的同名 R001 不能混进来
    ids = [r.qualified_id for r in brief.rules]
    assert "other/R001" not in ids
    assert "demo/R001" in ids
    assert "demo/G001" in ids
    assert "R010" in ids
    # 默认排序：本项目优先 → 规则先于踩坑 → ID
    assert ids[0] == "demo/R001"


def test_build_resume_ranks_by_query(vault_root: Path) -> None:
    _seed_demo_project(vault_root)

    brief = build_resume(vault_root, project="demo", query="Vite 依赖预构建缓存", top_k=2)

    assert brief.rules[0].asset_id == "G001"
    assert len(brief.rules) == 2


def test_build_resume_since_filters_decisions(vault_root: Path) -> None:
    _seed_demo_project(vault_root)

    brief = build_resume(vault_root, project="demo", since="7d", now=datetime(2026, 12, 26))

    assert [d.text for d in brief.decisions] == ["决定用 SQLite 存索引"]


def test_build_resume_missing_project_raises(vault_root: Path) -> None:
    _seed_demo_project(vault_root)

    with pytest.raises(ValueError) as excinfo:
        build_resume(vault_root, project="ghost")

    assert "ghost" in str(excinfo.value)


def test_build_resume_without_project_lists_all_rules(vault_root: Path) -> None:
    _seed_demo_project(vault_root)

    brief = build_resume(vault_root, top_k=10)

    assert brief.project == ""
    assert brief.decisions == []
    assert brief.open_todos == []
    qualified = {r.qualified_id for r in brief.rules}
    assert {"demo/R001", "other/R001", "R010"} <= qualified
    assert any("未指定项目" in n for n in brief.notes)


def test_build_resume_notes_missing_decisions_doc(vault_root: Path) -> None:
    _seed(vault_root, "projects/plain/rules/R001.md", "---\ntitle: 一条规则\n---\n正文\n")

    brief = build_resume(vault_root, project="plain")

    assert brief.decisions == []
    assert any("decisions.md" in n for n in brief.notes)


def test_render_resume_contains_sections(vault_root: Path) -> None:
    _seed_demo_project(vault_root)

    brief = build_resume(vault_root, project="demo")
    text = render_resume(brief)

    assert "续接简报：demo" in text
    assert "最近决策" in text
    assert "决定用 SQLite 存索引" in text
    assert "- [ ] 补迁移脚本" in text
    assert "资产（规则与个人档案同级，按分类）" in text
    assert "demo/rules/R001.md" in text


def test_resume_dict_is_json_serializable(vault_root: Path) -> None:
    import json

    _seed_demo_project(vault_root)
    brief = build_resume(vault_root, project="demo")

    payload = json.loads(json.dumps(brief.to_dict(), ensure_ascii=False))

    assert payload["counts"]["decisions"] == 2
    assert payload["counts"]["open_todos"] == 1
    assert payload["rules"][0]["rel_path"].endswith(".md")