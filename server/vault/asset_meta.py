"""资产 frontmatter 的统一口径：规则 / 踩坑 / 场景 / 个人档案共用。

字段约定（都可省略）：
- title: 标题
- category: 分类。个人档案用 preference / profile / context / term / entity；
  规则等可写任意分类名，写同一个值就会在统一索引里排进同一组
- tags: 标签列表
- aliases: 别名 / 常用说法（AI 检索与注入时和正文一起参与匹配）
- related: 关联的其他资产 ID（如 R010、M002）
- status: confirmed / inferred / candidate / deprecated（缺省按 confirmed 处理）
- confidence: 0~1 置信度
- scope: 适用范围列表（如 coding、communication、project:demo）
- valid_from / valid_to: 事实有效期（YYYY-MM-DD）
- evidence: 证据来源（观察 ID、文件、对话片段等）
- evidence_notes: 证据摘要（换机 / 观察过期后仍能看懂当初为什么这么记）
- lint_codes: 可选，对应的 lint / spec_check 规则码列表（如 F821、SPEC001），用于把 lint 违规记回规则事件
- supersedes: 被本条替代的资产 ID

其余字段（id / type / owner / version / updated_at / source 等）原样保留。
"""

from __future__ import annotations

import math
import re
from typing import Any

import yaml

_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---[ \t]*\r?\n?", re.S)
_HEADING_RE = re.compile(r"^#\s+(.+)$", re.M)

# 参与「并集合并」的基础列表字段（始终输出，保持旧文件结构稳定）
LIST_FIELDS: tuple[str, ...] = ("tags", "aliases", "related")
# M10 扩展的列表字段（有值时才输出，避免给旧资产制造无意义 diff）
EXT_LIST_FIELDS: tuple[str, ...] = ("scope", "evidence", "evidence_notes", "supersedes")
# 所有由统一元数据层管理的字段；来源里的这些键不再原样透传
MANAGED_FIELDS: tuple[str, ...] = (
    "title",
    "category",
    *LIST_FIELDS,
    "status",
    "confidence",
    "scope",
    "valid_from",
    "valid_to",
    "evidence",
    "evidence_notes",
    "supersedes",
)
# 统一元数据字段的固定输出顺序
META_ORDER: tuple[str, ...] = MANAGED_FIELDS
STATUS_VALUES: tuple[str, ...] = ("confirmed", "inferred", "candidate", "deprecated")


def split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """拆出 frontmatter 与正文；frontmatter 损坏时当没有，不抛异常。"""
    match = _FRONTMATTER_RE.match(text or "")
    if not match:
        return {}, text or ""
    try:
        meta = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError:
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    return meta, text[match.end():]


def string_list(value: Any) -> list[str]:
    """把列表或逗号分隔字符串归一化成去重后的字符串列表（保持顺序）。"""
    if value is None:
        return []
    if isinstance(value, str):
        items = value.split(",")
    elif isinstance(value, (list, tuple)):
        items = [str(item) for item in value]
    else:
        return []
    result: list[str] = []
    for item in items:
        text = str(item).strip()
        if text and text not in result:
            result.append(text)
    return result


def normalize_status(value: Any) -> str:
    """状态归一化；未知或空值返回空串，由读取方按 confirmed 兜底。"""
    text = str(value or "").strip().lower()
    return text if text in STATUS_VALUES else ""


def parse_confidence(value: Any) -> float | None:
    """置信度解析并夹到 [0, 1]；非数字返回 None。"""
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return max(0.0, min(1.0, number))


