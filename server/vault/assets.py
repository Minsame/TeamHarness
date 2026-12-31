"""规则 / 踩坑 / 场景 / 个人档案的统一正式写入入口。

- 自动分配 ID：规则 `Rxxx`、踩坑 `Gxxx`、场景 `Sxxxx`、个人档案 `Mxxx`
- 自动落目录：全局规则 `harness/rules/`，项目规则/踩坑/场景 `projects/<project>/...`，
  个人档案 `harness/memory/`
- 校验 frontmatter、去重（同目录正文相同视为重复）、踩坑必须关联已有场景
- 写后刷新本机记忆图谱，失败只回传到结果里，不吞掉已写文件
"""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, Sequence

import yaml

from server.vault import memory, memory_graph
from server.vault.asset_meta import (
    normalize_status,
    parse_confidence,
    split_frontmatter,
    string_list,
)
from server.vault.layout import ensure_project

ASSET_WRITE_KINDS = ("rule", "gotcha", "scenario", "memory")
_PREFIX = {"rule": "R", "gotcha": "G", "scenario": "S", "memory": "M"}
_ID_WIDTH = {"rule": 3, "gotcha": 3, "scenario": 4, "memory": 3}
_DEFAULT_CATEGORY = {
    "rule": "rule",
    "gotcha": "gotcha",
    "scenario": "scenario",
}
_TITLE_MAX_CHARS = 40


class AssetWriteError(ValueError):
    """资产写入参数或目标不合法。"""


def _validate_project(project: str) -> str:
    value = str(project or "").strip()
    if not value:
        raise AssetWriteError("该资产必须指定项目（projects/<project>/...）")
    if value in (".", "..") or any(ch in value for ch in ("/", "\\", ":", "\0")):
        raise AssetWriteError(f"项目名不合法：{project!r}")
    return value


def _validate_date(value: str, *, field: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise AssetWriteError(f"{field} 应为 YYYY-MM-DD：{value!r}") from exc
    return text


def _normalize_body(body: str) -> str:
    return " ".join((body or "").split())


def _id_re(prefix: str) -> re.Pattern[str]:
    return re.compile(rf"^{prefix}(\d+)$")


def _asset_folder(root: Path, kind: str, project: str) -> Path:
    if kind == "memory":
        return root / "harness" / "memory"
    if kind == "rule" and not project:
        return root / "harness" / "rules"
    folder_name = {"rule": "rules", "gotcha": "gotchas", "scenario": "scenarios"}[kind]
    return root / "projects" / project / folder_name


def _default_title(body: str) -> str:
    line = " ".join((body or "").split())
    if len(line) <= _TITLE_MAX_CHARS:
        return line
    return line[: _TITLE_MAX_CHARS - 1] + "…"


def next_asset_id(root: Path | str, kind: str, *, project: str = "") -> str:
    """按目标目录现有最大编号 +1 分配 ID。"""
    if kind not in _PREFIX:
        raise AssetWriteError(f"未知资产类型：{kind!r}")
    base = Path(root)
    folder = _asset_folder(base, kind, project)
    prefix = _PREFIX[kind]
    pattern = _id_re(prefix)
    numbers: list[int] = []
    if folder.is_dir():
        for path in folder.glob("*.md"):
            match = pattern.match(path.stem)
            if match:
                numbers.append(int(match.group(1)))
    number = (max(numbers) + 1) if numbers else 1
    return f"{prefix}{number:0{_ID_WIDTH[kind]}d}"


def render_asset(
    *,
    title: str,
    body: str,
    category: str,
    tags: Sequence[str] = (),
    aliases: Sequence[str] = (),
    related: Sequence[str] = (),
    status: str = "confirmed",
    confidence: float | None = None,
    scope: Sequence[str] = (),
    valid_from: str = "",
    valid_to: str = "",
    evidence: Sequence[str] = (),
    evidence_notes: Sequence[str] = (),
    supersedes: Sequence[str] = (),
    source: str = "manual",
    extra: dict[str, Any] | None = None,
    updated_at: str = "",
) -> str:
    """渲染通用资产 Markdown（frontmatter + 正文）。"""
    normalized_status = normalize_status(status) or "confirmed"
    meta: dict[str, Any] = {
        "title": title,
        "category": category,
        "tags": string_list(list(tags)),
        "aliases": string_list(list(aliases)),
        "related": string_list(list(related)),
    }
    if normalized_status != "confirmed":
        meta["status"] = normalized_status
    parsed_confidence = parse_confidence(confidence)
    if parsed_confidence is not None:
        meta["confidence"] = parsed_confidence
    for key, values in (
        ("scope", scope),
        ("evidence", evidence),
        ("evidence_notes", evidence_notes),
        ("supersedes", supersedes),
    ):
        items = string_list(list(values))
        if items:
            meta[key] = items
    for key in ("valid_from", "valid_to"):
        value = str((valid_from if key == "valid_from" else valid_to) or "").strip()
        if value:
            meta[key] = value
    for key, value in (extra or {}).items():
        if value in (None, "", [], ()):
            continue
        if key not in meta:
            meta[key] = value
    meta["updated_at"] = updated_at or datetime.now().strftime("%Y-%m-%d")
    meta["source"] = str(source or "manual").strip() or "manual"
    head = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).rstrip("\n")
    return f"---\n{head}\n---\n{(body or '').strip()}\n"


