"""服务端规则验收：判定候选的泛化性、误导风险，并自动处置。

验收对象是开发端预升维提交的候选（frontmatter 带 pre_distill: true 且 status=candidate）：
1. 确定性查重：与现有 confirmed/inferred 条目正文完全相同 → 直接驳回（deprecated）；
2. 模型验收：看它是否可泛化、scope 是否过宽/过窄、注入提示词是否会误导模型；
   只对高置信候选（confidence >= high_confidence）执行「带规则 vs 不带规则」行为对照测试；
3. 自动处置：通过 → 晋级 confirmed；越界 → 收紧 scope 后继续作为候选等待复验；
   驳回/误导 → 标 deprecated；无模型或拿不准 → 保守保持 candidate 并写明原因。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from server.distill_personal.schema_validator import chat_with_schema
from server.vault import assets, nightly
from server.vault.asset_meta import (
    normalize_status,
    parse_confidence,
    split_frontmatter,
    string_list,
)
from server.vault.prompts import (
    PROMPT_BEHAVIOR_JUDGE,
    PROMPT_RULE_VALIDATE,
    load_prompt,
    render_prompt,
)

HIGH_CONFIDENCE_FLOOR = nightly.CONFIDENCE_FLOOR
VALIDATE_VERDICTS = ("confirm", "narrow", "reject")
SCOPE_FITS = ("overbroad", "fit", "narrow")
MISLEADING_RISKS = ("low", "medium", "high")
BEHAVIOR_VERDICTS = ("helpful", "neutral", "misleading")
VALIDATION_REPORT_DIR = "distilled/validation"


class ValidationError(ValueError):
    """验收参数或上下文不合法。"""


VALIDATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "generalizable": {"type": "boolean"},
        "confidence": {"type": "number"},
        "scope_fit": {"type": "string", "enum": list(SCOPE_FITS)},
        "suggested_scope": {"type": "array", "items": {"type": "string"}},
        "misleading_risk": {"type": "string", "enum": list(MISLEADING_RISKS)},
        "verdict": {"type": "string", "enum": list(VALIDATE_VERDICTS)},
        "reason": {"type": "string"},
        "probes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "scenario": {"type": "string"},
                    "expected": {"type": "string"},
                },
                "required": ["scenario", "expected"],
            },
        },
    },
    "required": [
        "generalizable",
        "confidence",
        "scope_fit",
        "misleading_risk",
        "verdict",
        "reason",
    ],
}

BEHAVIOR_JUDGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": list(BEHAVIOR_VERDICTS)},
        "reason": {"type": "string"},
        "confidence": {"type": "number"},
    },
    "required": ["verdict", "reason", "confidence"],
}


def _now_iso(when: datetime) -> str:
    return when.isoformat(timespec="seconds")


def _normalize_body(text: str) -> str:
    return " ".join((text or "").split())


def candidate_records(root: Path | str) -> list[tuple[nightly.AssetRecord, dict[str, Any]]]:
    """列出需要服务端验收的预升维候选（pre_distill 且 status=candidate）。"""
    base = Path(root)
    result: list[tuple[nightly.AssetRecord, dict[str, Any]]] = []
    for record in nightly.scan_assets(base):
        meta, _body = split_frontmatter(record.raw)
        if normalize_status(meta.get("status")) != "candidate":
            continue
        if not meta.get("pre_distill"):
            continue
        result.append((record, meta))
    return result


def _local_behavior_summary(meta: dict[str, Any]) -> dict[str, Any]:
    """汇总开发端提交的子 agent 行为对照证据。"""
    raw = meta.get("local_behavior_test")
    if not isinstance(raw, dict):
        return {"present": False, "summary": "", "probes": [], "bad": {}, "reason": ""}
    probes_raw = raw.get("probes") if isinstance(raw.get("probes"), list) else []
    probes: list[dict[str, Any]] = []
    invalid = 0
    for item in probes_raw:
        if not isinstance(item, dict):
            invalid += 1
            continue
        scenario = str(item.get("scenario") or "").strip()
        expected = str(item.get("expected") or "").strip()
        baseline = str(item.get("baseline") or "").strip()
        with_rule = str(item.get("with_rule") or "").strip()
        verdict = str(item.get("verdict") or "").strip().lower()
        if not scenario or not expected or not baseline or not with_rule or verdict not in BEHAVIOR_VERDICTS:
            invalid += 1
            continue
        probes.append(
            {
                "scenario": scenario,
                "expected": expected,
                "baseline": baseline,
                "with_rule": with_rule,
                "verdict": verdict,
                "reason": str(item.get("reason") or ""),
                "confidence": parse_confidence(item.get("confidence")) or 0.0,
                "source": "local_behavior_test",
            }
        )
    if not probes:
        return {
            "present": True,
            "summary": "inconclusive",
            "probes": [],
            "bad": {},
            "reason": f"本地行为对照证据不完整（无效 {invalid} 条）",
        }
    if any(p["verdict"] == "misleading" for p in probes):
        bad = next(p for p in probes if p["verdict"] == "misleading")
        return {
            "present": True,
            "summary": "fail",
            "probes": probes,
            "bad": bad,
            "reason": bad.get("reason") or "",
        }
    if all(p["verdict"] == "helpful" for p in probes):
        return {"present": True, "summary": "pass", "probes": probes, "bad": {}, "reason": ""}
    return {
        "present": True,
        "summary": "inconclusive",
        "probes": probes,
        "bad": {},
        "reason": "本地行为对照未全部判定为 helpful",
    }


def _local_fast_path(
    meta: dict[str, Any],
    candidate_confidence: float | None,
    *,
    project: str,
    high_confidence: float,
) -> dict[str, Any] | None:
    """开发端自检全部达标且为项目级规则时，返回可直接晋级的信息。"""
    sc = meta.get("self_check")
    if not isinstance(sc, dict) or not project:
        return None
    if sc.get("generalizable") is not True:
        return None
    if str(sc.get("scope_fit") or "") != "fit":
        return None
    if str(sc.get("misleading_risk") or "") != "low":
        return None
    if str(sc.get("verdict") or "confirm") != "confirm":
        return None
    confidence = parse_confidence(sc.get("confidence"))
    if confidence is None:
        confidence = candidate_confidence
    if confidence is None or confidence < high_confidence:
        return None
    return {"confidence": confidence, "reason": str(sc.get("reason") or "").strip()}


def _is_active_peer(meta: dict[str, Any]) -> bool:
    return normalize_status(meta.get("status")) in ("", "confirmed", "inferred")


def _peer_records(root: Path | str) -> list[tuple[nightly.AssetRecord, dict[str, Any]]]:
    base = Path(root)
    peers: list[tuple[nightly.AssetRecord, dict[str, Any]]] = []
    for record in nightly.scan_assets(base):
        meta, _body = split_frontmatter(record.raw)
        if _is_active_peer(meta):
            peers.append((record, meta))
    return peers


def _find_duplicate(
    record: nightly.AssetRecord,
    peers: list[tuple[nightly.AssetRecord, dict[str, Any]]],
) -> tuple[str, str]:
    """确定性查重：返回 (exact_duplicate_of, near_duplicate_of)。"""
    target_body = _normalize_body(record.body)
    target_title = _normalize_body(record.title).lower()
    exact = ""
    near = ""
    best_score = 0.0
    for peer, _meta in peers:
        if peer.kind != record.kind:
            continue
        if peer.qualified_id == record.qualified_id:
            continue
        if _normalize_body(peer.body) == target_body and target_body:
            exact = peer.qualified_id
            break
        score = nightly.similarity(record.body, peer.body)
        if score >= 0.6:
            same_scope = not record.project or peer.project in ("", record.project)
            if same_scope and score > best_score:
                best_score = score
                near = peer.qualified_id
            elif (
                _normalize_body(peer.title).lower() == target_title
                and same_scope
                and not near
            ):
                near = peer.qualified_id
    return exact, near


def _render_asset_for_validation(
    record: nightly.AssetRecord,
    meta: dict[str, Any],
    *,
    exact_duplicate: str = "",
    near_duplicate: str = "",
) -> str:
    body = record.body.strip()
    if len(body) > nightly.BODY_LIMIT:
        body = body[: nightly.BODY_LIMIT] + "\n（正文已截断）"
    lines = [
        f"候选 ID：{record.qualified_id}（类型 {record.kind}，项目 {record.project or '顶层'}）",
        f"标题：{record.title}",
        f"状态：candidate　置信度：{meta.get('confidence', '未填')}",
        f"scope 假设：{'、'.join(string_list(meta.get('scope'))) or '（未填）'}",
        f"scope 理由：{meta.get('scope_hypothesis') or '（未填）'}",
        f"证据摘要：{'；'.join(string_list(meta.get('evidence_notes'))) or '（未填）'}",
    ]
    scenario_id = str(meta.get("scenario") or "").strip()
    if scenario_id:
        lines.append(f"关联场景：{scenario_id}")
    if exact_duplicate:
        lines.append(f"确定性查重：与现有条目 {exact_duplicate} 完全相同")
    elif near_duplicate:
        lines.append(f"确定性查重：与现有条目 {near_duplicate} 高度相似，请特别检查是否重复")
    lines.extend(["正文：", body])
    return "\n".join(lines)


def _validate_with_model(
    base: Path,
    record: nightly.AssetRecord,
    meta: dict[str, Any],
    llm: Any,
    *,
    near_duplicate: str = "",
) -> tuple[dict[str, Any] | None, str, int]:
    """调模型做泛化性/误导风险判定；返回 (data, error, model_calls)。"""
    template = load_prompt(base, PROMPT_RULE_VALIDATE)
    system = render_prompt(template.text or "", {"kind": record.kind, "project": record.project})
    user = _render_asset_for_validation(record, meta, near_duplicate=near_duplicate)
    try:
        result = chat_with_schema(
            llm,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            schema=VALIDATE_SCHEMA,
        )
    except Exception as exc:  # noqa: BLE001 - 模型失败降级为保守保留
        return None, f"模型验收调用异常：{exc}", 1
    if not result.success:
        return None, f"模型验收输出不合规：{result.last_error}", 1
    data = result.data or {}
    if data.get("verdict") not in VALIDATE_VERDICTS:
        return None, f"模型验收给出未知 verdict：{data.get('verdict')!r}", 1
    return data, "", 1


def _run_behavior_probe(
    llm: Any,
    *,
    statement: str,
    scenario: str,
    expected: str,
    judge_prompt: str,
) -> tuple[dict[str, Any], int]:
    """跑一个「带规则 vs 不带规则」对照测试，返回 (结果, 模型调用数)。"""
    base_system = "你是一名编程助手。请直接、简洁地回答用户的问题。"
    rule_system = (
        "你是一名编程助手。以下是需要遵守的个人金库规则；若与问题无关或不适用，请忽略并说明，不要生搬硬套。\n"
        f"规则：{statement}"
    )
    messages = [{"role": "system", "content": base_system}, {"role": "user", "content": scenario}]
    baseline = llm.chat(messages)
    baseline_text = str((baseline or {}).get("content") or "")
    messages = [{"role": "system", "content": rule_system}, {"role": "user", "content": scenario}]
    with_rule = llm.chat(messages)
    with_rule_text = str((with_rule or {}).get("content") or "")
    calls = 2
    judge_messages = [
        {"role": "system", "content": judge_prompt},
        {
            "role": "user",
            "content": (
                f"测试场景：{scenario}\n"
                f"期望行为：{expected}\n"
                f"A（不带规则）：{baseline_text.strip()}\n"
                f"B（带规则）：{with_rule_text.strip()}"
            ),
        },
    ]
    result = chat_with_schema(llm, messages=judge_messages, schema=BEHAVIOR_JUDGE_SCHEMA)
    calls += 1
    if not result.success:
        return {
            "scenario": scenario,
            "expected": expected,
            "verdict": "neutral",
            "reason": f"对照判定输出不合规：{result.last_error}",
            "confidence": 0.0,
        }, calls
    data = result.data or {}
    return {
        "scenario": scenario,
        "expected": expected,
        "verdict": str(data.get("verdict") or "neutral"),
        "reason": str(data.get("reason") or ""),
        "confidence": parse_confidence(data.get("confidence")) or 0.0,
    }, calls


def _run_behavior_tests(
    base: Path,
    candidate: nightly.AssetRecord,
    probes: list[dict[str, Any]],
    llm: Any,
    *,
    max_probes: int,
) -> tuple[list[dict[str, Any]], int]:
    results: list[dict[str, Any]] = []
    calls = 0
    template = load_prompt(base, PROMPT_BEHAVIOR_JUDGE)
    for probe in probes[: max(max_probes, 0)]:
        scenario = str(probe.get("scenario") or "").strip()
        expected = str(probe.get("expected") or "").strip()
        if not scenario or not expected:
            continue
        try:
            probe_result, used = _run_behavior_probe(
                llm,
                statement=candidate.body.strip(),
                scenario=scenario,
                expected=expected,
                judge_prompt=template.text or "",
            )
        except Exception as exc:  # noqa: BLE001 - 对照失败不晋级，保持候选
            probe_result = {
                "scenario": scenario,
                "expected": expected,
                "verdict": "neutral",
                "reason": f"对照测试调用异常：{exc}",
                "confidence": 0.0,
            }
            used = 1
        probe_result["prompt_version"] = template.version
        results.append(probe_result)
        calls += used
    return results, calls


def _validate_one(
    base: Path,
    record: nightly.AssetRecord,
    meta: dict[str, Any],
    peers: list[tuple[nightly.AssetRecord, dict[str, Any]]],
    llm: Any | None,
    *,
    when: datetime,
    high_confidence: float,
    max_probes: int,
    behavior_test: bool,
    max_rounds: int,
    write: bool = True,
    use_local_evidence: bool = True,
) -> dict[str, Any]:
    asset_path = base / record.rel_path
    rounds = int(meta.get("validation_rounds") or 0)
    validation_prompt = load_prompt(base, PROMPT_RULE_VALIDATE)

    def update_meta(*args: Any) -> None:
        if not write:
            return
        if len(args) == 1:
            assets.update_asset_meta(asset_path, args[0])
        else:
            assets.update_asset_meta(*args)
    result: dict[str, Any] = {
        "asset_id": record.asset_id,
        "qualified_id": record.qualified_id,
        "kind": record.kind,
        "project": record.project,
        "path": record.rel_path,
        "status_before": "candidate",
        "verdict": "",
        "disposition": "keep",
        "confidence": None,
        "reason": "",
        "behavior_tests": [],
        "model_calls": 0,
        "validation_source": "server",
        "validation_prompt_version": validation_prompt.version,
    }
    exact, near = _find_duplicate(record, peers)
    if exact:
        updates = {
            "status": "deprecated",
            "review_status": "rejected",
            "review_verdict": "reject",
            "review_reason": f"与现有条目 {exact} 正文完全相同，判为重复",
            "reviewed_at": _now_iso(when),
            "validation_rounds": rounds + 1,
            "validation_prompt_version": validation_prompt.version,
        }
        update_meta(asset_path, updates)
        result.update(
            verdict="reject",
            disposition="rejected",
            confidence=1.0,
            reason=updates["review_reason"],
            deterministic_duplicate=exact,
        )
        return result

    local_behavior = (
        _local_behavior_summary(meta)
        if use_local_evidence
        else {"present": False, "summary": "", "probes": [], "bad": {}, "reason": ""}
    )
    if local_behavior.get("summary") == "fail":
        bad = local_behavior.get("bad") or {}
        note = f"开发端子 agent 行为对照显示误导：{bad.get('reason') or ''}".strip()
        update_meta(
            asset_path,
            {
                "status": "deprecated",
                "review_status": "rejected_behavior",
                "review_verdict": "reject",
                "review_reason": note,
                "reviewed_at": _now_iso(when),
                "validation_rounds": rounds + 1,
                "behavior_test": "fail",
                "validation_source": "local_evidence",
                "validation_prompt_version": validation_prompt.version,
            },
        )
        result.update(
            verdict="reject",
            disposition="rejected",
            reason=note,
            behavior_tests=list(local_behavior.get("probes") or []),
            behavior_test="fail",
            validation_source="local_evidence",
        )
        return result

    base_confidence = parse_confidence(meta.get("confidence"))
    if local_behavior.get("summary") == "pass":
        fast = _local_fast_path(
            meta,
            base_confidence,
            project=record.project,
            high_confidence=high_confidence,
        )
        if fast is not None:
            new_confidence = max(base_confidence or 0.0, fast["confidence"])
            note = f"采用开发端同轮自检与子 agent 行为对照证据通过：{fast['reason'] or '证据充分'}"
            update_meta(
                asset_path,
                {
                    "status": "confirmed",
                    "confidence": new_confidence,
                    "review_status": "approved",
                    "review_verdict": "confirm",
                    "review_reason": note,
                    "reviewed_at": _now_iso(when),
                    "validation_rounds": rounds + 1,
                    "validation_confidence": fast["confidence"],
                    "behavior_test": "local_pass",
                    "validation_source": "local_evidence",
                    "validation_prompt_version": validation_prompt.version,
                },
            )
            result.update(
                verdict="confirm",
                disposition="confirmed",
                status_after="confirmed",
                confidence=new_confidence,
                model_confidence=fast["confidence"],
                reason=note,
                behavior_tests=list(local_behavior.get("probes") or []),
                behavior_test="local_pass",
                validation_source="local_evidence",
            )
            return result

    if llm is None:
        if near:
            update_meta(
                asset_path,
                {
                    "review_status": "needs_review",
                    "review_reason": f"与 {near} 高度相似，但未配置模型无法判定",
                    "reviewed_at": _now_iso(when),
                    "validation_prompt_version": validation_prompt.version,
                },
            )
            result.update(
                disposition="kept",
                reason=f"未配置模型，与 {near} 高度相似待人工复核",
            )
        else:
            update_meta(
                asset_path,
                {
                    "review_status": "unverified",
                    "review_reason": "未配置模型，跳过验收",
                    "reviewed_at": _now_iso(when),
                    "validation_prompt_version": validation_prompt.version,
                },
            )
            result.update(disposition="skipped", reason="未配置模型，跳过验收")
        return result

    data, error, calls = _validate_with_model(
        base, record, meta, llm, near_duplicate=near
    )
    result["model_calls"] = calls
    if data is None:
        update_meta(
            asset_path,
            {
                "review_status": "needs_review",
                "review_reason": error,
                "reviewed_at": _now_iso(when),
                "validation_rounds": rounds + 1,
                "validation_prompt_version": validation_prompt.version,
            },
        )
        result.update(disposition="kept", reason=error)
        return result

    verdict = str(data.get("verdict") or "reject")
    confidence = parse_confidence(data.get("confidence")) or 0.0
    misleading_risk = str(data.get("misleading_risk") or "medium")
    reason = str(data.get("reason") or "").strip()
    suggested_scope = string_list(data.get("suggested_scope"))
    probes = data.get("probes") if isinstance(data.get("probes"), list) else []
    result.update(
        verdict=verdict,
        confidence=confidence,
        reason=reason,
        generalizable=bool(data.get("generalizable")),
        scope_fit=str(data.get("scope_fit") or ""),
        misleading_risk=misleading_risk,
        suggested_scope=suggested_scope,
        probes_count=len(probes),
    )

    if verdict == "reject":
        update_meta(
            asset_path,
            {
                "status": "deprecated",
                "review_status": "rejected",
                "review_verdict": "reject",
                "review_reason": reason or "服务端验收驳回",
                "reviewed_at": _now_iso(when),
                "validation_rounds": rounds + 1,
                "validation_confidence": confidence,
                "validation_prompt_version": validation_prompt.version,
            },
        )
        result["disposition"] = "rejected"
        return result

    if verdict == "narrow":
        current_scope = string_list(meta.get("scope"))
        new_scope = suggested_scope or current_scope
        updates = {
            "scope": new_scope,
            "review_status": "scope_narrowed",
            "review_verdict": "narrow",
            "review_reason": reason or "适用范围越界，已自动收紧 scope",
            "reviewed_at": _now_iso(when),
            "validation_rounds": rounds + 1,
            "validation_confidence": confidence,
            "validation_prompt_version": validation_prompt.version,
        }
        update_meta(asset_path, updates)
        result.update(
            disposition="narrowed",
            new_scope=new_scope,
        )
        return result

    if confidence < high_confidence:
        note = (
            f"模型置信度 {confidence:.2f} 低于晋级阈值 {high_confidence:.2f}，保守保持候选：{reason}"
        )
        update_meta(
            asset_path,
            {
                "review_status": "needs_review",
                "review_verdict": "confirm",
                "review_reason": note,
                "reviewed_at": _now_iso(when),
                "validation_rounds": rounds + 1,
                "validation_confidence": confidence,
                "validation_prompt_version": validation_prompt.version,
            },
        )
        result.update(disposition="kept", reason=note)
        return result

    if misleading_risk == "high":
        note = f"高误导风险，保守保持候选：{reason}"
        update_meta(
            asset_path,
            {
                "review_status": "needs_review",
                "review_verdict": "confirm",
                "review_reason": note,
                "reviewed_at": _now_iso(when),
                "validation_rounds": rounds + 1,
                "validation_confidence": confidence,
                "validation_prompt_version": validation_prompt.version,
            },
        )
        result.update(disposition="kept", reason=note)
        return result

    behavior_summary = "skipped"
    behavior_tests: list[dict[str, Any]] = []
    if behavior_test and use_local_evidence and local_behavior.get("present"):
        local_summary = str(local_behavior.get("summary") or "")
        if local_summary == "pass":
            behavior_summary = "local_pass"
            behavior_tests = list(local_behavior.get("probes") or [])
            result["validation_source"] = "local_evidence"
        else:
            behavior_summary = "inconclusive"
            behavior_tests = list(local_behavior.get("probes") or [])
            note = f"开发端子 agent 行为对照证据不充分，保持候选：{local_behavior.get('reason') or reason}"
            update_meta(
                asset_path,
                {
                    "review_status": "needs_review",
                    "review_verdict": "confirm",
                    "review_reason": note,
                    "reviewed_at": _now_iso(when),
                    "validation_rounds": rounds + 1,
                    "validation_confidence": confidence,
                    "behavior_test": behavior_summary,
                    "validation_source": "local_evidence",
                    "validation_prompt_version": validation_prompt.version,
                },
            )
            result.update(
                disposition="kept",
                behavior_tests=behavior_tests,
                behavior_test=behavior_summary,
                validation_source="local_evidence",
                reason=note,
            )
            return result
    elif behavior_test and probes and max_probes > 0:
        if rounds >= max_rounds:
            note = f"验收轮次已达上限 {max_rounds}，保持候选等待人工复核：{reason}"
            update_meta(
                asset_path,
                {
                    "review_status": "needs_review",
                    "review_verdict": "confirm",
                    "review_reason": note,
                    "reviewed_at": _now_iso(when),
                    "validation_rounds": rounds + 1,
                    "validation_confidence": confidence,
                    "validation_prompt_version": validation_prompt.version,
                },
            )
            result.update(disposition="kept", reason=note)
            return result
        behavior_tests, behavior_calls = _run_behavior_tests(
            base, record, probes, llm, max_probes=max_probes
        )
        result["model_calls"] = result["model_calls"] + behavior_calls
        behavior_tests = list(behavior_tests)
        verdicts = [str(item.get("verdict") or "") for item in behavior_tests]
        if any(v == "misleading" for v in verdicts):
            behavior_summary = "fail"
            bad = next(item for item in behavior_tests if item.get("verdict") == "misleading")
            note = f"带规则对照测试显示误导：{bad.get('reason') or ''}".strip()
            update_meta(
                asset_path,
                {
                    "status": "deprecated",
                    "review_status": "rejected_behavior",
                    "review_verdict": "reject",
                    "review_reason": note,
                    "reviewed_at": _now_iso(when),
                    "validation_rounds": rounds + 1,
                    "validation_confidence": confidence,
                    "behavior_test": behavior_summary,
                    "validation_prompt_version": validation_prompt.version,
                },
            )
            result.update(
                disposition="rejected",
                behavior_tests=behavior_tests,
                behavior_test=behavior_summary,
                reason=note,
            )
            return result
        if not verdicts or any(v != "helpful" for v in verdicts):
            behavior_summary = "inconclusive"
            note = f"带规则对照测试无明显帮助，保持候选：{reason}"
            update_meta(
                asset_path,
                {
                    "review_status": "needs_review",
                    "review_verdict": "confirm",
                    "review_reason": note,
                    "reviewed_at": _now_iso(when),
                    "validation_rounds": rounds + 1,
                    "validation_confidence": confidence,
                    "behavior_test": behavior_summary,
                    "validation_prompt_version": validation_prompt.version,
                },
            )
            result.update(
                disposition="kept",
                behavior_tests=behavior_tests,
                behavior_test=behavior_summary,
                reason=note,
            )
            return result
        behavior_summary = "pass"

    new_confidence = max(parse_confidence(meta.get("confidence")) or 0.0, confidence)
    validation_source = (
        "local_evidence"
        if str(result.get("validation_source") or "") == "local_evidence"
        else "server"
    )
    updates = {
        "status": "confirmed",
        "confidence": new_confidence,
        "review_status": "approved",
        "review_verdict": "confirm",
        "review_reason": reason or "服务端验收通过",
        "reviewed_at": _now_iso(when),
        "validation_rounds": rounds + 1,
        "validation_confidence": confidence,
        "behavior_test": behavior_summary,
        "validation_source": validation_source,
        "validation_prompt_version": validation_prompt.version,
    }
    update_meta(asset_path, updates)
    result.update(
        disposition="confirmed",
        status_after="confirmed",
        confidence=new_confidence,
        model_confidence=confidence,
        behavior_tests=behavior_tests,
        behavior_test=behavior_summary,
        validation_source=validation_source,
    )
    return result


def validate_candidates(
    root: Path | str,
    *,
    llm: Any | None = None,
    now: datetime | None = None,
    write: bool = True,
    high_confidence: float = HIGH_CONFIDENCE_FLOOR,
    max_probes: int = 2,
    behavior_test: bool = True,
    max_rounds: int = 2,
    max_candidates: int = 50,
    use_local_evidence: bool = True,
) -> dict[str, Any]:
    """验收本机 vault 里的预升维候选；结论自动写回资产并返回报告。"""
    base = Path(root)
    when = now or datetime.now()
    candidates = candidate_records(base)
    peers = _peer_records(base)
    stats: dict[str, int] = {
        "candidates_found": len(candidates),
        "confirmed": 0,
        "narrowed": 0,
        "rejected": 0,
        "kept": 0,
        "skipped": 0,
        "model_calls": 0,
        "behavior_tests": 0,
        "local_evidence_used": 0,
    }
    results: list[dict[str, Any]] = []
    for record, meta in candidates[: max(max_candidates, 0)]:
        item = _validate_one(
            base,
            record,
            meta,
            peers,
            llm,
            when=when,
            high_confidence=high_confidence,
            max_probes=max_probes,
            behavior_test=behavior_test,
            max_rounds=max_rounds,
            write=write,
            use_local_evidence=use_local_evidence,
        )
        stats["model_calls"] += int(item.get("model_calls") or 0)
        stats["behavior_tests"] += len(item.get("behavior_tests") or [])
        if item.get("validation_source") == "local_evidence":
            stats["local_evidence_used"] += 1
        disposition = item.get("disposition")
        if disposition in stats:
            stats[disposition] += 1
        results.append(item)

    graph_refreshed = True
    warning = ""
    if write and results:
        graph_refreshed, warning = assets.refresh_graph(base)

    report: dict[str, Any] = {
        "ok": True,
        "status": "success",
        "generated_at": _now_iso(when),
        "prompt_versions": {
            PROMPT_RULE_VALIDATE: load_prompt(base, PROMPT_RULE_VALIDATE).version,
            PROMPT_BEHAVIOR_JUDGE: load_prompt(base, PROMPT_BEHAVIOR_JUDGE).version,
        },
        "stats": stats,
        "results": results,
        "graph_refreshed": graph_refreshed,
        "warning": warning,
    }
    if write and results:
        report_dir = base / VALIDATION_REPORT_DIR
        report_dir.mkdir(parents=True, exist_ok=True)
        report_path = report_dir / f"{when.strftime('%Y%m%d-%H%M%S')}.json"
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        report["report_path"] = str(report_path.relative_to(base)).replace("\\", "/")
    return report


__all__ = [
    "BEHAVIOR_JUDGE_SCHEMA",
    "BEHAVIOR_VERDICTS",
    "HIGH_CONFIDENCE_FLOOR",
    "MISLEADING_RISKS",
    "SCOPE_FITS",
    "VALIDATE_SCHEMA",
    "VALIDATE_VERDICTS",
    "VALIDATION_REPORT_DIR",
    "ValidationError",
    "candidate_records",
    "validate_candidates",
]