def _text_of(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def meta_fields(text: str) -> dict[str, Any]:
    """提取统一元数据字段；title 缺省取正文首个一级标题。"""
    meta, body = split_frontmatter(text)
    title = _text_of(meta.get("title"))
    if not title:
        heading = _HEADING_RE.search(body)
        title = heading.group(1).strip() if heading else ""
    return {
        "title": title,
        "category": _text_of(meta.get("category")),
        "tags": string_list(meta.get("tags")),
        "aliases": string_list(meta.get("aliases")),
        "related": string_list(meta.get("related")),
        "status": normalize_status(meta.get("status")),
        "confidence": parse_confidence(meta.get("confidence")),
        "scope": string_list(meta.get("scope")),
        "valid_from": _text_of(meta.get("valid_from")),
        "valid_to": _text_of(meta.get("valid_to")),
        "evidence": string_list(meta.get("evidence")),
        "evidence_notes": string_list(meta.get("evidence_notes")),
        "supersedes": string_list(meta.get("supersedes")),
    }


def _union_list(field: str, metas: tuple[dict[str, Any], ...]) -> list[str]:
    merged: list[str] = []
    for candidate_meta in metas:
        for item in string_list(candidate_meta.get(field)):
            if item not in merged:
                merged.append(item)
    return merged


def merge_frontmatter(
    content: str,
    *,
    source_raw: str = "",
    extra_raw: str = "",
    fallback_title: str = "",
    default_category: str = "",
    keep_source_fields: bool = True,
) -> str:
    """把合并后的正文补回 / 归并 frontmatter。

    - 正文自带 frontmatter 时以它为准；没有时从 source_raw 补
    - title 缺省依次取：正文自带 frontmatter 的 title → 正文一级标题 → source_raw → extra_raw → fallback_title
    - category 缺省依次取：content / source_raw / extra_raw / default_category
    - tags / aliases / related 在 content、source_raw、extra_raw 之间取并集（保持顺序去重）
    - scope / evidence / supersedes 同样取并集，但只在有值时输出
    - status / valid_from 取首个非空值；confidence 取最大值；
      valid_to 仅当所有带元数据的一侧都过期时才保留（取最晚日期）
    - source_raw 里除统一字段外的元数据（id / owner / version / updated_at / source 等）原样保留
    - 三方都没有任何元数据且没有默认值时，原样返回正文，不凭空造一个空 frontmatter
    """
    text = (content or "").strip()
    content_meta, body = split_frontmatter(text)
    src_meta, _ = split_frontmatter(source_raw or "")
    ext_meta, _ = split_frontmatter(extra_raw or "")
    if (
        not content_meta
        and not src_meta
        and not ext_meta
        and not default_category
        and not fallback_title
    ):
        return (text + "\n") if text else ""

    metas = (content_meta, src_meta, ext_meta)
    base = content_meta or src_meta
    heading = _HEADING_RE.search(body)
    heading_title = heading.group(1).strip() if heading else ""

    title = _text_of(content_meta.get("title"))
    if not title:
        title = heading_title
    if not title:
        title = _text_of(src_meta.get("title"))
    if not title:
        title = _text_of(ext_meta.get("title"))
    if not title:
        title = fallback_title

    category = ""
    for candidate in (
        base.get("category"),
        src_meta.get("category"),
        ext_meta.get("category"),
        default_category,
    ):
        value = _text_of(candidate)
        if value:
            category = value
            break

    merged_out: dict[str, Any] = {}
    if title:
        merged_out["title"] = title
    if category:
        merged_out["category"] = category
    for field in LIST_FIELDS:
        merged_out[field] = _union_list(field, metas)
    for field in EXT_LIST_FIELDS:
        merged = _union_list(field, metas)
        if merged:
            merged_out[field] = merged

    status = ""
    for candidate_meta in metas:
        status = normalize_status(candidate_meta.get("status"))
        if status:
            break
    if status:
        merged_out["status"] = status

    confidences = [
        parsed
        for candidate_meta in metas
        if (parsed := parse_confidence(candidate_meta.get("confidence"))) is not None
    ]
    if confidences:
        merged_out["confidence"] = max(confidences)

    valid_from = ""
    for candidate_meta in metas:
        valid_from = _text_of(candidate_meta.get("valid_from"))
        if valid_from:
            break
    if valid_from:
        merged_out["valid_from"] = valid_from

    present_metas = [meta for meta in metas if meta]
    valid_tos = [_text_of(meta.get("valid_to")) for meta in present_metas]
    if present_metas and all(valid_tos):
        merged_out["valid_to"] = max(valid_tos)

    if keep_source_fields:
        for candidate_meta in (base, src_meta):
            for key, value in candidate_meta.items():
                if key in MANAGED_FIELDS:
                    continue
                if key in merged_out:
                    continue
                merged_out[key] = value

    head = yaml.safe_dump(merged_out, sort_keys=False, allow_unicode=True).rstrip("\n")
    out_body = body.strip()
    if out_body:
        return f"---\n{head}\n---\n{out_body}\n"
    return f"---\n{head}\n---\n"


__all__ = [
    "EXT_LIST_FIELDS",
    "LIST_FIELDS",
    "MANAGED_FIELDS",
    "META_ORDER",
    "STATUS_VALUES",
    "merge_frontmatter",
    "meta_fields",
    "normalize_status",
    "parse_confidence",
    "split_frontmatter",
    "string_list",
]