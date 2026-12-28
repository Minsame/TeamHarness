"""个人档案（`harness/memory/`）：使用者的偏好、个人信息、个人本体与近期关注。

和规则 / 踩坑 / 场景一样是 vault 里的 Markdown 资产，一条一个文件、
文件名即 ID（`M001.md`），同样被扫描、索引、注入，并参与夜间批的合并去重。
在 AI 看到的索引里，个人档案与规则同级成组：共用分类与标签，按分类排在一起，
每条标注类型（个人档案 / 规则 / 踩坑 / 场景），AI 可以按分类双向查找。

分类（`category`）：
- preference 偏好 / profile 个人信息 / context 近期关注
- term 常用语：术语、缩写、口头禅、行话（title 是说法本身，正文是含义 / 用法）
- entity 描述对象：人物、项目、概念、组织的描述

frontmatter 约定（都可省略，缺省从正文推断）：

```
---
title: 发版
category: term          # preference / profile / context / term / entity
tags: [发布]
aliases: [发布, 上线]    # 别名 / 常用说法，检索与注入时一起参与匹配
related: [R010, M002]   # 关联的其他资产 ID
status: inferred        # confirmed / inferred / candidate / deprecated
confidence: 0.86
scope: [coding]         # 适用范围
valid_from: 2026-12-27
evidence: [OBS-001]     # 证据来源
evidence_notes: ["OBS-001: 对话里明确要求发版前跑回归"]  # 证据摘要
supersedes: [M003]      # 被本条替代的旧条目
updated_at: 2026-12-27
source: manual
---
发版指把通过回归的版本打成 tag 并推送，走 R010 的发布流程。
```

`MEMORY.md` 仍然是人工维护的常驻摘要（每轮注入的本体背景），这里放的是
可增删、可合并、可单独引用的结构化条目。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

import yaml

from server.vault.asset_meta import (
    merge_frontmatter,
    normalize_status,
    parse_confidence,
    split_frontmatter,
    string_list,
)

MEMORY_DIR_RELPATH = "harness/memory"
MEMORY_KIND = "memory"
MEMORY_PREFIX = "M"
MEMORY_ID_WIDTH = 3

CATEGORY_PREFERENCE = "preference"
CATEGORY_PROFILE = "profile"
CATEGORY_CONTEXT = "context"
CATEGORY_TERM = "term"
CATEGORY_ENTITY = "entity"
CATEGORIES: tuple[str, ...] = (
    CATEGORY_PREFERENCE,
    CATEGORY_PROFILE,
    CATEGORY_CONTEXT,
    CATEGORY_TERM,
    CATEGORY_ENTITY,
)
CATEGORY_LABELS = {
    CATEGORY_PREFERENCE: "偏好",
    CATEGORY_PROFILE: "个人信息",
    CATEGORY_CONTEXT: "近期关注",
    CATEGORY_TERM: "常用语",
    CATEGORY_ENTITY: "描述对象",
}
STATUS_LABELS = {
    "confirmed": "已确认",
    "inferred": "推断",
    "candidate": "候选",
    "deprecated": "已失效",
}

# 正文摘要单行长度上限（与 resume 的规则摘要一致）
STATEMENT_MAX_CHARS = 120

# 陈述为空时用正文第一行做标题，超过这个长度截断
_TITLE_MAX_CHARS = 40

_HEADING_RE = re.compile(r"^#\s+(.+)$", re.M)
_ID_RE = re.compile(rf"^{MEMORY_PREFIX}(\d+)$")


class MemoryError(ValueError):
    """个人档案输入不合法（内容为空、分类未知、ID 冲突等）。"""


@dataclass
class MemoryItem:
    """一条个人档案。"""

    asset_id: str
    title: str
    category: str
    statement: str
    body: str
    tags: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    related: list[str] = field(default_factory=list)
    rel_path: str = ""
    updated_at: str = ""
    source: str = ""
    status: str = "confirmed"
    confidence: float | None = None
    scope: list[str] = field(default_factory=list)
    valid_from: str = ""
    valid_to: str = ""
    evidence: list[str] = field(default_factory=list)
    evidence_notes: list[str] = field(default_factory=list)
    supersedes: list[str] = field(default_factory=list)
    superseded_by: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "asset_id": self.asset_id,
            "title": self.title,
            "category": self.category,
            "category_label": CATEGORY_LABELS.get(self.category, self.category),
            "statement": self.statement,
            "tags": list(self.tags),
            "aliases": list(self.aliases),
            "related": list(self.related),
            "rel_path": self.rel_path,
            "updated_at": self.updated_at,
            "source": self.source,
            "status": self.status,
            "status_label": STATUS_LABELS.get(self.status, self.status),
            "confidence": self.confidence,
            "scope": list(self.scope),
            "valid_from": self.valid_from,
            "valid_to": self.valid_to,
            "evidence": list(self.evidence),
            "evidence_notes": list(self.evidence_notes),
            "supersedes": list(self.supersedes),
            "superseded_by": self.superseded_by,
        }


def memory_dir(root: Path | str) -> Path:
    return Path(root) / "harness" / "memory"


def normalize_category(category: str | None) -> str:
    """分类归一化；未知分类直接报错，避免把偏好悄悄写成别的类型。"""
    value = (category or "").strip().lower() or CATEGORY_PREFERENCE
    if value not in CATEGORIES:
        raise MemoryError(
            f"未知分类：{category!r}，可选：{' / '.join(CATEGORIES)}"
        )
    return value


def _normalize_memory_status(status: str | None, *, default: str = "confirmed") -> str:
    raw = (status or "").strip().lower()
    if not raw:
        return default
    normalized = normalize_status(raw)
    if not normalized:
        raise MemoryError(
            f"未知状态：{status!r}，可选：confirmed / inferred / candidate / deprecated"
        )
    return normalized


def _confidence_of(value: Any) -> float | None:
    if value is None or value == "":
        return None
    parsed = parse_confidence(value)
    if parsed is None:
        raise MemoryError(f"置信度应为 0~1 之间的数字：{value!r}")
    return parsed


def _statement_of(body: str) -> str:
    """正文第一行非空、非标题的文字，作为单行摘要。"""
    for line in (body or "").splitlines():
        stripped = " ".join(line.split())
        if stripped and not stripped.startswith("#"):
            return stripped[:STATEMENT_MAX_CHARS]
    return ""


def _default_title(statement: str) -> str:
    line = " ".join((statement or "").split())
    if len(line) <= _TITLE_MAX_CHARS:
        return line
    return line[: _TITLE_MAX_CHARS - 1] + "…"


def parse_memory(text: str, *, asset_id: str = "", rel_path: str = "") -> MemoryItem:
    """把一份 `harness/memory/*.md` 解析成条目（缺省字段从正文推断）。"""
    meta, body = split_frontmatter(text)
    title = str(meta.get("title") or "").strip()
    if not title:
        heading = _HEADING_RE.search(body)
        title = heading.group(1).strip() if heading else (asset_id or "")
    confidence = parse_confidence(meta.get("confidence"))
    return MemoryItem(
        asset_id=asset_id,
        title=title,
        category=str(meta.get("category") or "").strip().lower(),
        statement=_statement_of(body),
        body=body.strip(),
        tags=string_list(meta.get("tags")),
        aliases=string_list(meta.get("aliases")),
        related=string_list(meta.get("related")),
        rel_path=rel_path,
        updated_at=str(meta.get("updated_at") or ""),
        source=str(meta.get("source") or ""),
        status=normalize_status(meta.get("status")) or "confirmed",
        confidence=confidence,
        scope=string_list(meta.get("scope")),
        valid_from=str(meta.get("valid_from") or ""),
        valid_to=str(meta.get("valid_to") or ""),
        evidence=string_list(meta.get("evidence")),
        evidence_notes=string_list(meta.get("evidence_notes")),
        supersedes=string_list(meta.get("supersedes")),
        superseded_by=str(meta.get("superseded_by") or ""),
    )


def render_memory(
    *,
    title: str,
    statement: str,
    category: str = CATEGORY_PREFERENCE,
    tags: Sequence[str] = (),
    aliases: Sequence[str] = (),
    related: Sequence[str] = (),
    updated_at: str = "",
    source: str = "manual",
    status: str = "confirmed",
    confidence: float | None = None,
    scope: Sequence[str] = (),
    valid_from: str = "",
    valid_to: str = "",
    evidence: Sequence[str] = (),
    evidence_notes: Sequence[str] = (),
    supersedes: Sequence[str] = (),
) -> str:
    """生成新条目的完整文件内容（frontmatter + 正文）。"""
    normalized_status = _normalize_memory_status(status)
    meta: dict[str, Any] = {
        "title": title,
        "category": normalize_category(category),
        "tags": string_list(list(tags)),
        "aliases": string_list(list(aliases)),
        "related": string_list(list(related)),
    }
    if normalized_status != "confirmed":
        meta["status"] = normalized_status
    parsed_confidence = _confidence_of(confidence)
    if parsed_confidence is not None:
        meta["confidence"] = parsed_confidence
    scope_items = string_list(list(scope))
    if scope_items:
        meta["scope"] = scope_items
    if valid_from:
        meta["valid_from"] = valid_from
    if valid_to:
        meta["valid_to"] = valid_to
    evidence_items = string_list(list(evidence))
    if evidence_items:
        meta["evidence"] = evidence_items
    evidence_note_items = string_list(list(evidence_notes))
    if evidence_note_items:
        meta["evidence_notes"] = evidence_note_items
    supersedes_items = string_list(list(supersedes))
    if supersedes_items:
        meta["supersedes"] = supersedes_items
    meta["updated_at"] = updated_at or datetime.now().strftime("%Y-%m-%d")
    meta["source"] = source or "manual"
    head = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).rstrip("\n")
    return f"---\n{head}\n---\n{statement.strip()}\n"


def next_memory_id(root: Path | str) -> str:
    """按现有最大号 +1 分配下一个 ID（`M001`、`M002`…）。"""
    base = memory_dir(root)
    numbers: list[int] = []
    if base.is_dir():
        for path in base.glob("*.md"):
            match = _ID_RE.match(path.stem)
            if match:
                numbers.append(int(match.group(1)))
    next_number = (max(numbers) + 1) if numbers else 1
    return f"{MEMORY_PREFIX}{next_number:0{MEMORY_ID_WIDTH}d}"


def list_memories(root: Path | str, *, category: str = "") -> list[MemoryItem]:
    """列出全部个人档案；`category` 非空时只返回该分类。"""
    base = memory_dir(root)
    items: list[MemoryItem] = []
    if not base.is_dir():
        return items
    wanted = (category or "").strip().lower()
    for path in sorted(base.glob("*.md")):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        item = parse_memory(
            text,
            asset_id=path.stem,
            rel_path=str(path.relative_to(Path(root))).replace("\\", "/"),
        )
        if wanted and item.category != wanted:
            continue
        items.append(item)
    return items


def add_memory(
    root: Path | str,
    statement: str,
    *,
    title: str = "",
    category: str = CATEGORY_PREFERENCE,
    tags: Sequence[str] = (),
    aliases: Sequence[str] = (),
    related: Sequence[str] = (),
    source: str = "manual",
    asset_id: str = "",
    status: str = "confirmed",
    confidence: float | None = None,
    scope: Sequence[str] = (),
    valid_from: str = "",
    valid_to: str = "",
    evidence: Sequence[str] = (),
    evidence_notes: Sequence[str] = (),
    supersedes: Sequence[str] = (),
) -> tuple[MemoryItem, Path, bool]:
    """写入一条个人档案，返回 (条目, 路径, 是否新建)。

    完全相同的陈述已存在时不重复建文件，直接返回已有条目（created=False）——
    对话里模型反复记录同一条偏好是常态，去重不能只等服务端夜间批。
    """
    normalized = (statement or "").strip()
    if not normalized:
        raise MemoryError("个人档案内容不能为空")
    category = normalize_category(category)
    normalized_status = _normalize_memory_status(status)
    parsed_confidence = _confidence_of(confidence)
    base = Path(root)
    folder = memory_dir(base)

    incoming = parse_memory(normalized, asset_id="")
    incoming_text = " ".join(incoming.body.split())
    for existing in list_memories(base):
        if existing.status == "deprecated":
            continue
        if " ".join(existing.body.split()) == incoming_text:
            return existing, base / existing.rel_path, False

    new_id = (asset_id or "").strip() or next_memory_id(base)
    if not _ID_RE.match(new_id):
        raise MemoryError(f"个人档案 ID 应为 {MEMORY_PREFIX} + 数字：{new_id!r}")
    target = folder / f"{new_id}.md"
    if target.exists():
        raise MemoryError(f"个人档案已存在：{new_id}")

    resolved_title = (title or "").strip() or _default_title(normalized)
    text = render_memory(
        title=resolved_title,
        statement=normalized,
        category=category,
        tags=tags,
        aliases=aliases,
        related=related,
        source=source,
        status=normalized_status,
        confidence=parsed_confidence,
        scope=scope,
        valid_from=valid_from,
        valid_to=valid_to,
        evidence=evidence,
        evidence_notes=evidence_notes,
        supersedes=supersedes,
    )
    folder.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8", newline="\n")
    item = parse_memory(
        text,
        asset_id=new_id,
        rel_path=str(target.relative_to(base)).replace("\\", "/"),
    )
    return item, target, True


def update_memory_fields(
    root: Path | str,
    asset_id: str,
    *,
    title: str | None = None,
    category: str | None = None,
    status: str | None = None,
    confidence: float | None = None,
    scope: Sequence[str] | None = None,
    valid_from: str | None = None,
    valid_to: str | None = None,
    evidence_add: Sequence[str] = (),
    evidence_notes_add: Sequence[str] = (),
    supersedes_add: Sequence[str] = (),
    tags_add: Sequence[str] = (),
    aliases_add: Sequence[str] = (),
    related_add: Sequence[str] = (),
    source: str | None = None,
    updated_at: str = "",
    body: str | None = None,
    superseded_by: str | None = None,
) -> MemoryItem:
    """原地更新一条个人档案的元数据（列表项取并集），原子写回。

    参数为 None 表示不改；valid_from / valid_to / superseded_by 传空串表示删除该字段。
    """
    base = Path(root)
    short_id = (asset_id or "").strip().split("/")[-1]
    if not _ID_RE.match(short_id):
        raise MemoryError(f"个人档案 ID 应为 {MEMORY_PREFIX} + 数字：{asset_id!r}")
    target = memory_dir(base) / f"{short_id}.md"
    if not target.is_file():
        raise MemoryError(f"个人档案不存在：{short_id}")
    text = target.read_text(encoding="utf-8")
    meta, existing_body = split_frontmatter(text)
    meta = dict(meta)

    if title is not None and title.strip():
        meta["title"] = title.strip()
    if category is not None:
        meta["category"] = normalize_category(category)
    if status is not None:
        meta["status"] = _normalize_memory_status(status)
    if confidence is not None:
        meta["confidence"] = _confidence_of(confidence)
    if scope is not None:
        items = string_list(list(scope))
        if items:
            merged_scope = string_list(meta.get("scope"))
            for item in items:
                if item not in merged_scope:
                    merged_scope.append(item)
            meta["scope"] = merged_scope
        else:
            meta.pop("scope", None)
    for key, value in (("valid_from", valid_from), ("valid_to", valid_to)):
        if value is None:
            continue
        cleaned = str(value).strip()
        if cleaned:
            meta[key] = cleaned
        else:
            meta.pop(key, None)
    if superseded_by is not None:
        cleaned = str(superseded_by).strip()
        if cleaned:
            meta["superseded_by"] = cleaned
        else:
            meta.pop("superseded_by", None)

    for key, additions in (
        ("evidence", evidence_add),
        ("evidence_notes", evidence_notes_add),
        ("supersedes", supersedes_add),
        ("tags", tags_add),
        ("aliases", aliases_add),
        ("related", related_add),
    ):
        merged = string_list(meta.get(key))
        for item in string_list(list(additions)):
            if item not in merged:
                merged.append(item)
        if merged:
            meta[key] = merged
    if source is not None and source.strip():
        meta["source"] = source.strip()
    meta["updated_at"] = updated_at or datetime.now().strftime("%Y-%m-%d")

    final_body = existing_body.strip() if body is None else body.strip()
    if not final_body:
        raise MemoryError("个人档案正文不能为空")
    head = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).rstrip("\n")
    new_text = f"---\n{head}\n---\n{final_body}\n"
    tmp = target.with_suffix(".md.tmp")
    tmp.write_text(new_text, encoding="utf-8", newline="\n")
    tmp.replace(target)
    return parse_memory(
        new_text,
        asset_id=short_id,
        rel_path=str(target.relative_to(base)).replace("\\", "/"),
    )


def ensure_memory_frontmatter(
    content: str,
    *,
    source_raw: str = "",
    fallback_title: str = "",
    extra_raw: str = "",
) -> str:
    """夜间批产出的合并正文若没带 frontmatter，补上原标题 / 分类 / 标签 / 别名 / 关联。

    模型只被要求给合并后的正文，不保证会写 frontmatter；不补的话合并一次
    就能把「偏好 / 个人信息 / 常用语」的分类和别名、关联弄丢。左右两条的
    tags / aliases / related 取并集，不丢任一侧的补充。
    """
    return merge_frontmatter(
        content,
        source_raw=source_raw,
        extra_raw=extra_raw,
        fallback_title=fallback_title,
        default_category=CATEGORY_PREFERENCE,
    )


def category_label(category: str) -> str:
    return CATEGORY_LABELS.get(category, category)


def status_label(status: str) -> str:
    return STATUS_LABELS.get(status, status)


__all__ = [
    "CATEGORIES",
    "CATEGORY_CONTEXT",
    "CATEGORY_ENTITY",
    "CATEGORY_LABELS",
    "CATEGORY_PREFERENCE",
    "CATEGORY_PROFILE",
    "CATEGORY_TERM",
    "MEMORY_DIR_RELPATH",
    "MEMORY_ID_WIDTH",
    "MEMORY_KIND",
    "MEMORY_PREFIX",
    "STATEMENT_MAX_CHARS",
    "STATUS_LABELS",
    "MemoryError",
    "MemoryItem",
    "add_memory",
    "category_label",
    "ensure_memory_frontmatter",
    "list_memories",
    "memory_dir",
    "next_memory_id",
    "normalize_category",
    "parse_memory",
    "render_memory",
    "status_label",
    "update_memory_fields",
]