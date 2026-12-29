"""开发端预升维：踩坑 / 纠正先做一次贴合项目的升维，再作为候选提交。

开发端上下文里带着项目细节，所以第一次升维由开发端（skill + tool）完成：
产出带场景、证据摘要、scope 假设与置信度的候选资产（status=candidate）。
服务端验收不在这里做，交给 validation 环节判定泛化性与是否误导。

本模块不强制调用模型：
- 开发端模型已在对话里完成升维时，直接把结果结构化写入（确定性，无需额外凭据）；
- 传入 raw_context/error 且提供 llm 时，也可调用预升维提示词生成草稿。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from server.distill_personal.schema_validator import chat_with_schema
from server.vault import assets, rule_events
from server.vault.asset_meta import string_list
from server.vault.prompts import (
    PROMPT_DEV_PRE_DISTILL,
    load_prompt,
    render_prompt,
)

PRE_DISTILL_KINDS = ("rule", "gotcha")
DEFAULT_CONFIDENCE = 0.5


class PreDistillError(ValueError):
    """开发端预升维提交参数不合法。"""


DISTILL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "statement": {"type": "string"},
        "trigger_context": {"type": "string"},
        "expected_behavior": {"type": "string"},
        "scope": {"type": "array", "items": {"type": "string"}},
        "scope_hypothesis": {"type": "string"},
        "evidence_notes": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number"},
        "reason": {"type": "string"},
    },
    "required": ["title", "statement", "scope", "evidence_notes", "confidence"],
}


@dataclass
class PreDistillDraft:
    """一次预升维的草稿。"""

    kind: str
    project: str
    title: str
    statement: str
    trigger_context: str = ""
    expected_behavior: str = ""
    scope: list[str] = field(default_factory=list)
    scope_hypothesis: str = ""
    evidence_notes: list[str] = field(default_factory=list)
    confidence: float = DEFAULT_CONFIDENCE
    reason: str = ""
    prompt_version: str = ""
    source: str = "input"  # input / model
    warnings: list[str] = field(default_factory=list)


def _clean_confidence(value: Any, *, default: float = DEFAULT_CONFIDENCE) -> float:
    if value is None or value == "":
        return default
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise PreDistillError(f"confidence 应为 0~1 的数字：{value!r}") from exc
    return max(0.0, min(1.0, number))


def _render_user_payload(
    *,
    kind: str,
    project: str,
    body: str,
    raw_context: str,
    trigger_context: str,
    expected_behavior: str,
    scope: Sequence[str],
) -> str:
    lines = [
        f"资产类型：{kind}",
        f"项目：{project or '（未指定）'}",
        f"开发端已有草稿：{body or '（无）'}",
        f"错误 / 踩坑现场：{raw_context or '（无）'}",
        f"触发上下文：{trigger_context or '（无）'}",
        f"期望行为：{expected_behavior or '（无）'}",
        f"开发端 scope 假设：{'、'.join(scope) if scope else '（无）'}",
    ]
    return "\n".join(lines)


def _model_draft(
    root: Path,
    *,
    kind: str,
    project: str,
    body: str,
    raw_context: str,
    trigger_context: str,
    expected_behavior: str,
    scope: list[str],
    evidence_notes: list[str],
    llm: Any,
) -> PreDistillDraft:
    template = load_prompt(root, PROMPT_DEV_PRE_DISTILL)
    system = render_prompt(template.text or "", {"kind": kind, "project": project})
    user = _render_user_payload(
        kind=kind,
        project=project,
        body=body,
        raw_context=raw_context,
        trigger_context=trigger_context,
        expected_behavior=expected_behavior,
        scope=scope,
    )
    result = chat_with_schema(
        llm,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        schema=DISTILL_SCHEMA,
    )
    if not result.success:
        raise PreDistillError(f"模型预升维输出不合规：{result.last_error}")
    data = result.data or {}
    statement = str(data.get("statement") or "").strip()
    if not statement:
        raise PreDistillError("模型预升维没有给出 statement")
    return PreDistillDraft(
        kind=kind,
        project=project,
        title=str(data.get("title") or "").strip(),
        statement=statement,
        trigger_context=str(data.get("trigger_context") or trigger_context or "").strip(),
        expected_behavior=str(data.get("expected_behavior") or expected_behavior or "").strip(),
        scope=string_list(data.get("scope")) or scope or ([f"project:{project}"] if project else []),
        scope_hypothesis=str(data.get("scope_hypothesis") or "").strip(),
        evidence_notes=string_list(data.get("evidence_notes")) or evidence_notes,
        confidence=_clean_confidence(data.get("confidence")),
        reason=str(data.get("reason") or "").strip(),
        prompt_version=template.version,
        source="model",
    )


def build_draft(
    root: Path | str,
    *,
    kind: str = "rule",
    project: str = "",
    body: str = "",
    title: str = "",
    scope: Sequence[str] = (),
    scope_hypothesis: str = "",
    evidence_notes: Sequence[str] = (),
    trigger_context: str = "",
    expected_behavior: str = "",
    confidence: Any = None,
    raw_context: str = "",
    llm: Any | None = None,
) -> PreDistillDraft:
    """生成预升维草稿：开发端已给正文时直接结构化；否则需要模型。"""
    normalized_kind = str(kind or "").strip().lower()
    if normalized_kind not in PRE_DISTILL_KINDS:
        raise PreDistillError(
            f"预升维只支持 rule / gotcha，收到：{kind!r}"
        )
    clean_project = str(project or "").strip()
    clean_body = str(body or "").strip()
    clean_raw = str(raw_context or "").strip()
    clean_title = str(title or "").strip()
    clean_trigger = str(trigger_context or "").strip()
    clean_expected = str(expected_behavior or "").strip()
    clean_scope = string_list(list(scope))
    clean_notes = string_list(list(evidence_notes))
    clean_hypothesis = str(scope_hypothesis or "").strip()
    parsed_conf = _clean_confidence(confidence)

    if llm is not None and (clean_raw or not clean_body):
        return _model_draft(
            Path(root),
            kind=normalized_kind,
            project=clean_project,
            body=clean_body,
            raw_context=clean_raw,
            trigger_context=clean_trigger,
            expected_behavior=clean_expected,
            scope=clean_scope,
            evidence_notes=clean_notes,
            llm=llm,
        )
    if not clean_body:
        raise PreDistillError("缺少升维后的正文 body；未配置模型时请先由开发端完成升维")
    if not clean_scope and clean_project:
        clean_scope = [f"project:{clean_project}"]
    warnings: list[str] = []
    if not clean_hypothesis:
        clean_hypothesis = "未提供 scope 假设（确定性提交，等待服务端验收判断泛化性）"
        warnings.append("未提供 scope_hypothesis，服务端验收将主要依据正文与场景判断")
    template = load_prompt(root, PROMPT_DEV_PRE_DISTILL)
    return PreDistillDraft(
        kind=normalized_kind,
        project=clean_project,
        title=clean_title,
        statement=clean_body,
        trigger_context=clean_trigger,
        expected_behavior=clean_expected,
        scope=clean_scope,
        scope_hypothesis=clean_hypothesis,
        evidence_notes=clean_notes,
        confidence=parsed_conf,
        prompt_version=template.version,
        source="input",
        warnings=warnings,
    )


def submit_pre_distill(
    root: Path | str,
    *,
    kind: str = "rule",
    project: str = "",
    body: str = "",
    title: str = "",
    scope: Sequence[str] = (),
    scope_hypothesis: str = "",
    evidence: Sequence[str] = (),
    evidence_notes: Sequence[str] = (),
    trigger_context: str = "",
    expected_behavior: str = "",
    scenario: str = "",
    confidence: Any = None,
    raw_context: str = "",
    llm: Any | None = None,
    source: str = "mcp.rule_submit",
) -> dict[str, Any]:
    """写入一条预升维候选（可选自动补场景），返回写入结果与候选信息。"""
    base = Path(root)
    if not base.is_dir():
        raise PreDistillError(f"vault 目录不存在：{base}")
    draft = build_draft(
        base,
        kind=kind,
        project=project,
        body=body,
        title=title,
        scope=scope,
        scope_hypothesis=scope_hypothesis,
        evidence_notes=evidence_notes,
        trigger_context=trigger_context,
        expected_behavior=expected_behavior,
        confidence=confidence,
        raw_context=raw_context,
        llm=llm,
    )
    device_id = rule_events.device_id_for_vault(base)
    extra_meta: dict[str, Any] = {
        "origin_device": device_id,
        "pre_distill": True,
        "scope_hypothesis": draft.scope_hypothesis,
        "review_status": "pending",
        "distill_prompt_version": draft.prompt_version,
    }
    scenario_result: dict[str, Any] | None = None
    scenario_id = str(scenario or "").strip()
    if draft.kind == "gotcha":
        if not draft.project:
            raise PreDistillError("踩坑必须指定项目 project")
        if not scenario_id:
            if not draft.trigger_context or not draft.expected_behavior:
                raise PreDistillError(
                    "踩坑必须提供已存在的 scenario，或同时提供 trigger_context 与 expected_behavior 以自动建场景"
                )
            scenario_body = draft.expected_behavior
            scenario_result = assets.add_asset(
                base,
                "scenario",
                scenario_body,
                project=draft.project,
                title=draft.title or "",
                tags=[],
                status="candidate",
                confidence=draft.confidence,
                scope=draft.scope,
                evidence=evidence,
                evidence_notes=draft.evidence_notes,
                source=source,
                trigger_context=draft.trigger_context,
                expected_behavior=draft.expected_behavior,
                extra_meta={
                    "origin_device": device_id,
                    "pre_distill": True,
                    "review_status": "pending",
                },
            )
            scenario_id = str(scenario_result.get("asset_id") or "")
    elif not draft.project:
        raise PreDistillError("预升维候选规则必须指定项目 project（跨项目规则请人工评审后直接写入）")

    written = assets.add_asset(
        base,
        draft.kind,
        draft.statement,
        project=draft.project,
        title=draft.title,
        status="candidate",
        confidence=draft.confidence,
        scope=draft.scope,
        evidence=evidence,
        evidence_notes=draft.evidence_notes,
        source=source,
        scenario=scenario_id if draft.kind == "gotcha" else "",
        extra_meta=extra_meta,
    )
    candidate = {
        "kind": draft.kind,
        "project": draft.project,
        "qualified_id": written.get("qualified_id"),
        "asset_id": written.get("asset_id"),
        "path": written.get("path"),
        "title": written.get("title"),
        "status": "candidate",
        "origin_device": device_id,
        "scope": draft.scope,
        "scope_hypothesis": draft.scope_hypothesis,
        "confidence": draft.confidence,
        "evidence_notes": draft.evidence_notes,
        "scene": scenario_id if draft.kind == "gotcha" else "",
        "prompt_version": draft.prompt_version,
        "distill_source": draft.source,
        "reason": draft.reason,
        "warnings": list(draft.warnings),
    }
    return {
        "ok": True,
        "created": bool(written.get("created")),
        "asset": written,
        "scenario": scenario_result,
        "candidate": candidate,
        "message": (
            f"已提交候选 {candidate['qualified_id']}（仅本机可见，等待服务端验收）"
            if written.get("created")
            else f"已存在相同资产 {candidate['qualified_id']}，未重复写入"
        ),
    }


__all__ = [
    "DEFAULT_CONFIDENCE",
    "DISTILL_SCHEMA",
    "PRE_DISTILL_KINDS",
    "PreDistillDraft",
    "PreDistillError",
    "build_draft",
    "submit_pre_distill",
]