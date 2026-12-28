"""M10 resume / context / inject 专项测试：失效过滤、元数据展示、分类同级与异常容错。"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from server.vault.context import build_injection, vault_context
from server.vault.resume import build_resume, render_index_line

TODAY = date.today()
YESTERDAY = (TODAY - timedelta(days=1)).isoformat()
TOMORROW = (TODAY + timedelta(days=1)).isoformat()
LATER = (TODAY + timedelta(days=30)).isoformat()
EARLIER = (TODAY - timedelta(days=30)).isoformat()


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _memory(
    root: Path,
    asset_id: str,
    *,
    title: str,
    body: str = "正文",
    extra: str = "",
) -> Path:
    return _write(
        root / "harness" / "memory" / f"{asset_id}.md",
        f"---\ntitle: {title}\n{extra}---\n{body}\n",
    )


def _rule(
    root: Path,
    asset_id: str,
    *,
    title: str,
    body: str = "规则正文",
    extra: str = "",
    project: str = "",
) -> Path:
    base = root / "projects" / project if project else root / "harness"
    folder = "rules"
    return _write(
        base / folder / f"{asset_id}.md",
        f"---\ntitle: {title}\n{extra}---\n{body}\n",
    )


def test_render_index_line_shows_m10_metadata_only_when_meaningful() -> None:
    enriched = {
        "kind": "memory",
        "asset_id": "M001",
        "title": "回复语言",
        "statement": "回复默认中文",
        "category_label": "偏好",
        "status": "inferred",
        "confidence": 0.86,
        "scope": ["coding", "writing"],
        "valid_to": LATER,
        "tags": ["沟通"],
        "aliases": ["中文回复"],
        "related": ["R001"],
        "rel_path": "harness/memory/M001.md",
    }
    line = render_index_line(enriched, show_group=True)
    assert line.startswith("- [偏好·个人档案] M001 回复语言：回复默认中文")
    assert "状态：推断 0.86" in line
    assert "范围：coding、writing" in line
    assert f"有效期至：{LATER}" in line
    assert "标签：沟通" in line
    assert "别名：中文回复" in line
    assert "关联：R001" in line
    assert line.endswith("→ harness/memory/M001.md")

    plain = {
        "kind": "rule",
        "asset_id": "R001",
        "title": "普通规则",
        "statement": "普通规则",
        "category_label": "规则",
        "status": "confirmed",
        "confidence": None,
        "scope": [],
        "valid_to": "",
        "tags": [],
        "aliases": [],
        "related": [],
        "rel_path": "harness/rules/R001.md",
    }
    plain_line = render_index_line(plain, show_group=False)
    assert plain_line == "- [规则] R001 普通规则 → harness/rules/R001.md"
    assert "状态" not in plain_line and "范围" not in plain_line and "有效期" not in plain_line


def test_resume_filters_deprecated_expired_and_future_on_exact_boundaries(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _memory(root, "M001", title="已废弃", extra="status: deprecated\n")
    _memory(root, "M002", title="昨天过期", extra=f"valid_to: {YESTERDAY}\n")
    _memory(root, "M003", title="明天生效", extra=f"valid_from: {TOMORROW}\n")
    _memory(
        root,
        "M004",
        title="当天有效",
        extra=f"status: inferred\nconfidence: 0.86\nscope: [coding]\nvalid_from: {TODAY.isoformat()}\nvalid_to: {TODAY.isoformat()}\n",
    )
    _rule(root, "R001", title="当前规则")
    _rule(root, "R002", title="待确认规则", extra="status: candidate\n")
    _rule(root, "R003", title="已失效规则", extra="status: deprecated\n")

    first = build_resume(root)
    second = build_resume(root)
    assert [item.asset_id for item in first.memories] == ["M004"]
    assert [item.asset_id for item in first.rules] == ["R001", "R002"]
    assert [item.asset_id for item in second.memories] == ["M004"]
    assert [item.asset_id for item in second.rules] == ["R001", "R002"]
    shown = first.memories[0]
    assert shown.status == "inferred"
    assert shown.confidence == 0.86
    assert shown.scope == ["coding"]
    assert shown.valid_to == TODAY.isoformat()
    assert first.rules[1].status == "candidate"


def test_context_and_injection_put_memory_and_rule_same_group_and_drop_inactive(
    tmp_path: Path,
) -> None:
    root = tmp_path / "vault"
    _memory(
        root,
        "M001",
        title="回复语言",
        body="回复默认用中文",
        extra=(
            "category: preference\nstatus: inferred\nconfidence: 0.86\n"
            f"scope: [coding]\nvalid_to: {LATER}\n"
        ),
    )
    _rule(root, "R001", title="沟通规则", body="先给结论", extra="category: preference\n")
    _rule(root, "R002", title="废弃规则", body="不要出现旧规则", extra="status: deprecated\ncategory: preference\n")
    _rule(root, "R003", title="过期规则", body="不要出现过期规则", extra=f"valid_to: {YESTERDAY}\n")
    _rule(root, "R004", title="未来规则", body="不要出现未来规则", extra=f"valid_from: {TOMORROW}\n")
    (root / "projects" / "demo" / "docs").mkdir(parents=True, exist_ok=True)
    _write(root / "projects" / "demo" / "docs" / "decisions.md", "# 决策\n## 2026-12-20 保留 SQLite 侧车\n")

    ctx = vault_context(root, project="demo")
    ctx_again = vault_context(root, project="demo")
    assert ctx["markdown"] == ctx_again["markdown"]
    assert [item["asset_id"] for item in ctx["memory_index"]] == ["M001"]
    assert [item["asset_id"] for item in ctx["rule_index"]] == ["R001"]
    groups = {group["category"]: [item["asset_id"] for item in group["items"]] for group in ctx["index"]}
    assert groups["偏好"] == ["M001", "R001"]
    assert "R002" not in ctx["markdown"] and "R003" not in ctx["markdown"] and "R004" not in ctx["markdown"]
    assert "不要出现旧规则" not in ctx["markdown"]
    assert "### 偏好" in ctx["markdown"]
    memory = ctx["memory_index"][0]
    assert memory["status"] == "inferred"
    assert memory["status_label"] == "推断"
    assert memory["confidence"] == 0.86
    assert memory["scope"] == ["coding"]
    assert memory["valid_to"] == LATER
    assert "状态：推断 0.86" in ctx["markdown"]
    assert "范围：coding" in ctx["markdown"]
    assert f"有效期至：{LATER}" in ctx["markdown"]
    assert "保留 SQLite 侧车" in ctx["markdown"]

    injection = build_injection(root, project="demo")
    injection_again = build_injection(root, project="demo")
    assert injection == injection_again
    assert "M001" in injection and "R001" in injection
    assert "R002" not in injection and "R003" not in injection and "R004" not in injection
    assert "状态：推断 0.86" in injection
    assert "范围：coding" in injection
    assert "不要出现旧规则" not in injection

    # 改成废弃后，下一次装配不再注入（无需清任何缓存）
    _memory(
        root,
        "M001",
        title="回复语言",
        body="回复默认用中文",
        extra="category: preference\nstatus: deprecated\n",
    )
    after = vault_context(root, project="demo")
    assert after["memory_index"] == []
    assert "M001" not in after["markdown"]
    assert "M001" not in build_injection(root, project="demo")


def test_resume_and_injection_tolerate_broken_frontmatter_and_bad_encoding(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _rule(root, "R001", title="损坏块", body="忽略", extra="")
    # 故意写坏 YAML：split_frontmatter 应容错按无元数据处理
    broken = root / "harness" / "rules" / "R001.md"
    broken.write_text("---\ntitle: [未闭合\n---\n损坏后仍应可读\n", encoding="utf-8")
    _rule(root, "R002", title="正常规则", body="正常正文")
    # 非 UTF-8 文件：扫描阶段跳过该文件而不是抛出
    bad = root / "harness" / "rules" / "R003.md"
    bad.write_bytes(b"\xff\xfe\x00bad")

    first = build_resume(root)
    second = build_resume(root)
    ids = [item.asset_id for item in first.rules]
    assert ids == ["R001", "R002"]
    assert [item.asset_id for item in second.rules] == ids
    r001 = next(item for item in first.rules if item.asset_id == "R001")
    assert r001.title == "R001"
    assert r001.status == "confirmed"
    injection = build_injection(root)
    assert build_injection(root) == injection
    assert "损坏后仍应可读" in injection
    assert "R002 正常规则" in injection
    # context 同样不崩，坏编码文件被跳过
    payload = vault_context(root)
    assert [item["asset_id"] for item in payload["rule_index"]] == ["R001", "R002"]
    assert "R003" not in payload["markdown"]