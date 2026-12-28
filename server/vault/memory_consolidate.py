"""短期观察到长期个人记忆的夜间整理与画像推演。

输入：侧车 observations 表中 pending 的观察（对话中实时写入，不进 Git）。
处理：模型从观察中抽取稳定的偏好 / 个人信息 / 常用语 / 描述对象与实体关系，
      与现有个人档案去重、检查冲突，高置信才自动落盘，低置信保留待人工确认。

红线：
- 只由模型产出候选，枚举外动作、缺证据、低置信度、目标不是个人档案的全部转待确认；
- 不覆盖或回写规则正文，规则只在图谱里建立推断关系边；
- 旧事实不静默删除：用 status=deprecated + valid_to + superseded_by 标记失效；
- 没配模型时只做确定性去重（与已有个人档案完全相同的观察），其余保留 pending。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Sequence

from server.distill_personal.schema_validator import chat_with_schema
from server.vault import memory, memory_graph
from server.vault.asset_meta import parse_confidence, string_list

logger = logging.getLogger(__name__)

PROMPT_VERSION = "memory-consolidate-v1"
CONFIDENCE_FLOOR = 0.75
DEDUP_SIMILARITY = 0.9
MAX_OBSERVATIONS = 50
CONSOLIDATE_DIR_RELPATH = "distilled/memory-consolidate"

ACTIONS = ("create", "supersede", "relate", "discard", "noop")

CONSOLIDATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": list(ACTIONS)},
                    "category": {"type": "string", "enum": list(memory.CATEGORIES)},
                    "title": {"type": "string"},
                    "statement": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "aliases": {"type": "array", "items": {"type": "string"}},
                    "related": {"type": "array", "items": {"type": "string"}},
                    "scope": {"type": "array", "items": {"type": "string"}},
                    "confidence": {"type": "number"},
                    "evidence": {"type": "array", "items": {"type": "string"}},
                    "target_id": {"type": "string"},
                    "relations": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "src": {"type": "string"},
                                "rel": {"type": "string"},
                                "dst": {"type": "string"},
                                "confidence": {"type": "number"},
                                "evidence": {"type": "array", "items": {"type": "string"}},
                            },
                            "required": ["src", "rel", "dst"],
                        },
                    },
                    "reason": {"type": "string"},
                },
                "required": ["action", "confidence", "reason"],
            },
        }
    },
    "required": ["items"],
}

_SYSTEM_PROMPT = """你是个人长期记忆整理器。输入是用户近期对话中的短期观察（observations）和已有个人档案 / 规则目录。
你的任务是把观察中稳定、可复用、有证据的信息沉淀为个人记忆或实体关系；不要复述所有内容，不要编造观察之外的信息。

输出 JSON：{"items": [...]}，每个 item：
- action:
  - "create": 新建个人档案（偏好 / 个人信息 / 近期关注 / 常用语 / 描述对象）
  - "supersede": 新事实替代已有个人档案，必须给 target_id（仅限 M 开头的个人档案 ID）
  - "relate": 只建立实体 / 规则 / 档案之间的关系边，不新建个人档案
  - "discard": 观察是一次性噪声或不再有效
  - "noop": 观察没有可沉淀信息，且无需保留
- category: preference / profile / context / term / entity（create / supersede 时必填）
- title: 简短标题（常用语填说法本身，描述对象填实体名）
- statement: 独立可读的一句事实（create / supersede 时必填，不要写“用户刚才说”等上下文）
- tags / aliases / related / scope: 可为空；related 填已有资产 ID
- confidence: 0~1，表示该结论有证据支撑且值得长期保存的把握
- evidence: 必须填 observation ID 列表，指向本批 observations 中支持该结论的条目
- target_id: supersede 时必填，必须是目录里已有的个人档案 ID
- relations: 关系数组，元素 {"src","rel","dst","confidence","evidence"}；
  src / dst 可以用已有资产 ID、实体名或规则 ID；rel 用英文 snake_case（如 related_to / applies_to /
  depends_on / derived_from / conflicts_with / prefers / uses / part_of）
