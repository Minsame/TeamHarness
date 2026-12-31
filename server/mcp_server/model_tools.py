"""模型可调用的 TeamHarness 原生语义工具（MCP）。

职责：只保留需要模型语义判断的 `change_record`，记录规则/本体/技能等资产变更的
原因与触发场景；固定流程（安装/回传/同步/项目初始化/失败收件箱等）由软件和 CLI 自动处理。
不负责：团队协作 bridge 工具和既有记忆/规则工具，它们保留在 tools.py。
"""

from __future__ import annotations

from typing import Any, Callable

from server.vault import failures

MODEL_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "change_record",
        "description": "记录规则/本体/技能等资产变更的原因与触发场景，供服务端审核和后续查询；原因与场景必填。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "targets": {"type": "array", "items": {"type": "string"}, "description": "变更目标相对路径列表"},
                "reason": {"type": "string"},
                "scenario": {"type": "string"},
                "action": {"type": "string", "enum": ["create", "update", "delete"], "default": "update"},
                "source": {"type": "string", "default": "mcp"},
                "source_tool": {"type": "string"},
                "evidence": {"type": "string"},
                "project": {"type": "string"},
                "status": {"type": "string", "default": "candidate"},
            },
            "required": ["targets", "reason", "scenario"],
        },
    },
]

MODEL_TOOL_NAMES = tuple(item["name"] for item in MODEL_TOOL_DEFINITIONS)


def _require(arguments: dict[str, Any], key: str) -> str:
    value = str(arguments.get(key, "") or "").strip()
    if not value:
        raise ValueError(f"必须提供 {key}")
    return value


def _string_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _the_root() -> Any:
    from server.vault.context import resolve_vault_root

    return resolve_vault_root(None)


def _change_record(arguments: dict[str, Any]) -> dict[str, Any]:
    from server.vault import changes

    return changes.record_change(
        _the_root(), targets=_string_list(arguments.get("targets")),
        reason=_require(arguments, "reason"), scenario=_require(arguments, "scenario"),
        action=str(arguments.get("action", "update") or "update"),
        source=str(arguments.get("source", "mcp") or "mcp"),
        source_tool=str(arguments.get("source_tool", "") or ""),
        evidence=str(arguments.get("evidence", "") or ""),
        project=str(arguments.get("project", "") or ""),
        status=str(arguments.get("status", "candidate") or "candidate"),
    )


_HANDLERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "change_record": _change_record,
}


def execute_model_tool(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """执行模型语义工具；未知工具返回空字典交给 tools.py 的既有分支。"""
    handler = _HANDLERS.get(tool_name)
    if handler is None:
        return {}
    try:
        return {"result": handler(arguments)}
    except Exception as exc:  # noqa: BLE001 - 统一转为模型可读结构化错误并持久化非参数异常
        if isinstance(exc, failures.FailureError):
            code = "failure_record_error"
        elif isinstance(exc, (ValueError, TypeError)):
            code = "invalid_argument"
        else:
            code = "model_tool_failed"
        payload = {
            "error": str(exc), "error_code": code,
            "retryable": code == "model_tool_failed",
            "hint": "查看 error 字段修正参数或失败原因；固定流程失败由软件自动记录到本机失败收件箱",
        }
        if code == "model_tool_failed":
            try:
                failures.record_failure(
                    _the_root(), source="mcp", operation=tool_name, error_code=code,
                    category="model_fix", action_key=f"mcp:{tool_name}", retryable=True,
                    message=f"MCP 工具 {tool_name} 执行失败：{exc}",
                    next_actions=["读取 error 与上下文，修复代码/数据后重试该工具"],
                    details={"tool": tool_name, "arguments": arguments},
                )
            except Exception as ledger_exc:  # noqa: BLE001 - 保留原始工具错误并附带台账写入失败信息
                payload["record_error"] = str(ledger_exc)
        return payload


__all__ = ["MODEL_TOOL_DEFINITIONS", "MODEL_TOOL_NAMES", "execute_model_tool"]