def _refresh_graph(root: Path) -> tuple[bool, str]:
    try:
        memory_graph.rebuild_index(root)
        return True, ""
    except Exception as exc:  # noqa: BLE001 - 文件已写入，图谱失败交给下次查询重试
        return False, str(exc)


def _existing_duplicate(
    folder: Path,
    body: str,
) -> tuple[Path, dict[str, Any], str] | None:
    target_norm = _normalize_body(body)
    if not target_norm or not folder.is_dir():
        return None
    for path in sorted(folder.glob("*.md")):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        meta, existing_body = split_frontmatter(text)
        if str(meta.get("status") or "").strip().lower() == "deprecated":
            continue
        if _normalize_body(existing_body) != target_norm:
            continue
        title = str(meta.get("title") or "").strip()
        if not title:
            for line in existing_body.splitlines():
                cleaned = line.strip().lstrip("#").strip()
                if cleaned:
                    title = cleaned
                    break
        return path, meta, title or path.stem
    return None


def add_asset(
    root: Path | str,
    kind: str,
    body: str,
    *,
    project: str = "",
    title: str = "",
    category: str = "",
    tags: Sequence[str] = (),
    aliases: Sequence[str] = (),
    related: Sequence[str] = (),
    status: str = "confirmed",
    confidence: float | None = None,
    scope: Sequence[str] = (),
    valid_from: str = "",
    valid_to: str = "",
    evidence: Sequence[str] = (),
    evidence_notes: Sequence[str] = (),
    supersedes: Sequence[str] = (),
    source: str = "manual",
    asset_id: str = "",
    scenario: str = "",
    trigger_context: str = "",
    expected_behavior: str = "",
    updated_at: str = "",
    extra_meta: dict[str, Any] | None = None,
    change_reason: str = "",
    change_scenario: str = "",
    source_tool: str = "",
) -> dict[str, Any]:
    """正式写入一条资产，返回写入结果字典；提供变更原因/场景时同步生成变更记录。"""
    base = Path(root)
    if not base.is_dir():
        raise AssetWriteError(f"vault 目录不存在：{base}")
    clean_change_reason = str(change_reason or "").strip()
    clean_change_scenario = str(change_scenario or "").strip()
    if bool(clean_change_reason) != bool(clean_change_scenario):
        raise AssetWriteError("记录变更时 change_reason 与 change_scenario 必须同时填写")
    normalized_kind = str(kind or "").strip().lower()
    if normalized_kind not in ASSET_WRITE_KINDS:
        raise AssetWriteError(
            f"未知资产类型：{kind!r}，可选：{' / '.join(ASSET_WRITE_KINDS)}"
        )
    content = str(body or "").strip()
    if not content:
        raise AssetWriteError("资产正文不能为空")
    normalized_status = normalize_status(status)
    if not normalized_status:
        raise AssetWriteError(
            f"未知状态：{status!r}，可选：confirmed / inferred / candidate / deprecated"
        )
    if confidence not in (None, ""):
        parsed_conf = parse_confidence(confidence)
        if parsed_conf is None:
            raise AssetWriteError(f"置信度应为 0~1 之间的数字：{confidence!r}")
    else:
        parsed_conf = None
    clean_from = _validate_date(valid_from, field="valid_from")
    clean_to = _validate_date(valid_to, field="valid_to")
    if clean_from and clean_to and clean_to < clean_from:
        raise AssetWriteError(f"valid_to 不能早于 valid_from：{clean_from} > {clean_to}")

    clean_project = ""
    if normalized_kind == "memory":
        if str(project or "").strip():
            raise AssetWriteError("个人档案是全局资产，不支持项目归属")
    elif normalized_kind == "rule":
        if str(project or "").strip():
            clean_project = _validate_project(project)
    else:
        clean_project = _validate_project(project)

    extra: dict[str, Any] = {}
    clean_scenario = str(scenario or "").strip()
    if normalized_kind == "gotcha":
        if not clean_scenario:
            raise AssetWriteError("踩坑必须同时提供已存在的场景编号（scenario，如 S0001）")
        scenario_path = base / "projects" / clean_project / "scenarios" / f"{clean_scenario}.md"
        if not scenario_path.is_file():
            raise AssetWriteError(f"场景不存在：projects/{clean_project}/scenarios/{clean_scenario}.md")
        extra["scenario"] = clean_scenario
    elif clean_scenario:
        raise AssetWriteError("只有踩坑资产可以指定 scenario")

    if normalized_kind == "scenario":
        if trigger_context.strip():
            extra["trigger_context"] = trigger_context.strip()
        if expected_behavior.strip():
            extra["expected_behavior"] = expected_behavior.strip()
    if extra_meta:
        for key, value in extra_meta.items():
            if value in (None, "", [], ()):
                continue
            extra.setdefault(str(key), value)

    if normalized_kind == "memory":
        item, path, created = memory.add_memory(
            base,
            content,
            title=title,
            category=category or memory.CATEGORY_PREFERENCE,
            tags=tags,
            aliases=aliases,
            related=[*related, clean_scenario] if clean_scenario else related,
            source=source,
            asset_id=asset_id,
            status=normalized_status,
            confidence=parsed_conf,
            scope=scope,
            valid_from=clean_from,
            valid_to=clean_to,
            evidence=evidence,
            evidence_notes=evidence_notes,
            supersedes=supersedes,
        )
        refreshed, warning = _refresh_graph(base)
        result = {
            "created": created,
            "kind": "memory",
            "asset_id": item.asset_id,
            "qualified_id": item.asset_id,
            "project": "",
            "path": item.rel_path,
            "title": item.title,
            "category": item.category,
            "graph_refreshed": refreshed,
            "warning": warning,
        }
        if clean_change_reason:
            result["change_id"] = _record_asset_change(
                base, item.rel_path, "create" if created else "update",
                clean_change_reason, clean_change_scenario, source, source_tool,
            )
        return result

    folder = _asset_folder(base, normalized_kind, clean_project)
    if clean_project:
        ensure_project(base, clean_project)

    explicit_id = str(asset_id or "").strip()
    if explicit_id:
        if not _id_re(_PREFIX[normalized_kind]).match(explicit_id):
            raise AssetWriteError(
                f"资产 ID 应为 {_PREFIX[normalized_kind]} + 数字：{asset_id!r}"
            )
        target = folder / f"{explicit_id}.md"
        if target.exists():
            raise AssetWriteError(f"资产已存在：{explicit_id}")
        new_id = explicit_id
    else:
        duplicate = _existing_duplicate(folder, content)
        if duplicate is not None:
            dup_path, _meta, dup_title = duplicate
            dup_id = dup_path.stem
            qualified = f"{clean_project}/{dup_id}" if clean_project else dup_id
            return {
                "created": False,
                "kind": normalized_kind,
                "asset_id": dup_id,
                "qualified_id": qualified,
                "project": clean_project,
                "path": str(dup_path.relative_to(base)).replace("\\", "/"),
                "title": dup_title,
                "category": category or _DEFAULT_CATEGORY[normalized_kind],
                "graph_refreshed": False,
                "warning": "",
            }
        new_id = next_asset_id(base, normalized_kind, project=clean_project)
        target = folder / f"{new_id}.md"
        if target.exists():
            raise AssetWriteError(f"资产已存在：{new_id}")

    merged_related = string_list(list(related))
    if clean_scenario and clean_scenario not in merged_related:
        merged_related.append(clean_scenario)
    resolved_title = (title or "").strip() or _default_title(content)
    resolved_category = (
        (category or "").strip() or _DEFAULT_CATEGORY[normalized_kind]
    )
    text = render_asset(
        title=resolved_title,
        body=content,
        category=resolved_category,
        tags=tags,
        aliases=aliases,
        related=merged_related,
        status=normalized_status,
        confidence=parsed_conf,
        scope=scope,
        valid_from=clean_from,
        valid_to=clean_to,
        evidence=evidence,
        evidence_notes=evidence_notes,
        supersedes=supersedes,
        source=source,
        extra=extra,
        updated_at=updated_at,
    )
    folder.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".md.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(target)
    refreshed, warning = _refresh_graph(base)
    qualified = f"{clean_project}/{new_id}" if clean_project else new_id
    result = {
        "created": True,
        "kind": normalized_kind,
        "asset_id": new_id,
        "qualified_id": qualified,
        "project": clean_project,
        "path": str(target.relative_to(base)).replace("\\", "/"),
        "title": resolved_title,
        "category": resolved_category,
        "graph_refreshed": refreshed,
        "warning": warning,
    }
    if clean_change_reason:
        result["change_id"] = _record_asset_change(
            base, result["path"], "create", clean_change_reason,
            clean_change_scenario, source, source_tool,
        )
    return result


