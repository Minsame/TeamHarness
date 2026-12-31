"""MCP 模型语义工具测试：只保留 change_record，固定流程工具已从 MCP 撤出。"""

from __future__ import annotations

from pathlib import Path

from server.mcp_server.model_tools import MODEL_TOOL_NAMES
from server.mcp_server.tools import TOOL_DEFINITIONS, execute_tool
from server.vault.layout import ensure_layout

REMOVED_FIXED_TOOLS = (
    "skill_list", "skill_install", "skill_pending", "skill_harvest",
    "project_init", "project_join", "change_list", "vault_sync", "vault_status",
    "error_list", "error_show", "error_resolve", "error_ignore",
)


def test_model_tools_only_keep_change_record(tmp_path: Path, monkeypatch) -> None:
    vault = tmp_path / "vault"
    ensure_layout(vault, account="alice")
    monkeypatch.setenv("HARNESS_VAULT_ROOT", str(vault))
    names = {tool["name"] for tool in TOOL_DEFINITIONS}
    assert MODEL_TOOL_NAMES == ("change_record",)
    for removed in REMOVED_FIXED_TOOLS:
        assert removed not in names
        result = execute_tool(None, removed, {})
        assert result.get("error") == f"unknown tool: {removed}"

    recorded = execute_tool(None, "change_record", {
        "targets": ["harness/rules/R001.md"],
        "reason": "补充规则适用边界", "scenario": "模型使用时发现旧规则范围过宽",
    })
    assert recorded["result"]["change_id"] == "C001"

    invalid = execute_tool(None, "change_record", {"targets": ["x"], "reason": "", "scenario": ""})
    assert invalid["error_code"] == "invalid_argument" and invalid["retryable"] is False