- reason: 一句话说明为什么这样处理

规则：
1. 每条 observation 至少要在一个 item 中被覆盖（create/supersede/relate/discard/noop 均可）；证据不足用 noop 或 discard。
2. 已有个人档案与观察一致时，不要重复 create，可用 relate 补充关系或在已有条目上增加证据；
   与已有个人档案冲突或明确更新时用 supersede，并给 target_id。
3. 不要通过 supersede 修改规则 / 踩坑 / 场景；规则条目的关系只能用 relate 建立边。
4. 把握不足时降低 confidence，不要硬猜；< 0.75 会转人工确认而不是直接写入。"""


def _render_catalog(nodes: Sequence[dict[str, Any]], *, limit: int = 300) -> str:
    lines: list[str] = []
    for node in nodes[:limit]:
        if node.get("kind") in ("tag", "reference"):
            continue
        extras: list[str] = []
        if node.get("category"):
            extras.append(f"分类={node['category']}")
        if node.get("aliases"):
            extras.append("别名=" + "、".join(node["aliases"]))
        suffix = f"（{'；'.join(extras)}）" if extras else ""
        lines.append(
            f"- {node.get('id')} [{node.get('kind')}] {node.get('title')}：{node.get('summary')}{suffix}"
        )
    return "\n".join(lines) if lines else "（暂无已有资产）"


def _render_observations(observations: Sequence[dict[str, Any]]) -> str:
    lines: list[str] = []
    for obs in observations:
        meta: list[str] = [f"id={obs['id']}", f"category={obs['category']}"]
        if obs.get("scope"):
            meta.append("scope=" + ",".join(obs["scope"]))
        if obs.get("occurred_at"):
            meta.append(f"at={obs['occurred_at']}")
        lines.append(f"- [{'；'.join(meta)}] {obs['text']}")
    return "\n".join(lines)


def _norm_text(text: str) -> str:
    return " ".join((text or "").split())


def _find_similar_memory(
    items: Sequence[memory.MemoryItem], statement: str
) -> memory.MemoryItem | None:
    target = _norm_text(statement)
    if not target:
        return None
    for item in items:
        if item.status == "deprecated":
            continue
        candidate = _norm_text(item.body or item.statement)
        if not candidate:
            continue
        if candidate == target:
            return item
        if SequenceMatcher(None, candidate, target).ratio() >= DEDUP_SIMILARITY:
            return item
    return None


def _merge_scope(existing: Sequence[str], additions: Sequence[str]) -> list[str]:
    merged = string_list(list(existing))
    for item in string_list(list(additions)):
        if item not in merged:
            merged.append(item)
    return merged


def _evidence_ids(
    raw_evidence: Any, batch_ids: set[str], *, require_single_fallback: bool = True
) -> list[str]:
    raw_items = string_list(raw_evidence)
    ids = [item for item in raw_items if item in batch_ids]
    # 只有模型没写 evidence 且本批恰好一条观察时才可回退；
    # 明确写了却不属于本批的 evidence 不能张冠李戴到唯一观察上。
    if not ids and not raw_items and require_single_fallback and len(batch_ids) == 1:
        ids = list(batch_ids)
    return ids


def _audit_dir(root: Path) -> Path:
    return root / CONSOLIDATE_DIR_RELPATH


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text + "\n")


def _append_unique(target: list[str], values: Sequence[str]) -> None:
    for value in values:
        if value not in target:
            target.append(value)


def _empty_report(*, observations: int) -> dict[str, Any]:
    return {
        "ok": True,
        "status": "success",
        "prompt_version": PROMPT_VERSION,
        "observations": observations,
        "created": [],
        "updated": [],
        "superseded": [],
        "relations": [],
        "discarded": [],
        "noop": [],
        "pending": [],
        "errors": [],
        "needs_llm": [],
    }


def _load_existing_memories(root: Path) -> list[memory.MemoryItem]:
    return memory.list_memories(root)


def _consume(
    root: Path,
    obs_id: str,
    *,
    status: str,
    result_ids: Sequence[str] = (),
    consumed_at: str,
) -> None:
    memory_graph.consume_observation(
        root,
        obs_id,
        status=status,
        result_ids=result_ids,
        consumed_at=consumed_at,
    )


def _apply_relations(
    root: Path,
    item: dict[str, Any],
    *,
    evidence_ids: Sequence[str],
    confidence: float,
    obs_by_id: dict[str, dict[str, Any]],
    date_text: str,
    report: dict[str, Any],
    pending_obs_ids: set[str],
    applied_obs_ids: set[str],
) -> None:
    relations = item.get("relations")
    if not isinstance(relations, list):
        return
    for rel_item in relations:
        if not isinstance(rel_item, dict):
            report["errors"].append("relations 中存在非对象条目")
            continue
        src = str(rel_item.get("src") or "").strip()
        rel = str(rel_item.get("rel") or "").strip()
        dst = str(rel_item.get("dst") or "").strip()
        if not src or not rel or not dst:
            report["errors"].append(f"关系边缺少 src/rel/dst：{rel_item!r}")
            pending_obs_ids.update(evidence_ids)
            report["pending"].append(
                {
                    "action": "relate",
                    "confidence": confidence,
                    "reason": "关系边缺少 src/rel/dst",
                    "relation": rel_item,
                    "evidence": list(evidence_ids),
                }
            )
            continue
        rel_evidence = _evidence_ids(rel_item.get("evidence"), set(obs_by_id))
        if not rel_evidence:
            rel_evidence = list(evidence_ids)
        if not rel_evidence:
            pending_obs_ids.update(evidence_ids)
            report["pending"].append(
                {
                    "action": "relate",
                    "confidence": confidence,
                    "reason": "关系边缺少 observation 证据",
                    "relation": rel_item,
                    "evidence": [],
                }
            )
            continue
        raw_rel_conf = rel_item.get("confidence")
        rel_conf = (
            parse_confidence(raw_rel_conf) if raw_rel_conf not in (None, "") else confidence
        )
        effective = min(confidence, rel_conf if rel_conf is not None else confidence)
        if effective < CONFIDENCE_FLOOR:
            pending_obs_ids.update(rel_evidence)
            report["pending"].append(
                {
                    "action": "relate",
                    "confidence": effective,
                    "reason": "关系边置信度低于阈值，待人工确认",
                    "relation": rel_item,
                    "evidence": rel_evidence,
                }
            )
            continue
        try:
            src_id = memory_graph.resolve_or_create_entity(
                root,
                src,
                confidence=effective,
                evidence=rel_evidence,
            )
            dst_id = memory_graph.resolve_or_create_entity(
                root,
                dst,
                confidence=effective,
                evidence=rel_evidence,
            )
            edge = memory_graph.add_inferred_edge(
                root,
                src_id,
                rel,
                dst_id,
                confidence=effective,
                evidence=rel_evidence,
                valid_from=date_text,
            )
        except Exception as exc:  # noqa: BLE001 - 单条关系失败不影响整批
            logger.warning("整理关系边失败 %s -%s-> %s：%s", src, rel, dst, exc)
            report["errors"].append(f"关系边写入失败：{src} -{rel}-> {dst}：{exc}")
            pending_obs_ids.update(rel_evidence)
            report["pending"].append(
                {
                    "action": "relate",
                    "confidence": effective,
                    "reason": f"关系边写入失败：{exc}",
                    "relation": rel_item,
                    "evidence": rel_evidence,
                }
            )
            continue
        applied_obs_ids.update(rel_evidence)
        report["relations"].append(
            {
                "src": src_id,
                "rel": edge["rel"],
                "dst": dst_id,
                "confidence": round(effective, 4),
                "evidence": rel_evidence,
            }
        )


def _format_evidence_note(obs: dict[str, Any], *, max_chars: int = 180) -> str:
    text = " ".join(str(obs.get("text") or "").split())
    if not text:
        return ""
    return f"{obs.get('id', '')}: {text[:max_chars]}"


def _evidence_notes(
    evidence_ids: Sequence[str],
    obs_by_id: dict[str, dict[str, Any]],
    *,
    limit: int = 5,
) -> list[str]:
    """把观察 ID 对应的简短摘要持久化到档案，避免过期 / 换机后证据悬空。"""
    notes: list[str] = []
    for obs_id in evidence_ids:
        obs = obs_by_id.get(obs_id)
        if not obs:
            continue
        note = _format_evidence_note(obs)
        if note and note not in notes:
            notes.append(note)
        if len(notes) >= limit:
            break
    return notes


def _create_or_update_memory(
    root: Path,
    *,
    item: dict[str, Any],
    statement: str,
    category: str,
    confidence: float,
    evidence_ids: Sequence[str],
    existing_memories: list[memory.MemoryItem],
    date_text: str,
    report: dict[str, Any],
    pending_obs_ids: set[str],
    applied_obs_ids: set[str],
    obs_by_id: dict[str, dict[str, Any]],
    target_id: str = "",
    action: str = "create",
) -> None:
    title = str(item.get("title") or "").strip()
    tags = string_list(item.get("tags"))
    aliases = string_list(item.get("aliases"))
    related = string_list(item.get("related"))
    scope = string_list(item.get("scope"))
    evidence_notes = _evidence_notes(evidence_ids, obs_by_id)

    if action == "supersede":
        if not target_id or not target_id.startswith(memory.MEMORY_PREFIX):
            reason = f"supersede 的 target_id 不是个人档案：{target_id!r}"
            pending_obs_ids.update(evidence_ids)
            report["pending"].append(
                {
                    "action": action,
                    "confidence": confidence,
                    "reason": reason,
                    "statement": statement,
                    "target_id": target_id,
                    "evidence": list(evidence_ids),
                }
            )
            return
        target = next((m for m in existing_memories if m.asset_id == target_id), None)
        if target is None:
            reason = f"要替代的个人档案不存在：{target_id}"
            pending_obs_ids.update(evidence_ids)
            report["pending"].append(
                {
                    "action": action,
                    "confidence": confidence,
                    "reason": reason,
                    "statement": statement,
                    "target_id": target_id,
                    "evidence": list(evidence_ids),
                }
            )
            return
        similar_target = _find_similar_memory([target], statement)
        if similar_target is not None:
            # 新陈述与旧条目几乎是同一条：不新建也不失效旧条目，只补证据
            updated = memory.update_memory_fields(
                root,
                target.asset_id,
                status="inferred" if target.status == "candidate" else None,
                confidence=max(float(target.confidence or 0.0), confidence),
                scope=_merge_scope(target.scope, scope),
                evidence_add=evidence_ids,
                evidence_notes_add=evidence_notes,
                tags_add=tags,
                aliases_add=aliases,
                related_add=related,
                updated_at=date_text,
            )
            existing_memories[:] = [
                updated if current.asset_id == updated.asset_id else current
                for current in existing_memories
            ]
            applied_obs_ids.update(evidence_ids)
            _append_unique(report["updated"], [updated.asset_id])
            _apply_relations(
                root,
                item,
                evidence_ids=evidence_ids,
                confidence=confidence,
                obs_by_id=obs_by_id,
                date_text=date_text,
                report=report,
                pending_obs_ids=pending_obs_ids,
                applied_obs_ids=applied_obs_ids,
            )
            return
        if target_id not in related:
            related.append(target_id)

    similar = None if action == "supersede" else _find_similar_memory(existing_memories, statement)
    if similar is not None:
        updated = memory.update_memory_fields(
            root,
            similar.asset_id,
            confidence=max(float(similar.confidence or 0.0), confidence),
            scope=_merge_scope(similar.scope, scope),
            evidence_add=evidence_ids,
            evidence_notes_add=evidence_notes,
            tags_add=tags,
            aliases_add=aliases,
            related_add=related,
            updated_at=date_text,
        )
        existing_memories[:] = [
            updated if current.asset_id == updated.asset_id else current
            for current in existing_memories
        ]
        applied_obs_ids.update(evidence_ids)
        _append_unique(report["updated"], [updated.asset_id])
        _apply_relations(
            root,
            item,
            evidence_ids=evidence_ids,
            confidence=confidence,
            obs_by_id=obs_by_id,
            date_text=date_text,
            report=report,
            pending_obs_ids=pending_obs_ids,
            applied_obs_ids=applied_obs_ids,
        )
        return

    created_item, path, created = memory.add_memory(
        root,
        statement,
        title=title,
        category=category,
        tags=tags,
        aliases=aliases,
        related=related,
        source="nightly-consolidate",
        status="inferred",
        confidence=confidence,
        scope=scope,
        valid_from=date_text,
        evidence=evidence_ids,
        evidence_notes=evidence_notes,
        supersedes=[target_id] if action == "supersede" and target_id else (),
    )
    if not created:
        updated = memory.update_memory_fields(
            root,
            created_item.asset_id,
            confidence=max(float(created_item.confidence or 0.0), confidence),
            scope=_merge_scope(created_item.scope, scope),
            evidence_add=evidence_ids,
            evidence_notes_add=evidence_notes,
            tags_add=tags,
            aliases_add=aliases,
            related_add=related,
            updated_at=date_text,
        )
        existing_memories[:] = [
            updated if current.asset_id == updated.asset_id else current
            for current in existing_memories
        ]
        applied_obs_ids.update(evidence_ids)
        _append_unique(report["updated"], [updated.asset_id])
    else:
        existing_memories.append(created_item)
        applied_obs_ids.update(evidence_ids)
        _append_unique(report["created"], [created_item.asset_id])
        if action == "supersede" and target_id and created_item.asset_id != target_id:
            old = memory.update_memory_fields(
                root,
                target_id,
                status="deprecated",
                valid_to=date_text,
                superseded_by=created_item.asset_id,
                updated_at=date_text,
            )
            existing_memories[:] = [
                old if current.asset_id == old.asset_id else current
                for current in existing_memories
            ]
            report["superseded"].append(
                {
                    "old": target_id,
                    "new": created_item.asset_id,
                    "valid_to": date_text,
                }
            )
        _apply_relations(
            root,
            item,
            evidence_ids=evidence_ids,
            confidence=confidence,
            obs_by_id=obs_by_id,
            date_text=date_text,
            report=report,
            pending_obs_ids=pending_obs_ids,
            applied_obs_ids=applied_obs_ids,
        )


def _deterministic_no_llm(
    root: Path,
    observations: Sequence[dict[str, Any]],
    *,
    write: bool,
    consumed_at: str,
) -> dict[str, Any]:
    """无模型路径：只把与已有个人档案完全相同的观察合并证据。"""
    report = _empty_report(observations=len(observations))
    existing = _load_existing_memories(root)
    by_norm = {
        _norm_text(item.body or item.statement): item
        for item in existing
        if _norm_text(item.body or item.statement)
    }
    remaining: list[str] = []
    for obs in observations:
        matched = by_norm.get(_norm_text(obs["text"]))
        if matched is None:
            remaining.append(obs["id"])
            continue
        if write:
            note = _format_evidence_note(obs)
            updated = memory.update_memory_fields(
                root,
                matched.asset_id,
                evidence_add=[obs["id"]],
                evidence_notes_add=[note] if note else [],
                updated_at=consumed_at[:10],
            )
            _consume(
                root,
                obs["id"],
                status="consolidated",
                result_ids=[updated.asset_id],
                consumed_at=consumed_at,
            )
            _append_unique(report["updated"], [updated.asset_id])
        else:
            report.setdefault("planned", []).append(
                {"action": "update", "target_id": matched.asset_id, "evidence": [obs["id"]]}
            )
    report["needs_llm"] = remaining
    report["status"] = "skipped" if remaining else "success"
    report["reason"] = "未配置模型，仅做确定性去重" if remaining else ""
    return report


def consolidate_memories(
    root: Path | str,
    *,
    llm: Any | None = None,
    now: datetime | None = None,
    write: bool = True,
    max_observations: int = MAX_OBSERVATIONS,
) -> dict[str, Any]:
    """跑一次个人记忆整理；返回可序列化报告。"""
    base = Path(root)
    when = now or datetime.now()
    stamp = when.isoformat(timespec="seconds")
    date_text = when.strftime("%Y-%m-%d")

    observations = memory_graph.list_observations(
        base,
        status="pending",
        limit=max_observations,
        now=stamp,
    )
    if not observations:
        report = _empty_report(observations=0)
        report["status"] = "empty"
        report["message"] = "没有待整理的短期观察"
        return report

    if llm is None:
        report = _deterministic_no_llm(
            base, observations, write=write, consumed_at=stamp
        )
        if write:
            if report.get("updated"):
                try:
                    memory_graph.rebuild_index(base)
                except Exception as exc:  # noqa: BLE001 - 文件已写，图谱重建失败留给下次重试
                    logger.warning("整理后重建图谱失败：%s", exc)
                    report["errors"].append(f"整理后重建图谱失败：{exc}")
                    report["ok"] = False
            _write_audit(base, report, observations, when)
        return report

    try:
        catalog = memory_graph.graph_nodes(base, include_inactive=True, limit=500)
    except Exception as exc:  # noqa: BLE001 - 图谱不可用时仍允许整理个人档案
        logger.warning("读取图谱目录失败，改为只带个人档案目录：%s", exc)
        catalog = [
            {
                "id": item.asset_id,
                "kind": "memory",
                "title": item.title,
                "summary": item.statement,
                "category": item.category,
                "aliases": item.aliases,
            }
            for item in _load_existing_memories(base)
        ]

    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {
            "role": "user",
            "content": "## 已有资产目录\n"
            + _render_catalog(catalog)
            + "\n\n## 本批短期观察\n"
            + _render_observations(observations),
        },
    ]
    try:
        result = chat_with_schema(llm, messages=messages, schema=CONSOLIDATE_SCHEMA)
    except Exception as exc:  # noqa: BLE001 - 模型异常不能吞掉观察
        logger.warning("记忆整理模型调用失败：%s", exc)
        report = _empty_report(observations=len(observations))
        report["ok"] = False
        report["status"] = "error"
        report["errors"].append(f"模型调用异常：{exc}")
        if write:
            _write_audit(base, report, observations, when)
        return report

    if not result.success:
        report = _empty_report(observations=len(observations))
        report["ok"] = False
        report["status"] = "error"
        report["errors"].append(f"模型输出不符合 schema：{result.last_error}")
        if write:
            _write_audit(base, report, observations, when)
        return report

    raw_items = (result.data or {}).get("items") or []
    if not isinstance(raw_items, list):
        raw_items = []
    report = _empty_report(observations=len(observations))
    report["items_received"] = len(raw_items)

    if not write:
        report["dry_run"] = True
        report["planned"] = [item for item in raw_items if isinstance(item, dict)]
        return report

    obs_by_id = {obs["id"]: obs for obs in observations}
    batch_ids = set(obs_by_id)
    existing = _load_existing_memories(base)
    applied_obs_ids: set[str] = set()
    pending_obs_ids: set[str] = set()
    discarded_obs_ids: set[str] = set()
    noop_obs_ids: set[str] = set()
    obs_result_ids: dict[str, list[str]] = {}

    def register_result(obs_ids: Sequence[str], result_ids: Sequence[str]) -> None:
        for obs_id in obs_ids:
            _append_unique(obs_result_ids.setdefault(obs_id, []), result_ids)

    for raw_item in raw_items:
        if not isinstance(raw_item, dict):
            report["errors"].append(f"忽略非对象 item：{raw_item!r}")
            continue
        action = str(raw_item.get("action") or "").strip().lower()
        reason = str(raw_item.get("reason") or "").strip()
        confidence = parse_confidence(raw_item.get("confidence"))
        if confidence is None:
            confidence = 0.0
        if action not in ACTIONS:
            report["errors"].append(f"忽略未知动作：{action!r}")
            pending_obs_ids.update(_evidence_ids(raw_item.get("evidence"), batch_ids))
            report["pending"].append(
                {
                    "action": action,
                    "confidence": confidence,
                    "reason": f"未知动作，待人工确认：{action!r}",
                    "evidence": _evidence_ids(raw_item.get("evidence"), batch_ids),
                }
            )
            continue

        evidence_ids = _evidence_ids(raw_item.get("evidence"), batch_ids)
        if action == "discard":
            if not evidence_ids:
                report["errors"].append("discard 缺少有效 evidence，未执行")
                report["pending"].append(
                    {
                        "action": action,
                        "confidence": confidence,
                        "reason": "discard 缺少有效 evidence",
                        "evidence": [],
                    }
                )
                continue
            discarded_obs_ids.update(evidence_ids)
            _append_unique(report["discarded"], evidence_ids)
            continue

        if action == "noop":
            if not evidence_ids:
                report["errors"].append("noop 缺少有效 evidence，未执行")
                report["pending"].append(
                    {
                        "action": action,
                        "confidence": confidence,
                        "reason": "noop 缺少有效 evidence",
                        "evidence": [],
                    }
                )
                continue
            noop_obs_ids.update(evidence_ids)
            _append_unique(report["noop"], evidence_ids)
            continue

        if confidence < CONFIDENCE_FLOOR:
            pending_obs_ids.update(evidence_ids)
            report["pending"].append(
                {
                    "action": action,
                    "confidence": round(confidence, 4),
                    "reason": f"低于置信度阈值 {CONFIDENCE_FLOOR}，待人工确认",
                    "statement": str(raw_item.get("statement") or ""),
                    "target_id": str(raw_item.get("target_id") or ""),
                    "evidence": evidence_ids,
                    "relations": raw_item.get("relations") or [],
                }
            )
            continue

        if not evidence_ids:
            report["errors"].append(f"{action} 缺少有效 observation evidence，转待确认")
            report["pending"].append(
                {
                    "action": action,
                    "confidence": round(confidence, 4),
                    "reason": "缺少有效 observation evidence，待人工确认",
                    "statement": str(raw_item.get("statement") or ""),
                    "target_id": str(raw_item.get("target_id") or ""),
                    "evidence": [],
                    "relations": raw_item.get("relations") or [],
                }
            )
            continue

        if action == "relate":
            relations = raw_item.get("relations")
            if not isinstance(relations, list) or not relations:
                pending_obs_ids.update(evidence_ids)
                report["pending"].append(
                    {
                        "action": action,
                        "confidence": round(confidence, 4),
                        "reason": "relate 未提供 relations",
                        "evidence": evidence_ids,
                    }
                )
                continue
            before_relations = len(report["relations"])
            _apply_relations(
                base,
                raw_item,
                evidence_ids=evidence_ids,
                confidence=confidence,
                obs_by_id=obs_by_id,
                date_text=date_text,
                report=report,
                pending_obs_ids=pending_obs_ids,
                applied_obs_ids=applied_obs_ids,
            )
            if len(report["relations"]) > before_relations:
                applied_obs_ids.update(evidence_ids)
                register_result(evidence_ids, [])
            continue

        # create / supersede
        statement = str(raw_item.get("statement") or "").strip()
        if not statement:
            pending_obs_ids.update(evidence_ids)
            report["pending"].append(
                {
                    "action": action,
                    "confidence": round(confidence, 4),
                    "reason": "缺少 statement，待人工确认",
                    "evidence": evidence_ids,
                }
            )
            continue
        try:
            category = memory.normalize_category(
                str(raw_item.get("category") or memory.CATEGORY_PREFERENCE)
            )
        except memory.MemoryError as exc:
            pending_obs_ids.update(evidence_ids)
            report["pending"].append(
                {
                    "action": action,
                    "confidence": round(confidence, 4),
                    "reason": str(exc),
                    "statement": statement,
                    "evidence": evidence_ids,
                }
            )
            continue
        target_id = str(raw_item.get("target_id") or "").strip()
        if action == "supersede" and not target_id:
            pending_obs_ids.update(evidence_ids)
            report["pending"].append(
                {
                    "action": action,
                    "confidence": round(confidence, 4),
                    "reason": "supersede 缺少 target_id",
                    "statement": statement,
                    "evidence": evidence_ids,
                }
            )
            continue

        before_created = len(report["created"])
        before_updated = len(report["updated"])
        _create_or_update_memory(
            base,
            item=raw_item,
            statement=statement,
            category=category,
            confidence=confidence,
            evidence_ids=evidence_ids,
            existing_memories=existing,
            date_text=date_text,
            report=report,
            pending_obs_ids=pending_obs_ids,
            applied_obs_ids=applied_obs_ids,
            obs_by_id=obs_by_id,
            target_id=target_id,
            action=action,
        )
        if len(report["created"]) > before_created:
            register_result(evidence_ids, report["created"][before_created:])
        elif len(report["updated"]) > before_updated:
            register_result(evidence_ids, report["updated"][before_updated:])

    # 覆盖每条观察的结果状态；未覆盖的转人工确认，避免下一晚重复烧模型
    for obs in observations:
        obs_id = obs["id"]
        if obs_id in pending_obs_ids:
            _consume(base, obs_id, status="needs_review", result_ids=[], consumed_at=stamp)
            continue
        if obs_id in discarded_obs_ids:
            _consume(base, obs_id, status="discarded", result_ids=[], consumed_at=stamp)
            continue
        if obs_id in obs_result_ids and obs_id in applied_obs_ids:
            _consume(
                base,
                obs_id,
                status="consolidated",
                result_ids=obs_result_ids[obs_id],
                consumed_at=stamp,
            )
            continue
        if obs_id in noop_obs_ids:
            _consume(base, obs_id, status="consolidated", result_ids=[], consumed_at=stamp)
            continue
        if obs_id in applied_obs_ids:
            _consume(
                base,
                obs_id,
                status="consolidated",
                result_ids=obs_result_ids.get(obs_id, []),
                consumed_at=stamp,
            )
            continue
        report["pending"].append(
            {
                "action": "uncovered",
                "confidence": 0.0,
                "reason": "模型未给出处理建议，待人工确认",
                "evidence": [obs_id],
            }
        )
        _consume(base, obs_id, status="needs_review", result_ids=[], consumed_at=stamp)

    try:
        memory_graph.rebuild_index(base)
    except Exception as exc:  # noqa: BLE001 - 文件已写，图谱重建失败留给下次重试
        logger.warning("整理后重建图谱失败：%s", exc)
        report["errors"].append(f"整理后重建图谱失败：{exc}")
        report["ok"] = False

    _write_audit(base, report, observations, when)
    return report


def _write_audit(
    root: Path,
    report: dict[str, Any],
    observations: Sequence[dict[str, Any]],
    when: datetime,
) -> None:
    directory = _audit_dir(root)
    payload = {
        "generated_at": when.isoformat(timespec="seconds"),
        **report,
        "pending_items": report.get("pending", []),
        "observation_ids": [obs["id"] for obs in observations],
    }
    try:
        _write_json(directory / "last.json", payload)
        pending_payload = {
            "generated_at": payload["generated_at"],
            "items": report.get("pending", []),
        }
        _write_json(directory / "pending.json", pending_payload)
    except OSError as exc:
        logger.warning("写入记忆整理审计文件失败：%s", exc)


__all__ = [
    "ACTIONS",
    "CONFIDENCE_FLOOR",
    "CONSOLIDATE_DIR_RELPATH",
    "CONSOLIDATE_SCHEMA",
    "DEDUP_SIMILARITY",
    "MAX_OBSERVATIONS",
    "PROMPT_VERSION",
    "consolidate_memories",
]