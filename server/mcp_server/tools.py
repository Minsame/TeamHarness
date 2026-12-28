"""MCP 工具注册。

11 个工具：
- ask_peer：向 peer AI 提问（按 peer_id 或 tag 路由）
- search_team_assets：搜索团队资产
- list_peers：列出已知 peer
- share_asset：资产定向共享
- resume_conversation：恢复暂停的对话
- get_context：读取本机个人金库的上下文（离线，不访问网络）
- memory_search / memory_entity / memory_timeline / memory_remember / memory_profile：
  本机记忆图谱的检索、关系网、时间线、短期观察写入与个人画像（离线，不访问网络）

前 5 个走 TransportBridge（团队链路，默认关闭）；本机 vault / 记忆图谱工具
只读写本机侧车，不依赖 bridge，因此断网也能用。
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
            "需要按主题查记忆、实体关系网、时间线或写短期观察时，分别调用 "
            "memory_search / memory_entity / memory_timeline / memory_remember / memory_profile。"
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
        "name": "memory_search",
        "description": (
            "离线检索本机个人记忆图谱（SQLite 侧车，可重建）。"
            "对当前有效的个人档案 / 规则 / 踩坑 / 场景 / 概念做 BM25 检索，"
            "并沿 related / supersedes / applies_to / tagged_with 与夜间推断关系做 1~2 跳扩展。"
            "支持按类型、项目、适用范围、日期快照过滤，返回摘要、状态、置信度、证据与文件路径；"
            "需要正文时按 rel_path 读取本机文件。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索词（可省略以列出当前有效节点）"},
                "kinds": {
                    "type": "string",
                    "description": "限定类型，逗号分隔：memory,rule,gotcha,scenario,concept（可选）",
                },
                "project": {"type": "string", "description": "项目名（包含全局资产，可选）"},
                "entity": {"type": "string", "description": "实体名 / 别名 / 资产 ID，作为检索起点（可选）"},
                "scope": {"type": "string", "description": "适用范围，如 coding / communication（可选）"},
                "as_of": {"type": "string", "description": "日期快照 YYYY-MM-DD（可选）"},
                "limit": {"type": "integer", "description": "返回条数上限", "default": 10},
                "depth": {"type": "integer", "description": "图扩展跳数（0~2）", "default": 1},
                "include_inactive": {
                    "type": "boolean",
                    "description": "是否包含已失效 / 未来生效节点",
                    "default": False,
                },
            },
        },
    },
    {
        "name": "memory_entity",
        "description": (
            "离线查一个实体（人名、项目、术语、规则、概念等）的节点信息与关系网。"
            "按 ID / 资产 ID / 标题 / 别名匹配，返回节点、状态、置信度、证据和相邻关系边；"
            "适合回答“这个人/项目/概念是什么、和哪些规则/偏好相关”。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "实体名 / 别名 / 资产 ID"},
                "as_of": {"type": "string", "description": "日期快照 YYYY-MM-DD（可选）"},
                "depth": {"type": "integer", "description": "关系扩展跳数", "default": 1},
                "limit": {"type": "integer", "description": "返回节点上限", "default": 20},
                "include_inactive": {"type": "boolean", "description": "是否包含已失效节点", "default": False},
            },
            "required": ["name"],
        },
    },
    {
        "name": "memory_timeline",
        "description": (
            "离线查看一个实体的记忆时间线：节点有效期、关系边（含推断关系与证据）、"
            "以及引用该实体的短期观察。适合追溯偏好/事实的来源与变更历史。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "entity": {"type": "string", "description": "实体名 / 别名 / 资产 ID"},
                "limit": {"type": "integer", "description": "返回事件上限", "default": 50},
            },
            "required": ["entity"],
        },
    },
    {
        "name": "memory_remember",
        "description": (
            "离线写入一条短期观察（只进本机 .harness-cache/memory.sqlite3，不写 Git）。"
            "用于对话中实时记录候选偏好、个人信息、术语或踩坑线索，等夜间整理再做去重、"
            "置信度判定与画像推演；不要用它直接写长期规则。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "观察内容（一句可独立理解的事实或线索）"},
                "category": {
                    "type": "string",
                    "description": "分类：preference / profile / context / term / entity",
                    "default": "preference",
                },
                "scope": {"type": "string", "description": "适用范围，逗号分隔（可选）"},
                "evidence": {"type": "string", "description": "证据来源，逗号分隔（可选）"},
                "source": {"type": "string", "description": "来源标记", "default": "model"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "memory_profile",
        "description": (
            "离线查看个人画像：按主题取相关个人档案（偏好 / 个人信息 / 近期关注 / 常用语 / 描述对象），"
            "附带状态、置信度、证据以及相邻规则；适合回答“我在某方面有什么偏好/背景”。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "topic": {"type": "string", "description": "主题 / 实体名（可选，缺省返回全部画像）"},
                "as_of": {"type": "string", "description": "日期快照 YYYY-MM-DD（可选）"},
                "include_candidate": {"type": "boolean", "description": "是否包含候选状态条目", "default": False},
                "limit": {"type": "integer", "description": "返回条数上限", "default": 30},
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


_MEMORY_TOOL_NAMES = (
    "memory_search",
    "memory_entity",
    "memory_timeline",
    "memory_remember",
    "memory_profile",
)


def _int_argument(arguments: dict[str, Any], key: str, default: int) -> int:
    raw = arguments.get(key, default)
    if raw in (None, ""):
        return default
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{key} 必须是整数：{raw!r}") from exc


def _execute_memory_tool(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """离线记忆图谱工具：只读写本机 vault 与 .harness-cache 侧车。"""
    from server.vault import memory, memory_graph
    from server.vault.asset_meta import string_list
    from server.vault.context import resolve_vault_root

    try:
        root = resolve_vault_root(None)
    except Exception as exc:  # noqa: BLE001 - 找不到本机 vault 时给出明确原因
        return {"error": str(exc)}

    try:
        if tool_name == "memory_search":
            query = str(arguments.get("query", "") or "")
            kinds = arguments.get("kinds")
            if isinstance(kinds, list):
                kinds = ",".join(str(item) for item in kinds)
            scope = arguments.get("scope")
            if isinstance(scope, list):
                scope = ",".join(str(item) for item in scope)
            payload = memory_graph.search_memory(
                root,
                query,
                kinds=str(kinds) if kinds else None,
                project=str(arguments.get("project", "") or ""),
                entity=str(arguments.get("entity", "") or ""),
                scope=str(scope or ""),
                as_of=str(arguments.get("as_of", "") or ""),
                include_inactive=bool(arguments.get("include_inactive", False)),
                limit=_int_argument(arguments, "limit", 10),
                depth=_int_argument(arguments, "depth", 1),
            )
            return {"result": payload}
        if tool_name == "memory_entity":
            name = str(arguments.get("name", "") or "").strip()
            if not name:
                return {"error": "必须提供 name"}
            payload = memory_graph.entity_lookup(
                root,
                name,
                as_of=str(arguments.get("as_of", "") or ""),
                include_inactive=bool(arguments.get("include_inactive", False)),
                depth=_int_argument(arguments, "depth", 1),
                limit=_int_argument(arguments, "limit", 20),
            )
            return {"result": payload}
        if tool_name == "memory_timeline":
            entity = str(
                arguments.get("entity", "")
                or arguments.get("name", "")
                or ""
            ).strip()
            if not entity:
                return {"error": "必须提供 entity"}
            payload = memory_graph.timeline(
                root,
                entity,
                limit=_int_argument(arguments, "limit", 50),
            )
            return {"result": payload}
        if tool_name == "memory_remember":
            text = str(arguments.get("text", "") or "").strip()
            if not text:
                return {"error": "必须提供 text"}
            try:
                category = memory.normalize_category(
                    str(arguments.get("category", "") or memory.CATEGORY_PREFERENCE)
                )
            except memory.MemoryError as exc:
                return {"error": str(exc)}
            observation = memory_graph.add_observation(
                root,
                text,
                category=category,
                scope=string_list(arguments.get("scope")),
                source=str(arguments.get("source", "") or "model"),
                evidence=string_list(arguments.get("evidence")),
            )
            return {"result": observation}
        if tool_name == "memory_profile":
            payload = memory_graph.profile_view(
                root,
                str(arguments.get("topic", "") or ""),
                as_of=str(arguments.get("as_of", "") or ""),
                include_candidate=bool(arguments.get("include_candidate", False)),
                limit=_int_argument(arguments, "limit", 30),
            )
            return {"result": payload}
    except Exception as exc:  # noqa: BLE001 - 工具异常统一转成可读 error
        return {"error": str(exc)}
    return {"error": f"unknown tool: {tool_name}"}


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
        if tool_name in _MEMORY_TOOL_NAMES:
            return _execute_memory_tool(tool_name, arguments)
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