def _record_asset_change(
    base: Path, rel_path: str, action: str, reason: str, scenario: str, source: str, source_tool: str
) -> str:
    from server.vault import changes

    record = changes.record_change(
        base, targets=[rel_path], reason=reason, scenario=scenario,
        action=action, source=source, source_tool=source_tool,
    )
    return record["change_id"]


def update_asset_meta(path: Path | str, updates: dict[str, Any]) -> None:
    """就地更新一条资产的 frontmatter 字段，保留正文与其它元数据。"""
    target = Path(path)
    if not target.is_file():
        raise AssetWriteError(f"资产文件不存在：{target}")
    raw = target.read_text(encoding="utf-8")
    meta, body = split_frontmatter(raw)
    for key, value in updates.items():
        meta[key] = value
    head = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).rstrip("\n")
    text = f"---\n{head}\n---\n{body.strip()}\n"
    tmp = target.with_suffix(".md.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(target)


def refresh_graph(root: Path | str) -> tuple[bool, str]:
    """重建记忆图谱（供验收等改写元数据后的调用方使用）。"""
    return _refresh_graph(Path(root))


__all__ = [
    "ASSET_WRITE_KINDS",
    "AssetWriteError",
    "add_asset",
    "next_asset_id",
    "refresh_graph",
    "render_asset",
    "update_asset_meta",
]