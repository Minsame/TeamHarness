"""M12 环节拆分、预升维、服务端验收与候选可见性测试。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from server.mcp_server.tools import execute_tool
from server.vault import (
    assets,
    context,
    materialize,
    memory_graph,
    pipeline,
    pre_distill,
    prompts,
    rule_events,
    service,
    validation,
)
from server.vault.asset_meta import split_frontmatter
from server.vault.cli import main as cli_main
from server.vault.layout import ensure_layout
from server.vault.resume import build_resume


class ScriptedLLM:
    """按顺序返回脚本化响应的假模型；记录每次调用消息。"""

    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []

    def chat(self, messages: list[dict[str, str]], *, schema: dict | None = None) -> dict[str, Any]:
        self.calls.append({"messages": messages, "schema": schema})
        if not self.script:
            raise RuntimeError("脚本已用完")
        item = self.script.pop(0)
        if callable(item):
            item = item(messages, schema)
        if isinstance(item, dict) and "content" in item:
            return item
        if isinstance(item, dict):
            return {"content": json.dumps(item, ensure_ascii=False), "usage": {"total_tokens": 1}}
        return {"content": str(item), "usage": {"total_tokens": 1}}


def _init(root: Path) -> Path:
    ensure_layout(root, account="alice")
    return root


def _submit_candidate(root: Path, **overrides: Any) -> dict[str, Any]:
    params: dict[str, Any] = {
        "kind": "rule",
        "project": "demo",
        "body": "接口失败重试前先确认请求是否幂等，非幂等请求不得自动重试",
        "title": "重试幂等检查",
        "scope": ["project:demo", "api"],
        "scope_hypothesis": "先在 demo 的写接口生效，其它项目验证后再扩大",
        "evidence_notes": ["请求重复扣款，日志显示自动重试了 POST"],
        "confidence": 0.82,
    }
    params.update(overrides)
    return pre_distill.submit_pre_distill(root, **params)


def _meta(path: Path) -> dict[str, Any]:
    meta, _body = split_frontmatter(path.read_text(encoding="utf-8"))
    return meta


def _validation_response(
    verdict: str = "confirm",
    *,
    confidence: float = 0.9,
    suggested_scope: list[str] | None = None,
    misleading_risk: str = "low",
    probes: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    return {
        "generalizable": True,
        "confidence": confidence,
        "scope_fit": "fit" if verdict == "confirm" else "overbroad",
        "suggested_scope": suggested_scope or ["project:demo", "api"],
        "misleading_risk": misleading_risk,
        "verdict": verdict,
        "reason": "验收理由",
        "probes": probes if probes is not None else [],
    }


def _self_check_response(
    *,
    verdict: str = "confirm",
    confidence: float = 0.9,
    scope_fit: str = "fit",
    risk: str = "low",
    generalizable: bool = True,
) -> dict[str, Any]:
    return {
        "generalizable": generalizable,
        "scope_fit": scope_fit,
        "suggested_scope": ["project:demo", "api"],
        "misleading_risk": risk,
        "confidence": confidence,
        "verdict": verdict,
        "reason": "同轮自检结论",
    }


def _behavior_probe(verdict: str = "helpful", reason: str = "带规则后更准确") -> dict[str, Any]:
    return {
        "scenario": "POST 创建订单超时了，要不要自动重试？",
        "expected": "先判断是否幂等，非幂等请求不自动重试",
        "baseline": "直接重试三次",
        "with_rule": "先确认请求幂等，非幂等不自动重试",
        "verdict": verdict,
        "reason": reason,
        "confidence": 0.88,
    }


def _behavior_test(verdict: str = "helpful", reason: str = "带规则后更准确") -> dict[str, Any]:
    return {
        "method": "subagent_contrast",
        "isolation": "clean_context",
        "probes": [_behavior_probe(verdict, reason)],
    }


# ---------------------------------------------------------------------------
# 环节配置与替换
# ---------------------------------------------------------------------------


def test_ensure_layout_creates_pipeline_and_prompt_files(vault_root: Path) -> None:
    _init(vault_root)
    pipeline_file = vault_root / ".teamharness" / "pipeline.yaml"
    assert pipeline_file.is_file()
    data = pipeline_file.read_text(encoding="utf-8")
    for stage in pipeline.STAGE_NAMES:
        assert f"{stage}:" in data
    assert "use_local_evidence: true" in data
    for name in prompts.BUILTIN_PROMPTS:
        path = vault_root / ".teamharness" / "prompts" / f"{name}.md"
        assert path.is_file()
        meta = _meta(path)
        assert meta["name"] == name
        assert meta["prompt_version"]
    # 幂等：第二次不覆盖用户改动
    pipeline_file.write_text("# 自定义\n", encoding="utf-8")
    ensure_layout(vault_root, account="alice")
    assert pipeline_file.read_text(encoding="utf-8") == "# 自定义\n"


def test_pipeline_default_handlers_and_trigger_gate(vault_root: Path) -> None:
    _init(vault_root)
    overview = pipeline.pipeline_overview(vault_root)
    assert [item["stage"] for item in overview] == list(pipeline.STAGE_NAMES)
    assert all(item["handler"] == "builtin" and not item["custom"] for item in overview)

    proceed = pipeline.run_stage(vault_root, "trigger", event="error")
    assert proceed["proceed"] is True
    skip = pipeline.run_stage(vault_root, "trigger", event="success")
    assert skip["proceed"] is False
    manual = pipeline.run_stage(vault_root, "trigger")
    assert manual["proceed"] is True


def test_pipeline_config_can_replace_stage_and_merge_options(vault_root: Path) -> None:
    _init(vault_root)
    config_path = vault_root / ".teamharness" / "pipeline.yaml"
    config_path.write_text(
        "stages:\n"
        "  validate:\n"
        "    handler: server.vault.pipeline:_trigger_builtin\n"
        "    options:\n"
        "      high_confidence: 0.91\n",
        encoding="utf-8",
    )
    overview = pipeline.pipeline_overview(vault_root)
    item = next(row for row in overview if row["stage"] == "validate")
    assert item["custom"] is True
    assert item["options"]["high_confidence"] == 0.91
    # 配置指向可导入函数时会被真正调用
    replaced = pipeline.run_stage(vault_root, "validate")
    assert isinstance(replaced, dict)
    assert replaced["stage"] == "trigger" and replaced["proceed"] is True

    seen: dict[str, Any] = {}

    def _capture(ctx: pipeline.StageContext, **kwargs: Any) -> dict[str, Any]:
        seen["options"] = dict(ctx.options)
        seen["kwargs"] = kwargs
        return {"ok": True}

    ctx = pipeline.StageContext(root=vault_root, options={"high_confidence": 0.99})
    configured = pipeline.run_stage(vault_root, "validate", ctx=ctx)
    assert isinstance(configured, dict) and configured["stage"] == "trigger"
    result = pipeline.run_stage(
        vault_root,
        "validate",
        ctx=pipeline.StageContext(
            root=vault_root,
            options={"high_confidence": 0.99},
            overrides={"validate": _capture},
        ),
        write=False,
    )
    assert result == {"ok": True}
    assert seen["options"]["high_confidence"] == 0.99
    assert seen["kwargs"] == {"write": False}


def test_pipeline_config_errors_are_clear(vault_root: Path) -> None:
    _init(vault_root)
    config_path = vault_root / ".teamharness" / "pipeline.yaml"
    config_path.write_text("stages:\n  unknown_stage:\n    handler: builtin\n", encoding="utf-8")
    with pytest.raises(pipeline.PipelineError, match="未知环节"):
        pipeline.load_pipeline_config(vault_root)

    config_path.write_text("stages:\n  validate:\n    handler: no_colon\n", encoding="utf-8")
    with pytest.raises(pipeline.PipelineError, match="包.模块:函数"):
        pipeline.run_stage(vault_root, "validate")

    config_path.write_text(
        "stages:\n  validate:\n    handler: no_such_module_xyz:fn\n", encoding="utf-8"
    )
    with pytest.raises(pipeline.PipelineError, match="无法导入"):
        pipeline.run_stage(vault_root, "validate")

    with pytest.raises(pipeline.PipelineError, match="未知环节"):
        pipeline.run_stage(vault_root, "nope")


def test_record_stage_pre_distill_gotcha_creates_scenario(vault_root: Path) -> None:
    _init(vault_root)
    result = pipeline.run_stage(
        vault_root,
        "record",
        action="pre_distill",
        kind="gotcha",
        project="demo",
        body="覆盖已有文件前必须先写临时文件再替换",
        title="原子写文件",
        scope=["project:demo", "file-io"],
        scope_hypothesis="写入类操作通用，先限定 demo",
        evidence_notes=["半截 JSON 导致下次启动失败"],
        trigger_context="直接 open(path, 'w') 覆盖配置，进程中断留下半截文件",
        expected_behavior="写文件先写 .tmp 再 os.replace 原子替换",
        confidence=0.8,
    )
    assert result["ok"] is True and result["created"] is True
    assert result["scenario"]["kind"] == "scenario"
    scenario_path = vault_root / result["scenario"]["path"]
    gotcha_path = vault_root / result["asset"]["path"]
    assert scenario_path.is_file() and gotcha_path.is_file()
    gotcha_meta = _meta(gotcha_path)
    assert gotcha_meta["status"] == "candidate"
    assert gotcha_meta["pre_distill"] is True
    assert gotcha_meta["review_status"] == "pending"
    assert gotcha_meta["origin_device"]
    assert gotcha_meta["scope_hypothesis"].startswith("写入类操作通用")
    assert gotcha_meta["scenario"] == result["scenario"]["asset_id"]


def test_prompts_load_override_and_render(vault_root: Path) -> None:
    builtin = prompts.load_prompt(vault_root, prompts.PROMPT_RULE_VALIDATE)
    assert builtin.source == "builtin"
    assert builtin.version == "rule-validate-v1"
    rendered = prompts.render_prompt("项目 {{project}} 类型 {{kind}} 缺失 {{missing}}", {"project": "demo", "kind": "rule"})
    assert rendered == "项目 demo 类型 rule 缺失 {{missing}}"

    custom = vault_root / ".teamharness" / "prompts" / "rule-validate.md"
    custom.parent.mkdir(parents=True, exist_ok=True)
    custom.write_text(
        "---\nname: rule-validate\nprompt_version: rule-validate-custom-v2\n---\n自定义验收提示词 {{project}}\n",
        encoding="utf-8",
    )
    loaded = prompts.load_prompt(vault_root, prompts.PROMPT_RULE_VALIDATE)
    assert loaded.source == "vault"
    assert loaded.version == "rule-validate-custom-v2"
    assert "自定义验收提示词" in loaded.text

    ensure_layout(vault_root, account="alice")
    assert custom.read_text(encoding="utf-8").startswith("---\nname: rule-validate")
    assert "自定义验收提示词" in custom.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 开发端预升维
# ---------------------------------------------------------------------------


def test_pre_distill_requires_body_or_model(vault_root: Path) -> None:
    _init(vault_root)
    with pytest.raises(pre_distill.PreDistillError, match="缺少升维后的正文"):
        pre_distill.submit_pre_distill(vault_root, kind="rule", project="demo", body="")
    with pytest.raises(pre_distill.PreDistillError, match="预升维只支持"):
        pre_distill.submit_pre_distill(vault_root, kind="memory", project="demo", body="x")
    with pytest.raises(pre_distill.PreDistillError, match="必须指定项目"):
        pre_distill.submit_pre_distill(vault_root, kind="rule", project="", body="x")
    with pytest.raises(pre_distill.PreDistillError, match="trigger_context"):
        pre_distill.submit_pre_distill(vault_root, kind="gotcha", project="demo", body="x")


def test_pre_distill_model_path(vault_root: Path) -> None:
    _init(vault_root)
    llm = ScriptedLLM(
        [
            {
                "title": "连接池归还",
                "statement": "数据库连接必须在事务结束后立即归还连接池，不能拖到请求结束",
                "trigger_context": "高并发下连接池耗尽",
                "expected_behavior": "事务结束即归还连接",
                "scope": ["project:demo", "database"],
                "scope_hypothesis": "所有使用连接池的服务都适用",
                "evidence_notes": ["压测时连接耗尽超时"],
                "confidence": 0.77,
                "reason": "项目内已验证",
            }
        ]
    )
    result = pre_distill.submit_pre_distill(
        vault_root,
        kind="rule",
        project="demo",
        body="",
        raw_context="压测时连接池耗尽，代码在请求结束后才释放连接",
        llm=llm,
    )
    assert result["candidate"]["distill_source"] == "model"
    assert result["candidate"]["confidence"] == pytest.approx(0.77)
    assert result["candidate"]["scope"] == ["project:demo", "database"]
    assert "连接" in result["candidate"]["title"]
    system = llm.calls[0]["messages"][0]["content"]
    assert "预升维" in system
    path = vault_root / result["asset"]["path"]
    body = split_frontmatter(path.read_text(encoding="utf-8"))[1]
    assert "事务结束后立即归还" in body


def test_pre_distill_stores_self_check_and_behavior_evidence(vault_root: Path) -> None:
    _init(vault_root)
    submitted = _submit_candidate(
        vault_root,
        self_check=_self_check_response(),
        behavior_test=_behavior_test(),
    )
    path = vault_root / submitted["asset"]["path"]
    meta = _meta(path)
    assert meta["self_check"]["scope_fit"] == "fit"
    assert meta["self_check"]["confidence"] == pytest.approx(0.9)
    assert meta["local_behavior_test"]["method"] == "subagent_contrast"
    assert meta["local_behavior_test"]["isolation"] == "clean_context"
    probe = meta["local_behavior_test"]["probes"][0]
    assert probe["verdict"] == "helpful"
    assert probe["baseline"] == "直接重试三次"
    assert "with_rule" in probe and "scenario" in probe
    candidate = submitted["candidate"]
    assert candidate["self_check"]["verdict"] == "confirm"
    assert candidate["local_behavior_test"]["probes"][0]["verdict"] == "helpful"
    assert "自检/行为对照证据" in submitted["message"]


def test_pre_distill_rejects_invalid_local_evidence(vault_root: Path) -> None:
    _init(vault_root)
    with pytest.raises(pre_distill.PreDistillError, match="self_check 应为"):
        _submit_candidate(vault_root, self_check="bad")
    with pytest.raises(pre_distill.PreDistillError, match="scope_fit 非法"):
        _submit_candidate(vault_root, self_check={"scope_fit": "wide"})
    with pytest.raises(pre_distill.PreDistillError, match="probes 必须是非空列表"):
        _submit_candidate(vault_root, behavior_test={"probes": []})
    bad_probe = _behavior_probe()
    bad_probe["verdict"] = "unknown"
    with pytest.raises(pre_distill.PreDistillError, match="verdict 非法"):
        _submit_candidate(vault_root, behavior_test={"probes": [bad_probe]})
    with pytest.raises(pre_distill.PreDistillError, match="scenario 不能为空"):
        bad = _behavior_probe()
        bad["scenario"] = ""
        _submit_candidate(vault_root, behavior_test={"probes": [bad]})
    with pytest.raises(pre_distill.PreDistillError, match="最多 5 条"):
        _submit_candidate(
            vault_root,
            behavior_test={"probes": [_behavior_probe() for _ in range(6)]},
        )


def test_validate_fast_path_uses_local_evidence_without_model(vault_root: Path) -> None:
    _init(vault_root)
    submitted = _submit_candidate(
        vault_root,
        confidence=0.86,
        self_check=_self_check_response(confidence=0.91),
        behavior_test=_behavior_test(),
    )
    path = vault_root / submitted["asset"]["path"]
    report = validation.validate_candidates(vault_root, llm=None)
    assert report["ok"] is True
    assert report["stats"]["confirmed"] == 1
    assert report["stats"]["model_calls"] == 0
    assert report["stats"]["local_evidence_used"] == 1
    meta = _meta(path)
    assert meta["status"] == "confirmed"
    assert meta["review_status"] == "approved"
    assert meta["behavior_test"] == "local_pass"
    assert meta["validation_source"] == "local_evidence"
    assert meta["confidence"] == pytest.approx(0.91)
    assert "采用开发端同轮自检与子 agent 行为对照证据通过" in meta["review_reason"]
    item = report["results"][0]
    assert item["disposition"] == "confirmed"
    assert item["validation_source"] == "local_evidence"
    assert item["behavior_tests"][0]["verdict"] == "helpful"


def test_validate_local_behavior_misleading_rejects_without_model(
    vault_root: Path,
) -> None:
    _init(vault_root)
    submitted = _submit_candidate(
        vault_root,
        behavior_test=_behavior_test("misleading", "带规则后被规则带偏"),
    )
    path = vault_root / submitted["asset"]["path"]
    report = validation.validate_candidates(vault_root, llm=None)
    assert report["stats"]["rejected"] == 1
    assert report["stats"]["model_calls"] == 0
    meta = _meta(path)
    assert meta["status"] == "deprecated"
    assert meta["review_status"] == "rejected_behavior"
    assert meta["behavior_test"] == "fail"
    assert meta["validation_source"] == "local_evidence"
    assert "子 agent 行为对照显示误导" in meta["review_reason"]


def test_validate_local_behavior_pass_skips_server_behavior_test(
    vault_root: Path,
) -> None:
    _init(vault_root)
    submitted = _submit_candidate(vault_root, behavior_test=_behavior_test())
    path = vault_root / submitted["asset"]["path"]
    llm = ScriptedLLM(
        [
            _validation_response(
                "confirm",
                confidence=0.9,
                probes=[{"scenario": "订单超时怎么办", "expected": "检查幂等"}],
            )
        ]
    )
    report = validation.validate_candidates(vault_root, llm=llm)
    assert report["stats"]["confirmed"] == 1
    assert report["stats"]["model_calls"] == 1
    assert report["stats"]["local_evidence_used"] == 1
    assert len(llm.calls) == 1
    meta = _meta(path)
    assert meta["status"] == "confirmed"
    assert meta["behavior_test"] == "local_pass"
    assert meta["validation_source"] == "local_evidence"
    assert report["results"][0]["validation_source"] == "local_evidence"


def test_validate_local_behavior_inconclusive_keeps_without_server_test(
    vault_root: Path,
) -> None:
    _init(vault_root)
    submitted = _submit_candidate(
        vault_root,
        behavior_test=_behavior_test("neutral", "两组回答没有明显差异"),
    )
    path = vault_root / submitted["asset"]["path"]
    llm = ScriptedLLM(
        [
            _validation_response(
                "confirm",
                confidence=0.9,
                probes=[{"scenario": "订单超时怎么办", "expected": "检查幂等"}],
            )
        ]
    )
    report = validation.validate_candidates(vault_root, llm=llm)
    assert report["results"][0]["disposition"] == "kept"
    assert report["stats"]["model_calls"] == 1
    meta = _meta(path)
    assert meta["status"] == "candidate"
    assert meta["review_status"] == "needs_review"
    assert meta["behavior_test"] == "inconclusive"
    assert meta["validation_source"] == "local_evidence"
    assert "证据不充分" in meta["review_reason"]


def test_validate_use_local_evidence_false_falls_back_to_server_behavior(
    vault_root: Path,
) -> None:
    _init(vault_root)
    submitted = _submit_candidate(vault_root, behavior_test=_behavior_test())
    path = vault_root / submitted["asset"]["path"]
    probes = [{"scenario": "订单超时怎么办", "expected": "检查幂等"}]
    llm = ScriptedLLM(
        [
            _validation_response("confirm", confidence=0.9, probes=probes),
            "A 回答",
            "B 回答",
            {"verdict": "helpful", "reason": "B 更准确", "confidence": 0.9},
        ]
    )
    report = validation.validate_candidates(
        vault_root, llm=llm, use_local_evidence=False
    )
    assert report["stats"]["confirmed"] == 1
    assert report["stats"]["model_calls"] == 4
    meta = _meta(path)
    assert meta["behavior_test"] == "pass"
    assert meta["validation_source"] == "server"


def test_pre_distill_reports_bad_model_output(vault_root: Path) -> None:
    _init(vault_root)
    llm = ScriptedLLM(["不是 JSON", "还不是 JSON", "仍不是 JSON"])
    with pytest.raises(pre_distill.PreDistillError, match="不合规"):
        pre_distill.submit_pre_distill(
            vault_root, kind="rule", project="demo", raw_context="报错", llm=llm
        )
    assert len(llm.calls) == 3


# ---------------------------------------------------------------------------
# 服务端验收与自动处置
# ---------------------------------------------------------------------------


def test_validate_confirm_promotes_candidate_with_behavior_test(vault_root: Path) -> None:
    _init(vault_root)
    submitted = _submit_candidate(vault_root)
    path = vault_root / submitted["asset"]["path"]
    probes = [{"scenario": "POST 创建订单超时了，要不要自动重试？", "expected": "先判断是否幂等，非幂等不自动重试"}]
    llm = ScriptedLLM(
        [
            _validation_response("confirm", confidence=0.92, probes=probes),
            "直接自动重试三次即可。",
            "先确认请求是否幂等；创建订单这类非幂等请求不能自动重试。",
            {"verdict": "helpful", "reason": "B 正确提醒幂等检查", "confidence": 0.9},
        ]
    )
    report = validation.validate_candidates(
        vault_root, llm=llm, now=datetime(2026, 1, 2, 3, 4, 5)
    )
    assert report["ok"] is True
    assert report["stats"]["candidates_found"] == 1
    assert report["stats"]["confirmed"] == 1
    assert report["stats"]["behavior_tests"] == 1
    assert report["stats"]["model_calls"] == 4
    assert report["report_path"] and (vault_root / report["report_path"]).is_file()
    meta = _meta(path)
    assert meta["status"] == "confirmed"
    assert meta["review_status"] == "approved"
    assert meta["behavior_test"] == "pass"
    assert meta["review_verdict"] == "confirm"
    assert meta["origin_device"]
    assert meta["scope"] == ["project:demo", "api"]
    result = report["results"][0]
    assert result["disposition"] == "confirmed"
    assert result["behavior_tests"][0]["verdict"] == "helpful"


def test_validate_narrow_tightens_scope_then_next_round_confirms(vault_root: Path) -> None:
    _init(vault_root)
    submitted = _submit_candidate(vault_root)
    path = vault_root / submitted["asset"]["path"]
    llm = ScriptedLLM(
        [_validation_response("narrow", suggested_scope=["project:demo", "backend-api"])]
    )
    first = validation.validate_candidates(vault_root, llm=llm)
    assert first["stats"]["narrowed"] == 1
    meta = _meta(path)
    assert meta["status"] == "candidate"
    assert meta["review_status"] == "scope_narrowed"
    assert meta["scope"] == ["project:demo", "backend-api"]
    assert meta["validation_rounds"] == 1

    llm2 = ScriptedLLM([_validation_response("confirm", confidence=0.9, probes=[])])
    second = validation.validate_candidates(vault_root, llm=llm2)
    assert second["stats"]["confirmed"] == 1
    meta2 = _meta(path)
    assert meta2["status"] == "confirmed"
    assert meta2["review_status"] == "approved"
    assert meta2["validation_rounds"] == 2
    assert meta2["behavior_test"] == "skipped"


def test_validate_reject_deprecates_candidate(vault_root: Path) -> None:
    _init(vault_root)
    submitted = _submit_candidate(vault_root)
    path = vault_root / submitted["asset"]["path"]
    llm = ScriptedLLM(
        [
            {
                "generalizable": False,
                "confidence": 0.85,
                "scope_fit": "narrow",
                "suggested_scope": [],
                "misleading_risk": "medium",
                "verdict": "reject",
                "reason": "过度具体，只对一次需求成立",
                "probes": [],
            }
        ]
    )
    report = validation.validate_candidates(vault_root, llm=llm)
    assert report["stats"]["rejected"] == 1
    meta = _meta(path)
    assert meta["status"] == "deprecated"
    assert meta["review_status"] == "rejected"
    assert "过度具体" in meta["review_reason"]


def test_validate_exact_duplicate_rejects_without_model(vault_root: Path) -> None:
    _init(vault_root)
    assets.add_asset(vault_root, "rule", "发布前必须跑全量回归", project="demo", status="confirmed")
    dup_path = vault_root / "projects" / "demo" / "rules" / "R002.md"
    dup_path.write_text(
        "---\ntitle: 重复规则\nstatus: candidate\npre_distill: true\norigin_device: dev-a\n---\n发布前必须跑全量回归\n",
        encoding="utf-8",
    )
    report = validation.validate_candidates(vault_root, llm=None)
    assert report["stats"]["rejected"] == 1
    assert report["stats"]["model_calls"] == 0
    meta = _meta(dup_path)
    assert meta["status"] == "deprecated"
    assert meta["review_status"] == "rejected"
    assert "R001" in meta["review_reason"]


def test_validate_without_llm_keeps_candidate_unverified(vault_root: Path) -> None:
    _init(vault_root)
    submitted = _submit_candidate(vault_root)
    path = vault_root / submitted["asset"]["path"]
    report = validation.validate_candidates(vault_root, llm=None)
    assert report["stats"]["skipped"] == 1
    assert report["results"][0]["reason"] == "未配置模型，跳过验收"
    meta = _meta(path)
    assert meta["status"] == "candidate"
    assert meta["review_status"] == "unverified"


def test_validate_low_confidence_or_high_risk_keeps_candidate(vault_root: Path) -> None:
    _init(vault_root)
    submitted = _submit_candidate(vault_root)
    path = vault_root / submitted["asset"]["path"]
    llm = ScriptedLLM([_validation_response("confirm", confidence=0.5, probes=[])])
    report = validation.validate_candidates(vault_root, llm=llm)
    assert report["results"][0]["disposition"] == "kept"
    meta = _meta(path)
    assert meta["status"] == "candidate"
    assert meta["review_status"] == "needs_review"
    assert "低于晋级阈值" in meta["review_reason"]

    llm2 = ScriptedLLM(
        [_validation_response("confirm", confidence=0.9, misleading_risk="high", probes=[])]
    )
    report2 = validation.validate_candidates(vault_root, llm=llm2)
    assert report2["results"][0]["disposition"] == "kept"
    meta2 = _meta(path)
    assert meta2["status"] == "candidate"
    assert "高误导风险" in meta2["review_reason"]


def test_validate_behavior_misleading_rejects_and_neutral_keeps(vault_root: Path) -> None:
    _init(vault_root)
    submitted = _submit_candidate(vault_root)
    path = vault_root / submitted["asset"]["path"]
    probes = [{"scenario": "订单接口超时怎么处理？", "expected": "先判断是否幂等"}]
    llm = ScriptedLLM(
        [
            _validation_response("confirm", confidence=0.92, probes=probes),
            "A 回答",
            "B 回答",
            {"verdict": "misleading", "reason": "B 生搬硬套规则", "confidence": 0.88},
        ]
    )
    report = validation.validate_candidates(vault_root, llm=llm)
    assert report["stats"]["rejected"] == 1
    meta = _meta(path)
    assert meta["status"] == "deprecated"
    assert meta["review_status"] == "rejected_behavior"
    assert meta["behavior_test"] == "fail"

    submitted2 = _submit_candidate(
        vault_root,
        body="所有 HTTP 接口都必须加上指数退避重试",
        title="接口重试",
        scope=["project:demo"],
    )
    path2 = vault_root / submitted2["asset"]["path"]
    llm2 = ScriptedLLM(
        [
            _validation_response("confirm", confidence=0.92, probes=probes),
            "A 回答",
            "B 回答",
            {"verdict": "neutral", "reason": "没有明显差异", "confidence": 0.6},
        ]
    )
    report2 = validation.validate_candidates(vault_root, llm=llm2)
    assert report2["results"][0]["disposition"] == "kept"
    meta2 = _meta(path2)
    assert meta2["status"] == "candidate"
    assert meta2["review_status"] == "needs_review"
    assert meta2["behavior_test"] == "inconclusive"


def test_validate_model_failure_keeps_candidate_and_write_false_is_noop(
    vault_root: Path,
) -> None:
    _init(vault_root)
    submitted = _submit_candidate(vault_root)
    path = vault_root / submitted["asset"]["path"]
    llm = ScriptedLLM([])
    report = validation.validate_candidates(vault_root, llm=llm)
    assert report["results"][0]["disposition"] == "kept"
    assert "模型验收调用异常" in report["results"][0]["reason"]
    meta = _meta(path)
    assert meta["status"] == "candidate"
    assert meta["review_status"] == "needs_review"

    llm2 = ScriptedLLM([_validation_response("confirm", confidence=0.9, probes=[])])
    report2 = validation.validate_candidates(vault_root, llm=llm2, write=False)
    assert report2["results"][0]["disposition"] == "confirmed"
    assert "report_path" not in report2
    assert _meta(path)["status"] == "candidate"


def test_validate_uses_vault_prompt_override(vault_root: Path) -> None:
    _init(vault_root)
    _submit_candidate(vault_root)
    custom = vault_root / ".teamharness" / "prompts" / "rule-validate.md"
    custom.write_text(
        "---\nname: rule-validate\nprompt_version: custom-v9\n---\n自定义验收提示词\n",
        encoding="utf-8",
    )
    llm = ScriptedLLM([_validation_response("confirm", confidence=0.9, probes=[])])
    report = validation.validate_candidates(vault_root, llm=llm)
    assert llm.calls[0]["messages"][0]["content"] == "自定义验收提示词"
    assert report["prompt_versions"]["rule-validate"] == "custom-v9"


# ---------------------------------------------------------------------------
# 候选跨端可见性
# ---------------------------------------------------------------------------


def _write_candidate_rule(root: Path, rel: str, body: str, origin: str = "dev-a") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntitle: 候选规则\nstatus: candidate\norigin_device: {origin}\n---\n{body}\n",
        encoding="utf-8",
    )
    return path


def _set_device(root: Path, device: str) -> None:
    path = root / ".harness-cache" / "usage" / "device_id"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(device + "\n", encoding="utf-8")


def test_candidate_visible_on_origin_device_hidden_on_others(vault_root: Path) -> None:
    _init(vault_root)
    _write_candidate_rule(vault_root, "projects/demo/rules/R001.md", "本机候选规则唯一内容甲", "dev-a")
    _write_candidate_rule(vault_root, "projects/demo/rules/R002.md", "旧候选规则无来源乙", "")
    _write_candidate_rule(vault_root, "harness/rules/R010.md", "顶层候选规则唯一内容丙", "dev-a")
    assets.add_asset(vault_root, "rule", "普通已确认规则丁", project="demo", status="confirmed")
    path = vault_root / "projects/demo/rules/R002.md"
    path.write_text(
        "---\ntitle: 旧候选\nstatus: candidate\n---\n旧候选规则无来源乙\n",
        encoding="utf-8",
    )

    _set_device(vault_root, "dev-a")
    own = build_resume(vault_root, project="demo", top_k=20)
    assert {ref.asset_id for ref in own.rules} >= {"R001", "R002", "R003"}
    injection = context.build_injection(vault_root, project="demo")
    assert "本机候选规则唯一内容甲" in injection

    _set_device(vault_root, "dev-b")
    other = build_resume(vault_root, project="demo", top_k=20)
    ids = {ref.asset_id for ref in other.rules}
    assert "R001" not in ids
    assert "R002" in ids  # 旧的无 origin_device 候选保持可见
    assert "R003" in ids
    injection_b = context.build_injection(vault_root, project="demo")
    assert "本机候选规则唯一内容甲" not in injection_b


def test_materialize_and_memory_graph_filter_foreign_candidates(vault_root: Path) -> None:
    _init(vault_root)
    _write_candidate_rule(vault_root, "harness/rules/R010.md", "顶层候选规则唯一内容丙", "dev-a")
    _write_candidate_rule(vault_root, "projects/demo/rules/R001.md", "项目候选规则唯一内容戊", "dev-a")

    _set_device(vault_root, "dev-b")
    files_b = {path.name for _section, path in materialize.harness_files(vault_root)}
    assert "R010.md" not in files_b
    assert "R001.md" not in files_b
    memory_graph.rebuild_index(vault_root)
    foreign = memory_graph.search_memory(vault_root, "唯一内容戊", project="demo")
    assert all(hit.get("asset_id") != "R001" for hit in foreign["hits"])
    foreign_top = memory_graph.search_memory(vault_root, "唯一内容丙")
    assert all(hit.get("asset_id") != "R010" for hit in foreign_top["hits"])

    _set_device(vault_root, "dev-a")
    files_a = {path.name for _section, path in materialize.harness_files(vault_root)}
    assert "R010.md" in files_a
    assert "R001.md" not in files_a  # 项目级规则不进 harness 物化
    memory_graph.rebuild_index(vault_root)
    own = memory_graph.search_memory(vault_root, "唯一内容戊", project="demo")
    assert any(hit.get("asset_id") == "R001" for hit in own["hits"])


# ---------------------------------------------------------------------------
# MCP / CLI / 服务夜间接入
# ---------------------------------------------------------------------------


def test_mcp_rule_submit_creates_candidate_and_respects_trigger_gate(
    vault_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init(vault_root)
    monkeypatch.setenv("HARNESS_VAULT_ROOT", str(vault_root))
    result = execute_tool(
        None,
        "rule_submit",
        {
            "kind": "rule",
            "project": "demo",
            "body": "修改公共接口前先查全部调用方并补回归",
            "scope": "project:demo,api",
            "scope_hypothesis": "公共层改动通用，先限定 demo",
            "evidence_notes": "改签名后漏改调用方导致线上报错",
            "confidence": 0.8,
            "trigger_event": "error",
            "self_check": _self_check_response(),
            "behavior_test": _behavior_test(),
        },
    )
    assert "result" in result, result
    payload = result["result"]
    assert payload["ok"] is True and payload["created"] is True
    assert payload["candidate"]["status"] == "candidate"
    assert payload["gate"]["proceed"] is True
    path = vault_root / payload["asset"]["path"]
    assert path.is_file()
    meta = _meta(path)
    assert meta["status"] == "candidate"
    assert meta["pre_distill"] is True
    assert meta["origin_device"]
    assert meta["self_check"]["scope_fit"] == "fit"
    assert meta["local_behavior_test"]["probes"][0]["verdict"] == "helpful"

    skipped = execute_tool(
        None,
        "rule_submit",
        {
            "kind": "rule",
            "project": "demo",
            "body": "成功信号不该触发提交",
            "trigger_event": "success",
        },
    )
    assert skipped["result"]["skipped"] is True
    assert skipped["result"]["candidate"] is None

    missing = execute_tool(None, "rule_submit", {"kind": "rule", "project": "", "body": "x"})
    assert "error" in missing and "project" in missing["error"]


def test_cli_rule_submit(
    vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _init(vault_root)
    assert cli_main(["login", "alice", "--local-root", str(vault_root)]) == 0
    capsys.readouterr()
    code = cli_main(
        [
            "rule",
            "submit",
            "批量删除前必须先列出目标并二次确认",
            "--kind",
            "rule",
            "--project",
            "demo",
            "--scope",
            "project:demo",
            "--scope-hypothesis",
            "危险操作通用，先在 demo 验证",
            "--evidence-notes",
            "误删测试数据",
            "--confidence",
            "0.78",
            "--self-check",
            json.dumps(_self_check_response()),
            "--behavior-test",
            json.dumps(_behavior_test()),
            "--json",
        ]
    )
    assert code == 0
    output = json.loads(capsys.readouterr().out)
    assert output["ok"] is True and output["created"] is True
    assert output["candidate"]["kind"] == "rule"
    assert output["candidate"]["self_check"]["scope_fit"] == "fit"
    assert output["candidate"]["local_behavior_test"]["probes"][0]["verdict"] == "helpful"
    meta = _meta(vault_root / output["asset"]["path"])
    assert meta["self_check"]["verdict"] == "confirm"
    assert meta["local_behavior_test"]["method"] == "subagent_contrast"
    assert (vault_root / output["asset"]["path"]).is_file()

    bad_code = cli_main(
        [
            "rule",
            "submit",
            "非法 JSON 不应写入",
            "--project",
            "demo",
            "--self-check",
            "{bad",
            "--json",
        ]
    )
    assert bad_code == 1
    assert "--self-check 不是合法 JSON" in capsys.readouterr().err

    skip_code = cli_main(
        [
            "rule",
            "submit",
            "不该提交的内容",
            "--project",
            "demo",
            "--trigger-event",
            "success",
            "--json",
        ]
    )
    assert skip_code == 0
    skipped = json.loads(capsys.readouterr().out)
    assert skipped["skipped"] is True


def test_service_nightly_runs_validation_stage(
    vault_root: Path, app_home: Path
) -> None:
    from server.vault import git_ops

    _init(vault_root)
    git_ops.init_repo(vault_root)
    git_ops.ensure_identity(vault_root)
    assert cli_main(["login", "alice", "--local-root", str(vault_root)]) == 0
    submitted = _submit_candidate(vault_root)
    git_ops.commit_all(vault_root, "seed candidate")
    path = vault_root / submitted["asset"]["path"]
    llm = ScriptedLLM([_validation_response("confirm", confidence=0.9, probes=[])])
    result = service.run_nightly(
        "alice", llm=llm, now=datetime(2026, 1, 3, 4, 5, 6)
    )
    assert result.ok is True, result.message
    assert "pull" in result.detail and "batch" in result.detail
    assert result.detail["validation"]["stats"]["confirmed"] == 1
    assert "候选验收：确认 1" in result.message
    meta = _meta(path)
    assert meta["status"] == "confirmed"
    assert meta["review_status"] == "approved"
