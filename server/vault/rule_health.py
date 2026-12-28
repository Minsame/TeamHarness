"""个人金库资产健康度审计：结构孤岛 / 使用孤岛 / 效果异常 / 过时 / 重复 / 证据。

审计只产出「复核、合并、归档」建议，不自动删除或修改任何资产；
低使用频率不等于规则无效（安全红线、偶发故障规则价值高），所以孤岛只提示人工看一眼。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Sequence

from server.vault import memory_graph, rule_events
from server.vault.asset_meta import meta_fields, normalize_status, parse_confidence, split_frontmatter, string_list
from server.vault.manifest import scan_local

HEALTH_OK = "ok"
HEALTH_REVIEW = "review"
HEALTH_ORPHAN = "orphan"
HEALTH_STALE = "stale"
HEALTH_VALUES: tuple[str, ...] = (HEALTH_OK, HEALTH_REVIEW, HEALTH_ORPHAN, HEALTH_STALE)

_HEALTH_PRIORITY = {HEALTH_OK: 0, HEALTH_STALE: 1, HEALTH_ORPHAN: 2, HEALTH_REVIEW: 3}
_STRUCTURAL_EDGE_EXCLUDES = {"applies_to", "tagged_with"}
_EVENT_COUNT_FIELDS = (
    rule_events.EVENT_SURFACED,
    rule_events.EVENT_APPLIED,
    rule_events.EVENT_SUCCESS,
    rule_events.EVENT_FAILED,
    rule_events.EVENT_MISLEADING,
    rule_events.EVENT_NOT_APPLICABLE,
    rule_events.EVENT_CORRECTED,
    rule_events.EVENT_CONFLICT,
    rule_events.EVENT_TRIGGER_MISS,
    rule_events.EVENT_SCENARIO_PASS,
    rule_events.EVENT_SCENARIO_FAIL,
)


def _parse_date(raw: str) -> date | None:
    text = str(raw or "").strip()[:10]
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _mtime_date(path: Path) -> date | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).date()
    except OSError:
        return None


def _resolve_event_key(
    raw_id: str,
    event_project: str,
    assets: dict[str, Any],
) -> str:
    value = str(raw_id or "").strip().lstrip("/")
    if not value:
        return ""
    # 事件显式带项目时优先归到项目内同名资产，避免短 ID 被全局资产抢走
    if event_project:
        preferred = f"{event_project}/{value}"
        if preferred in assets:
            return preferred
    if value in assets:
        return value
    if "/" in value:
        project, short = value.split("/", 1)
        candidate = f"{project}/{short}"
        if candidate in assets:
            return candidate
    matches = [key for key, asset in assets.items() if asset.asset_id == value]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1 and event_project:
        preferred = f"{event_project}/{value}"
        if preferred in assets:
            return preferred
    return value


def _event_stats(events: Sequence[dict[str, Any]], assets: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], list[str]]:
    stats: dict[str, dict[str, Any]] = {}
    unmatched: list[str] = []

    def bucket(key: str) -> dict[str, Any]:
        if key not in stats:
            item: dict[str, Any] = {
                "total_events": 0,
                "last_event_at": "",
                "last_surfaced_at": "",
                "last_feedback_at": "",
            }
            for field in _EVENT_COUNT_FIELDS:
                item[field] = 0
            stats[key] = item
        return stats[key]

    for event in events:
        raw_id = str(event.get("asset_id") or "")
        key = _resolve_event_key(raw_id, str(event.get("project") or ""), assets)
        if not key:
            continue
        if key not in assets and key not in unmatched:
            unmatched.append(key)
        item = bucket(key)
        event_name = str(event.get("event") or "")
        stamp = str(event.get("ts") or "")
        item["total_events"] += 1
        if event_name in _EVENT_COUNT_FIELDS:
            item[event_name] += 1
        if stamp > item["last_event_at"]:
            item["last_event_at"] = stamp
        if event_name == rule_events.EVENT_SURFACED and stamp > item["last_surfaced_at"]:
            item["last_surfaced_at"] = stamp
        if event_name != rule_events.EVENT_SURFACED and stamp > item["last_feedback_at"]:
            item["last_feedback_at"] = stamp
    return stats, unmatched


def _structural_degrees(edges: Sequence[dict[str, Any]]) -> tuple[dict[str, int], dict[str, list[str]]]:
    degrees: dict[str, int] = {}
    targets: dict[str, list[str]] = {}
    for edge in edges:
        rel = str(edge.get("rel") or "")
        if rel in _STRUCTURAL_EDGE_EXCLUDES:
            continue
        src = str(edge.get("src") or "")
        dst = str(edge.get("dst") or "")
        if not src or not dst:
            continue
        degrees[src] = degrees.get(src, 0) + 1
        degrees[dst] = degrees.get(dst, 0) + 1
        targets.setdefault(src, []).append(dst)
    return degrees, targets


def _has_scenario_link(
    asset_key: str,
    related: Sequence[str],
    graph_targets: Sequence[str],
    assets: dict[str, Any],
) -> bool:
    for ref in related:
        value = str(ref or "").strip()
        if value.upper().startswith("S") and any(ch.isdigit() for ch in value):
            short = value.split("/")[-1].upper()
            if short.startswith("S") and any(ch.isdigit() for ch in short):
                return True
        resolved = _resolve_event_key(value, "", assets)
        target = assets.get(resolved)
        if target is not None and target.kind == "scenario":
            return True
    for dst in graph_targets:
        if dst in assets and assets[dst].kind == "scenario":
            return True
    return False


def _duplicate_pairs(
    active: dict[str, dict[str, Any]],
) -> dict[str, list[str]]:
    buckets: dict[tuple[str, str], list[str]] = {}
    for key, info in active.items():
        title = " ".join(str(info.get("title") or "").lower().split())
        if not title:
            continue
        bucket_key = (str(info.get("kind") or ""), title)
        buckets.setdefault(bucket_key, []).append(key)
    duplicates: dict[str, list[str]] = {}
    for keys in buckets.values():
        if len(keys) < 2:
            continue
        for key in keys:
            duplicates[key] = [other for other in keys if other != key]
    return duplicates


def _health_item(
    key: str,
    asset: Any,
    *,
    fields: dict[str, Any],
    raw_meta: dict[str, Any],
    events: dict[str, Any],
    graph_degree: int,
    graph_targets: Sequence[str],
    assets: dict[str, Any],
    duplicates: Sequence[str],
    today: date,
    stale_days: int,
    review_days: int,
    orphan_days: int,
    min_outcomes: int,
    max_fail_ratio: float,
) -> dict[str, Any]:
    reasons: list[str] = []
    recommendations: list[str] = []
    tags = fields["tags"]
    aliases = fields["aliases"]
    related = fields["related"]
    supersedes = fields["supersedes"]
    evidence = fields["evidence"]
    evidence_notes = string_list(raw_meta.get("evidence_notes"))
    has_links = bool(tags or aliases or related or supersedes or graph_degree > 0)

    updated = _parse_date(str(raw_meta.get("updated_at") or "")) or _mtime_date(asset.path)
    age_days = max((today - updated).days, 0) if updated else 0
    valid_to = _parse_date(fields["valid_to"])

    surfaced = int(events.get(rule_events.EVENT_SURFACED, 0))
    success = int(events.get(rule_events.EVENT_SUCCESS, 0)) + int(
        events.get(rule_events.EVENT_SCENARIO_PASS, 0)
    )
    adverse = (
        int(events.get(rule_events.EVENT_FAILED, 0))
        + int(events.get(rule_events.EVENT_SCENARIO_FAIL, 0))
        + int(events.get(rule_events.EVENT_MISLEADING, 0))
        + int(events.get(rule_events.EVENT_CORRECTED, 0))
        + int(events.get(rule_events.EVENT_CONFLICT, 0))
    )
    attempts = success + adverse

    # 1) 结构孤岛：没有标签 / 别名 / 关联 / 替代，也没有非标签、非项目归属的图谱关系边
    if not has_links:
        reasons.append("structural_orphan")
        recommendations.append("补充 related / tags / aliases，或把它关联到相关规则 / 场景")

    # 2) 使用孤岛：超过阈值天数从未被 surfaced，也没有任何人工 / 模型反馈
    if age_days >= orphan_days and surfaced == 0 and int(events.get("total_events", 0)) == 0:
        reasons.append("unused_orphan")
        recommendations.append("长期未被参考：复核是否仍有效，或补充触发标签 / 别名后保留")

    # 3) 效果异常：多次失败、被纠正、误导、冲突或该触发未触发
    if attempts >= min_outcomes and adverse > success and adverse / attempts > max_fail_ratio:
        reasons.append("effect_failing")
        recommendations.append("多次使用效果不佳：复核规则表述或将其归档 / 合并")
    if int(events.get(rule_events.EVENT_TRIGGER_MISS, 0)) > 0:
        reasons.append("trigger_miss")
        recommendations.append("出现过该触发未触发：补充触发场景描述、应用范围或关联场景")
    if int(events.get(rule_events.EVENT_MISLEADING, 0)) > 0 or int(
        events.get(rule_events.EVENT_CORRECTED, 0)
    ) > 0:
        reasons.append("effect_misleading")
        recommendations.append("规则曾误导或被纠正：核对适用边界，必要时收紧 scope")
    if int(events.get(rule_events.EVENT_CONFLICT, 0)) > 0:
        reasons.append("conflict_reported")
        recommendations.append("与其它规则 / 场景冲突：定位冲突对象并明确优先级或合并")

    # 4) 踩坑必须配场景
    if asset.kind == "gotcha" and not _has_scenario_link(key, related, graph_targets, assets):
        reasons.append("missing_scenario")
        recommendations.append("为踩坑补充可回测的 scenarios/Sxxx 并写入 related")

    # 5) 证据只剩本机 ID：换机或观察过期后无法追溯
    if evidence and not evidence_notes:
        reasons.append("evidence_ids_only")
        recommendations.append("补充 evidence_notes 简短证据摘要，避免观察 ID 过期或换机后悬空")

    # 6) 重复标题
    if duplicates:
        reasons.append("possible_duplicate")
        recommendations.append("与 " + ", ".join(duplicates) + " 标题重复：核对是否合并或加别名区分")

    # 7) 过时：有效期临近 / 已过期，或长期未更新
    stale_reasons: list[str] = []
    if valid_to is not None:
        if valid_to < today:
            reasons.append("expired")
            stale_reasons.append("expired")
            recommendations.append("已过有效期：确认失效归档，或更新 valid_to")
        elif (valid_to - today).days <= stale_days:
            reasons.append("valid_to_soon")
            stale_reasons.append("valid_to_soon")
            recommendations.append("临近失效日期：复核后更新有效期或归档")
    if age_days > review_days:
        reasons.append("review_overdue")
        stale_reasons.append("review_overdue")
        recommendations.append("长期未复核：抽空确认是否仍符合当前做法")

    if any(
        reason in {
            "effect_failing",
            "trigger_miss",
            "effect_misleading",
            "conflict_reported",
            "missing_scenario",
            "evidence_ids_only",
            "possible_duplicate",
        }
        for reason in reasons
    ):
        health = HEALTH_REVIEW
    elif "structural_orphan" in reasons or "unused_orphan" in reasons:
        health = HEALTH_ORPHAN
    elif stale_reasons:
        health = HEALTH_STALE
    else:
        health = HEALTH_OK

    return {
        "id": key,
        "asset_id": asset.asset_id,
        "kind": asset.kind,
        "project": asset.project,
        "path": asset.rel_path,
        "title": fields["title"] or asset.asset_id,
        "metadata_status": normalize_status(fields["status"]) or "confirmed",
        "health": health,
        "reasons": reasons,
        "recommendations": recommendations,
        "structure": {
            "tags": list(tags),
            "aliases": list(aliases),
            "related": list(related),
            "supersedes": list(supersedes),
            "graph_degree": graph_degree,
            "has_links": has_links,
        },
        "evidence": {
            "ids": list(evidence),
            "notes": list(evidence_notes),
        },
        "metrics": {
            "surfaced": surfaced,
            "applied": int(events.get(rule_events.EVENT_APPLIED, 0)),
            "success": success,
            "failed": int(events.get(rule_events.EVENT_FAILED, 0)),
            "misleading": int(events.get(rule_events.EVENT_MISLEADING, 0)),
            "not_applicable": int(events.get(rule_events.EVENT_NOT_APPLICABLE, 0)),
            "corrected": int(events.get(rule_events.EVENT_CORRECTED, 0)),
            "conflict": int(events.get(rule_events.EVENT_CONFLICT, 0)),
            "trigger_miss": int(events.get(rule_events.EVENT_TRIGGER_MISS, 0)),
            "scenario_pass": int(events.get(rule_events.EVENT_SCENARIO_PASS, 0)),
            "scenario_fail": int(events.get(rule_events.EVENT_SCENARIO_FAIL, 0)),
            "attempts": attempts,
            "adverse": adverse,
            "total_events": int(events.get("total_events", 0)),
            "last_event_at": str(events.get("last_event_at") or ""),
            "last_surfaced_at": str(events.get("last_surfaced_at") or ""),
            "last_feedback_at": str(events.get("last_feedback_at") or ""),
        },
        "age_days": age_days,
        "updated_at": updated.isoformat() if updated else "",
        "valid_to": fields["valid_to"],
        "confidence": parse_confidence(raw_meta.get("confidence")),
    }


def audit_vault(
    root: Path | str,
    *,
    as_of: str = "",
    stale_days: int = 30,
    review_days: int = 180,
    orphan_days: int = 30,
    min_outcomes: int = 2,
    max_fail_ratio: float = 0.5,
) -> dict[str, Any]:
    """审计 vault 中的规则 / 踩坑 / 场景 / 个人档案，返回健康度报告。"""
    base = Path(root)
    if not base.is_dir():
        raise ValueError(f"vault 目录不存在：{base}")
    today = _parse_date(as_of) or date.today()
    assets = scan_local(base)
    events = rule_events.list_events(base, include_synced=True)
    stats, unmatched = _event_stats(events, assets)

    warnings: list[str] = []
    try:
        edges = memory_graph.graph_edges(base, include_inactive=True)
    except Exception as exc:  # noqa: BLE001 - 图谱不可用时结构孤岛退化为元数据判断
        edges = []
        warnings.append(f"读取图谱关系失败，结构孤岛仅按元数据判断：{exc}")
    degrees, graph_targets = _structural_degrees(edges)

    active_map: dict[str, dict[str, Any]] = {}
    skipped_deprecated: list[str] = []
    loaded: dict[str, tuple[Any, str, dict[str, Any], dict[str, Any]]] = {}
    for key, asset in assets.items():
        try:
            text = asset.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        raw_meta, _body = split_frontmatter(text)
        fields = meta_fields(text)
        status = normalize_status(fields["status"]) or "confirmed"
        loaded[key] = (asset, text, raw_meta, fields)
        if status == "deprecated":
            skipped_deprecated.append(key)
            continue
        active_map[key] = {"kind": asset.kind, "title": fields["title"] or asset.asset_id}

    duplicate_map = _duplicate_pairs(active_map)
    items: list[dict[str, Any]] = []
    for key, (asset, _text, raw_meta, fields) in loaded.items():
        if key in skipped_deprecated:
            continue
        items.append(
            _health_item(
                key,
                asset,
                fields=fields,
                raw_meta=raw_meta,
                events=stats.get(key, {}),
                graph_degree=degrees.get(key, 0),
                graph_targets=graph_targets.get(key, []),
                assets=assets,
                duplicates=duplicate_map.get(key, []),
                today=today,
                stale_days=stale_days,
                review_days=review_days,
                orphan_days=orphan_days,
                min_outcomes=min_outcomes,
                max_fail_ratio=max_fail_ratio,
            )
        )
    items.sort(key=lambda row: (-_HEALTH_PRIORITY.get(row["health"], 0), row["id"]))

    by_health = {name: 0 for name in HEALTH_VALUES}
    by_kind: dict[str, int] = {}
    alerts: list[dict[str, Any]] = []
    for row in items:
        by_health[row["health"]] = by_health.get(row["health"], 0) + 1
        by_kind[row["kind"]] = by_kind.get(row["kind"], 0) + 1
        if row["health"] != HEALTH_OK:
            alerts.append(
                {
                    "id": row["id"],
                    "health": row["health"],
                    "reasons": row["reasons"],
                    "title": row["title"],
                }
            )

    return {
        "ok": True,
        "as_of": today.isoformat(),
        "vault_root": str(base),
        "thresholds": {
            "stale_days": stale_days,
            "review_days": review_days,
            "orphan_days": orphan_days,
            "min_outcomes": min_outcomes,
            "max_fail_ratio": max_fail_ratio,
        },
        "counts": {
            "total": len(items),
            "by_health": by_health,
            "by_kind": by_kind,
            "skipped_deprecated": len(skipped_deprecated),
            "events_total": len(events),
            "unmatched_event_assets": len(unmatched),
        },
        "unmatched_event_assets": unmatched,
        "alerts": alerts,
        "assets": items,
        "warnings": warnings,
    }


def render_audit_report(report: dict[str, Any], *, limit: int = 50) -> str:
    """把审计报告渲染成便于人读的文本（CLI 非 JSON 输出）。"""
    counts = report.get("counts") or {}
    by_health = counts.get("by_health") or {}
    lines = [
        f"资产健康度审计（截至 {report.get('as_of', '')}）：共 {counts.get('total', 0)} 条有效资产",
        (
            f"  正常 {by_health.get(HEALTH_OK, 0)}，待复核 {by_health.get(HEALTH_REVIEW, 0)}，"
            f"孤岛 {by_health.get(HEALTH_ORPHAN, 0)}，过时 {by_health.get(HEALTH_STALE, 0)}"
        ),
        f"  使用事件 {counts.get('events_total', 0)} 条；已失效归档跳过 {counts.get('skipped_deprecated', 0)} 条",
    ]
    warnings = report.get("warnings") or []
    for warning in warnings:
        lines.append(f"  警告：{warning}")
    rows = [row for row in report.get("assets") or [] if row.get("health") != HEALTH_OK]
    if not rows:
        lines.append("没有需要关注的资产。")
        return "\n".join(lines)
    labels = {
        HEALTH_REVIEW: "待复核",
        HEALTH_ORPHAN: "孤岛",
        HEALTH_STALE: "过时",
    }
    shown = rows[:limit] if limit else rows
    for row in shown:
        lines.append(
            f"- [{labels.get(row['health'], row['health'])}] {row['id']} {row['title']}："
            + "、".join(row.get("reasons") or [])
        )
        for rec in row.get("recommendations") or []:
            lines.append(f"    · {rec}")
    if limit and len(rows) > limit:
        lines.append(f"  ……另有 {len(rows) - limit} 条（--json 查看全量）")
    return "\n".join(lines)


__all__ = [
    "HEALTH_OK",
    "HEALTH_ORPHAN",
    "HEALTH_REVIEW",
    "HEALTH_STALE",
    "HEALTH_VALUES",
    "audit_vault",
    "render_audit_report",
]