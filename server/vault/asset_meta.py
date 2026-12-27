"""资产 frontmatter 的统一口径：规则 / 踩坑 / 场景 / 个人档案共用。

字段约定（都可省略）：
- title: 标题
- category: 分类。个人档案用 preference / profile / context / term / entity；
  规则等可写任意分类名，写同一个值就会在统一索引里排进同一组
- tags: 标签列表
- aliases: 别名 / 常用说法（AI 检索与注入时和正文一起参与匹配）
- related: 关联的其他资产 ID（如 R010、M002）

其余字段（id / type / owner / version / updated_at / source 等）原样保留。
"""

from __future__ import annotations

import re
from typing import Any

import yaml

_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---[ \t]*\r?\n?", re.S)
_HEADING_RE = re.compile(r"^#\s+(.+)$", re.M)

# 参与「并集合并」的列表字段
LIST_FIELDS: tuple[str, ...] = ("tags", "aliases", "related")
# 统一元数据字段的固定输出顺序
META_ORDER: tuple[str, ...] = ("title", "category", "tags", "aliases", "related")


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


def meta_fields(text: str) -> dict[str, Any]:
    """提取统一元数据字段；title 缺省取正文首个一级标题。"""
    meta, body = split_frontmatter(text)
    title = str(meta.get("title") or "").strip()
    if not title:
        heading = _HEADING_RE.search(body)
        title = heading.group(1).strip() if heading else ""
    return {
        "title": title,
        "category": str(meta.get("category") or "").strip(),
        "tags": string_list(meta.get("tags")),
        "aliases": string_list(meta.get("aliases")),
        "related": string_list(meta.get("related")),
    }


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

    base = content_meta or src_meta
    heading = _HEADING_RE.search(body)
    heading_title = heading.group(1).strip() if heading else ""

    title = str(content_meta.get("title") or "").strip()
    if not title:
        title = heading_title
    if not title:
        title = str(src_meta.get("title") or "").strip()
    if not title:
        title = str(ext_meta.get("title") or "").strip()
    if not title:
        title = fallback_title

    category = ""
    for candidate in (
        base.get("category"),
        src_meta.get("category"),
        ext_meta.get("category"),
        default_category,
    ):
        value = str(candidate or "").strip()
        if value:
            category = value
            break

    merged_out: dict[str, Any] = {}
    if title:
        merged_out["title"] = title
    if category:
        merged_out["category"] = category
    for field in LIST_FIELDS:
        merged: list[str] = []
        for candidate_meta in (base, src_meta, ext_meta):
            for item in string_list(candidate_meta.get(field)):
                if item not in merged:
                    merged.append(item)
        merged_out[field] = merged
    if keep_source_fields:
        for candidate_meta in (base, src_meta):
            for key, value in candidate_meta.items():
                if key in merged_out:
                    continue
                merged_out[key] = value

    head = yaml.safe_dump(merged_out, sort_keys=False, allow_unicode=True).rstrip("\n")
    out_body = body.strip()
    if out_body:
        return f"---\n{head}\n---\n{out_body}\n"
    return f"---\n{head}\n---\n"


__all__ = [
    "LIST_FIELDS",
    "META_ORDER",
    "merge_frontmatter",
    "meta_fields",
    "split_frontmatter",
    "string_list",
]