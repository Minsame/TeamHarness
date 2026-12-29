"""资源全链路环节拆分：触发 → 记录 → 同步 → 提炼 → 验收 → 使用。

每个环节有明确的输入/输出边界，默认走内置实现（builtin）。解耦方式：
- vault 里的 `.teamharness/pipeline.yaml` 可按环节覆盖 `handler: "包.模块:函数"`
  以及传给该实现的 `options`，整体替换某一环节无需改核心代码；
- 调用方统一走 `run_stage(root, stage, ...)`，拿到的是环节返回值，不关心内部实现；
- 代码内也可通过 `StageContext.overrides` 注入替身，便于测试与嵌入使用。

环节职责：
- trigger：判断某个信号（错误 / 纠正 / 踩坑 / 反馈）是否应触发开发端预升维；
- record：写入资产 / 预升维候选 / 使用事件；
- sync：与远端同步（提交、拉取、冲突裁决、推送）；
- distill：夜间批确定性预筛 + 模型合并判定；
- validate：服务端验收候选（泛化性 / 误导风险 / 带规则对照测试）并自动处置；
- use：装配上下文或每轮注入文本。
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

import yaml

from server.vault.layout import PIPELINE_CONFIG_RELPATH

STAGE_TRIGGER = "trigger"
STAGE_RECORD = "record"
STAGE_SYNC = "sync"
STAGE_DISTILL = "distill"
STAGE_VALIDATE = "validate"
STAGE_USE = "use"
STAGE_NAMES: tuple[str, ...] = (
    STAGE_TRIGGER,
    STAGE_RECORD,
    STAGE_SYNC,
    STAGE_DISTILL,
    STAGE_VALIDATE,
    STAGE_USE,
)

BUILTIN_HANDLER = "builtin"

# 触发预升维的信号：错误、纠正、踩坑类反馈才值得沉淀；成功/已应用等不触发
PRE_DISTILL_SIGNALS: tuple[str, ...] = (
    "error",
    "failed",
    "misleading",
    "corrected",
    "trigger_miss",
    "scenario_fail",
    "user_correction",
    "gotcha",
)

StageHandler = Callable[..., Any]


class PipelineError(RuntimeError):
    """环节配置或环节执行不合法。"""


@dataclass
class StageContext:
    """一次环节调用的上下文；各环节只依赖这里显式传入的信息。"""

    root: Path
    project: str = ""
    llm: Any = None
    now: datetime | None = None
    options: dict[str, Any] = field(default_factory=dict)
    overrides: dict[str, StageHandler] = field(default_factory=dict)


@dataclass(frozen=True)
class StageConfig:
    """单个环节的配置。"""

    stage: str
    handler: str = BUILTIN_HANDLER
    options: dict[str, Any] = field(default_factory=dict)

    @property
    def is_custom(self) -> bool:
        return self.handler != BUILTIN_HANDLER


def _normalize_stage_config(stage: str, raw: Any) -> StageConfig:
    if raw is None:
        return StageConfig(stage=stage)
    if isinstance(raw, str):
        handler = raw.strip() or BUILTIN_HANDLER
        return StageConfig(stage=stage, handler=handler)
    if not isinstance(raw, dict):
        raise PipelineError(
            f"环节 {stage} 的配置应为字符串或映射，实际为 {type(raw).__name__}"
        )
    handler = str(raw.get("handler") or BUILTIN_HANDLER).strip() or BUILTIN_HANDLER
    options = raw.get("options") or {}
    if not isinstance(options, dict):
        raise PipelineError(f"环节 {stage} 的 options 应为映射")
    return StageConfig(stage=stage, handler=handler, options=dict(options))


def load_pipeline_config(root: Path | str) -> dict[str, StageConfig]:
    """读取 `.teamharness/pipeline.yaml`；缺失时所有环节使用内置默认配置。"""
    base = Path(root)
    path = base / PIPELINE_CONFIG_RELPATH
    configs: dict[str, StageConfig] = {
        stage: StageConfig(stage=stage) for stage in STAGE_NAMES
    }
    if not path.is_file():
        return configs
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise PipelineError(f"环节配置读取失败（{path}）：{exc}") from exc
    if raw is None:
        return configs
    if not isinstance(raw, dict):
        raise PipelineError(f"环节配置格式错误（{path}）：顶层应为映射")
    stages = raw.get("stages") or {}
    if not isinstance(stages, dict):
        raise PipelineError(f"环节配置格式错误（{path}）：stages 应为映射")
    for name, spec in stages.items():
        stage = str(name or "").strip()
        if stage not in STAGE_NAMES:
            raise PipelineError(
                f"环节配置包含未知环节：{name!r}，可选：{' / '.join(STAGE_NAMES)}"
            )
        configs[stage] = _normalize_stage_config(stage, spec)
    return configs


def _import_handler(stage: str, spec: str) -> StageHandler:
    if ":" not in spec:
        raise PipelineError(
            f"环节 {stage} 的 handler 格式应为 \"包.模块:函数\"（或 builtin），收到：{spec!r}"
        )
    module_name, attr_path = spec.split(":", 1)
    module_name = module_name.strip()
    attr_path = attr_path.strip()
    if not module_name or not attr_path:
        raise PipelineError(
            f"环节 {stage} 的 handler 格式应为 \"包.模块:函数\"（或 builtin），收到：{spec!r}"
        )
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:  # noqa: BLE001 - 配置指向的模块导入失败要给出可读原因
        raise PipelineError(f"环节 {stage} 的 handler 模块无法导入：{module_name}（{exc}）") from exc
    target: Any = module
    try:
        for part in attr_path.split("."):
            target = getattr(target, part)
    except AttributeError as exc:
        raise PipelineError(
            f"环节 {stage} 的 handler 不存在：{spec!r}（{module_name} 中没有 {attr_path}）"
        ) from exc
    if not callable(target):
        raise PipelineError(f"环节 {stage} 的 handler 不可调用：{spec!r}")
    return target


def resolve_stage_handler(
    root: Path | str,
    stage: str,
    *,
    config: Mapping[str, StageConfig] | None = None,
    overrides: Mapping[str, StageHandler] | None = None,
) -> StageHandler:
    """解析某环节的实际实现：代码覆盖 → 配置 handler → 内置实现。"""
    if stage not in STAGE_NAMES:
        raise PipelineError(f"未知环节：{stage!r}，可选：{' / '.join(STAGE_NAMES)}")
    if overrides and stage in overrides:
        handler = overrides[stage]
        if not callable(handler):
            raise PipelineError(f"环节 {stage} 的代码覆盖不可调用")
        return handler
    configs = dict(config) if config is not None else load_pipeline_config(root)
    stage_cfg = configs.get(stage) or StageConfig(stage=stage)
    if stage_cfg.is_custom:
        return _import_handler(stage, stage_cfg.handler)
    builtin = BUILTIN_STAGE_HANDLERS.get(stage)
    if builtin is None:
        raise PipelineError(f"环节 {stage} 没有内置实现，请在 pipeline.yaml 中配置 handler")
    return builtin


def run_stage(
    root: Path | str,
    stage: str,
    *,
    ctx: StageContext | None = None,
    **kwargs: Any,
) -> Any:
    """执行一个环节：解析实现 + 合并配置 options 后调用。

    自定义 handler 的签名约定为 `handler(ctx: StageContext, **kwargs)`。
    """
    base = Path(root)
    if stage not in STAGE_NAMES:
        raise PipelineError(f"未知环节：{stage!r}，可选：{' / '.join(STAGE_NAMES)}")
    context = ctx or StageContext(root=base)
    if context.root != base:
        context = replace(context, root=base)
    configs = load_pipeline_config(base)
    handler = resolve_stage_handler(
        base,
        stage,
        config=configs,
        overrides=context.overrides,
    )
    merged_options = {
        **configs[stage].options,
        **context.options,
    }
    call_ctx = replace(context, options=merged_options)
    if stage == STAGE_RECORD and call_ctx.llm is None and "llm" in kwargs:
        call_ctx = replace(call_ctx, llm=kwargs.pop("llm"))
    return handler(call_ctx, **kwargs)


# ---------------------------------------------------------------------------
# 内置环节实现
# ---------------------------------------------------------------------------


def _trigger_builtin(ctx: StageContext, *, event: str = "", **kwargs: Any) -> dict[str, Any]:
    signal = str(event or "").strip().lower()
    if not signal or signal in PRE_DISTILL_SIGNALS:
        return {
            "stage": STAGE_TRIGGER,
            "proceed": True,
            "signal": signal or "manual",
            "reason": f"信号 {signal or 'manual'} 触发开发端预升维",
        }
    return {
        "stage": STAGE_TRIGGER,
        "proceed": False,
        "signal": signal,
        "reason": f"信号 {signal} 不属于错误/纠正/踩坑类，不触发预升维",
    }


def _record_builtin(
    ctx: StageContext, *, action: str = "asset", **kwargs: Any
) -> dict[str, Any]:
    normalized = str(action or "asset").strip().lower()
    if normalized == "pre_distill":
        from server.vault.pre_distill import submit_pre_distill

        kwargs.setdefault("llm", ctx.llm)
        return submit_pre_distill(ctx.root, **kwargs)
    if normalized == "asset":
        from server.vault.assets import add_asset

        kind = kwargs.pop("kind")
        body = kwargs.pop("body")
        return add_asset(ctx.root, kind, body, **kwargs)
    if normalized == "event":
        from server.vault.rule_events import record_event

        asset_id = kwargs.pop("asset_id")
        event = kwargs.pop("event")
        return record_event(ctx.root, asset_id, event, **kwargs)
    raise PipelineError(
        f"record 环节不支持的动作：{action!r}，可选：asset / pre_distill / event"
    )


def _sync_builtin(
    ctx: StageContext,
    *,
    remote: str = "origin",
    branch: str = "",
    push_enabled: bool = True,
    **kwargs: Any,
) -> Any:
    from server.vault import service as service_mod

    return service_mod.sync(
        ctx.root,
        remote=remote,
        branch=branch,
        push_enabled=push_enabled,
        **kwargs,
    )


def _distill_builtin(
    ctx: StageContext,
    *,
    force: bool = False,
    write: bool = True,
    max_model_calls: int | None = None,
    **kwargs: Any,
) -> Any:
    from server.vault import service as service_mod

    params: dict[str, Any] = {
        "llm": ctx.llm,
        "force": force,
        "write": write,
        "now": ctx.now,
        **kwargs,
    }
    if max_model_calls is not None:
        params["max_model_calls"] = max_model_calls
    return service_mod.run_batch(ctx.root, **params)


def _validate_builtin(
    ctx: StageContext, *, write: bool = True, **kwargs: Any
) -> dict[str, Any]:
    from server.vault.validation import (
        HIGH_CONFIDENCE_FLOOR,
        validate_candidates,
    )

    opts = ctx.options
    params: dict[str, Any] = {
        "llm": ctx.llm,
        "now": ctx.now,
        "write": write,
        "high_confidence": float(opts.get("high_confidence", HIGH_CONFIDENCE_FLOOR)),
        "max_probes": int(opts.get("max_probes", 2)),
        "behavior_test": bool(opts.get("behavior_test", True)),
        "use_local_evidence": bool(opts.get("use_local_evidence", True)),
        "max_rounds": int(opts.get("max_rounds", 2)),
    }
    params.update(kwargs)
    return validate_candidates(ctx.root, **params)


def _use_builtin(
    ctx: StageContext,
    *,
    mode: str = "injection",
    project: str = "",
    since: str = "",
    query: str = "",
    top_k: int | None = None,
    budget_chars: int | None = None,
    surface_source: str = "",
    **kwargs: Any,
) -> Any:
    from server.vault import context as context_mod

    normalized = str(mode or "injection").strip().lower()
    selected_project = project or ctx.project
    if normalized == "context":
        return context_mod.vault_context(
            ctx.root,
            project=selected_project,
            since=since,
            query=query,
            top_k=top_k or 40,
            surface_source=surface_source,
        )
    if normalized == "injection":
        params: dict[str, Any] = {
            "project": selected_project,
            "since": since,
            "query": query,
            "surface_source": surface_source,
            **kwargs,
        }
        if top_k is not None:
            params["top_k"] = top_k
        if budget_chars is not None:
            params["budget_chars"] = budget_chars
        return context_mod.build_injection(ctx.root, **params)
    raise PipelineError(f"use 环节不支持的模式：{mode!r}，可选：injection / context")


BUILTIN_STAGE_HANDLERS: dict[str, StageHandler] = {
    STAGE_TRIGGER: _trigger_builtin,
    STAGE_RECORD: _record_builtin,
    STAGE_SYNC: _sync_builtin,
    STAGE_DISTILL: _distill_builtin,
    STAGE_VALIDATE: _validate_builtin,
    STAGE_USE: _use_builtin,
}


def pipeline_overview(root: Path | str) -> list[dict[str, Any]]:
    """列出六个环节当前生效的 handler 与 options，供诊断/CLI 展示。"""
    configs = load_pipeline_config(root)
    return [
        {
            "stage": stage,
            "handler": configs[stage].handler,
            "custom": configs[stage].is_custom,
            "options": dict(configs[stage].options),
        }
        for stage in STAGE_NAMES
    ]


__all__ = [
    "BUILTIN_HANDLER",
    "BUILTIN_STAGE_HANDLERS",
    "PRE_DISTILL_SIGNALS",
    "STAGE_DISTILL",
    "STAGE_NAMES",
    "STAGE_RECORD",
    "STAGE_SYNC",
    "STAGE_TRIGGER",
    "STAGE_USE",
    "STAGE_VALIDATE",
    "PipelineError",
    "StageConfig",
    "StageContext",
    "StageHandler",
    "load_pipeline_config",
    "pipeline_overview",
    "resolve_stage_handler",
    "run_stage",
]