"""MCP 工具注册。

6 个工具：
- ask_peer：向 peer AI 提问（按 peer_id 或 tag 路由）
- search_team_assets：搜索团队资产
- list_peers：列出已知 peer
- share_asset：资产定向共享
- resume_conversation：恢复暂停的对话
- get_context：读取本机个人金库的上下文（离线，不访问网络）

前 5 个走 TransportBridge（团队链路，默认关闭）；get_context 只读本机 vault，
不依赖 bridge，因此断网也能用。
"""

from __future__ import annotations

from typing import Any

# 工具定义（名称、描述、输入 schema）
TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "get_context",
        "description": (
            "读取本机个人金库（TeamHarness vault）的上下文，完全离线、不访问网络。"
            "返回：本体背景（MEMORY.md）、当前项目的续接简报（最近决策、未完成 TODO）、"
            "以及统一资产索引——个人档案（偏好 / 个人信息 / 近期关注 / 常用语 / 描述对象）"
            "与规则 / 踩坑 / 场景同级，共用分类与标签，按分类分组合并展示，"
            "每条带类型、ID、标题、摘要、标签、别名、关联与文件路径。"
            "个人档案与规则可按分类互查；开场不知道背景或需要找规则、个人信息时调用；"
            "需要正文时按返回的路径读取本机文件。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "项目名；只有一个项目时可省略"},
                "since": {
                    "type": "string",
                    "description": "只看该时间之后的决策 / 待办：7d / 2w / YYYY-MM-DD（可选）",
                },
                "query": {"type": "string", "description": "资产（规则 / 个人档案 / 踩坑 / 场景）的查询词（可选）"},
                "top_k": {
                    "type": "integer",
                    "description": "规则类资产条数上限（个人档案单独计数）",
                    "default": 8,
                },
                "budget_chars": {
                    "type": "integer",
                    "description": "返回文本的字数预算（可选，缺省不裁剪）",
                },
            },
        },
    },
    {
        "name": "ask_peer",
        "description": (
            "当你需要向其他成员的 AI 提问、讨论或共享资产时调用。"
            "向指定 peer 的 AI 提问：peer_id 指定目标成员时走点对点通信，"
            "tag 指定标签时按标签路由到匹配的候选 peer。"
            "peer 在线时实时通信，离线时自动降级为影子联络。"
            "peer_id 与 tag 二选一（同时提供时优先 peer_id）。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "peer_id": {"type": "string", "description": "目标 peer 的成员 ID（与 tag 二选一）"},
                "tag": {"type": "string", "description": "按标签路由（如 \"运维\"），与 peer_id 二选一"},
                "question": {"type": "string", "description": "提问内容"},
                "in_reply_to": {"type": "string", "description": "关联的前驱事件 ID（回复链，可选）"},
            },
            "required": ["question"],
        },
    },
    {
        "name": "list_peers",
        "description": "列出当前可用的 peer 列表。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "share_asset",
        "description": "向指定 peer 共享资产。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "asset_id": {"type": "string", "description": "资产 ID"},
                "to_peer_id": {"type": "string", "description": "目标 peer ID"},
                "content": {"type": "object", "description": "资产内容（可选）"},
            },
            "required": ["asset_id", "to_peer_id"],
        },
    },
    {
        "name": "search_team_assets",
        "description": "搜索团队共享资产库。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索查询"},
                "limit": {"type": "integer", "description": "返回数量上限", "default": 10},
            },
            "required": ["query"],
        },
    },
    {
        "name": "resume_conversation",
        "description": (
            "恢复与指定 peer 的暂停对话。当 peer 重新上线且有未完成的对话时调用。"
            "基于 in_reply_to 链重建上下文，返回历史事件列表。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "peer_id": {"type": "string", "description": "目标 peer 的成员 ID"},
            },
            "required": ["peer_id"],
        },
    },
]


def _execute_get_context(arguments: dict[str, Any]) -> dict[str, Any]:
    """离线读取本机金库上下文（不触碰 bridge，不访问网络）。

    vault 路径解析顺序：显式 vault_root → 环境变量 HARNESS_VAULT_ROOT →
    激活账号的 profile；找不到目录时返回明确 error，而不是空上下文。
    """
    from server.vault.context import build_injection, vault_context

    project = str(arguments.get("project", "") or "")
    since = str(arguments.get("since", "") or "")
    query = str(arguments.get("query", "") or "")
    raw_top_k = arguments.get("top_k", 8)
    try:
        top_k = int(raw_top_k if raw_top_k is not None else 8)
    except (TypeError, ValueError):
        return {"error": f"top_k 必须是整数：{raw_top_k!r}"}
    budget = arguments.get("budget_chars")
    try:
        budget_chars = int(budget) if budget not in (None, "") else 0
    except (TypeError, ValueError):
        return {"error": f"budget_chars 必须是整数：{budget!r}"}

    try:
        if budget_chars > 0:
            text = build_injection(
                root=None,
                project=project,
                since=since,
                query=query,
                top_k=top_k,
                budget_chars=budget_chars,
            )
            return {"result": {"markdown": text, "chars": len(text)}}
        payload = vault_context(
            root=None,
            project=project,
            since=since,
            query=query,
            top_k=top_k,
        )
    except Exception as exc:  # noqa: BLE001 - 离线读取失败要返回可读原因
        return {"error": str(exc)}
    return {"result": payload}


def execute_tool(
    bridge: Any,
    tool_name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    """执行工具调用。

    Args:
        bridge: TransportBridge 实例（提供 ask_peer / list_peers /
            share_asset / search_team_assets / resume_conversation 方法）。
        tool_name: 工具名称。
        arguments: 工具参数。

    Returns:
        dict 含 result 或 error：
        - 成功：{"result": <工具返回值>}
        - 未知工具：{"error": "unknown tool: <name>"}
        - 入参校验失败：{"error": "<校验错误信息>"}
        - 执行异常：{"error": "<异常信息>"}
    """
    try:
        if tool_name == "get_context":
            return _execute_get_context(arguments)
        if tool_name == "ask_peer":
            peer_id = str(arguments.get("peer_id", ""))
            tag = str(arguments.get("tag", ""))
            question = str(arguments.get("question", ""))
            in_reply_to = str(arguments.get("in_reply_to", ""))
            # peer_id 与 tag 二选一
            if not peer_id and not tag:
                return {"error": "必须提供 peer_id 或 tag"}
            result = bridge.ask_peer(
                peer_id,
                question,
                tag=tag,
                in_reply_to=in_reply_to,
            )
            return {"result": result}
        if tool_name == "list_peers":
            result = bridge.list_peers()
            return {"result": result}
        if tool_name == "share_asset":
            asset_id = str(arguments.get("asset_id", ""))
            to_peer_id = str(arguments.get("to_peer_id", ""))
            content = arguments.get("content")
            result = bridge.share_asset(asset_id, to_peer_id, content=content)
            return {"result": result}
        if tool_name == "search_team_assets":
            query = str(arguments.get("query", ""))
            limit = int(arguments.get("limit", 10))
            result = bridge.search_team_assets(query, limit=limit)
            return {"result": result}
        if tool_name == "resume_conversation":
            peer_id = str(arguments.get("peer_id", ""))
            if not peer_id:
                return {"error": "必须提供 peer_id"}
            result = bridge.resume_conversation(peer_id)
            return {"result": result}
        return {"error": f"unknown tool: {tool_name}"}
    except Exception as exc:  # noqa: BLE001 — 工具执行异常捕获，返回 error
        return {"error": str(exc)}


__all__ = [
    "TOOL_DEFINITIONS",
    "execute_tool",
]
