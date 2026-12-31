"""MCP 工具注册。

共 17 个工具：
- ask_peer / list_peers / share_asset / search_team_assets / resume_conversation：团队协作（走 bridge）
- get_context：读取本机个人金库上下文（离线）
- memory_search / memory_entity / memory_timeline / memory_remember / memory_profile：
  本机记忆图谱检索、关系网、时间线、短期观察写入与个人画像（离线）
- asset_add / rule_feedback / rule_audit / rule_submit：
  正式写入资产、使用效果反馈、健康度审计、开发端预升维提交
- skill_record_change：模型修改工具侧技能后写隐藏便签，客户端回传时自动读取
- change_record：模型语义记录资产变更原因与场景（定义在 model_tools.py）
- 其它固定流程（技能列表/安装/回传、项目初始化/接入、同步/状态、失败收件箱查询与关闭）
  由软件和 CLI 自动处理，不再暴露为 MCP 工具。
"""

from __future__ import annotations

from typing import Any

from server.mcp_server.model_tools import MODEL_TOOL_DEFINITIONS, MODEL_TOOL_NAMES, execute_model_tool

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
        "name": "asset_add",
        "description": (
            "正式写入一条本机个人金库资产（规则 rule / 踩坑 gotcha / 场景 scenario / 个人档案 memory）。"
            "自动分配 ID、校验 frontmatter、按目录去重并刷新记忆图谱；踩坑必须提供已存在的场景编号 scenario。"
            "写长期规则 / 踩坑 / 场景前先用 memory_search 查重，不确定的信息先用 memory_remember 记短期观察。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["rule", "gotcha", "scenario", "memory"],
                    "description": "资产类型",
                },
                "body": {"type": "string", "description": "资产正文（可独立理解的陈述 / 复现步骤 / 场景说明）"},
                "project": {"type": "string", "description": "所属项目；项目规则 / 踩坑 / 场景必填，全局规则可省略"},
                "title": {"type": "string", "description": "标题（可选，缺省取正文前 40 字）"},
                "category": {"type": "string", "description": "分类（可选，与个人档案 / 规则共用分类组）"},
                "tags": {"type": "string", "description": "标签，逗号分隔（可选）"},
                "aliases": {"type": "string", "description": "别名 / 常用说法，逗号分隔（可选）"},
                "related": {"type": "string", "description": "关联的其他资产 ID，逗号分隔（可选）"},
                "status": {
                    "type": "string",
                    "enum": ["confirmed", "inferred", "candidate", "deprecated"],
                    "default": "confirmed",
                },
                "confidence": {"type": "number", "description": "置信度 0~1（可选）"},
                "scope": {"type": "string", "description": "适用范围，逗号分隔（可选）"},
                "valid_from": {"type": "string", "description": "生效日期 YYYY-MM-DD（可选）"},
                "valid_to": {"type": "string", "description": "失效日期 YYYY-MM-DD（可选）"},
                "evidence": {"type": "string", "description": "证据来源 ID，逗号分隔（可选）"},
                "evidence_notes": {"type": "string", "description": "证据摘要，逗号分隔（可选）"},
                "supersedes": {"type": "string", "description": "被本条替代的资产 ID，逗号分隔（可选）"},
                "source": {"type": "string", "description": "来源标记", "default": "mcp"},
                "asset_id": {"type": "string", "description": "显式指定资产 ID（可选）"},
                "scenario": {"type": "string", "description": "踩坑对应的场景编号（如 S0001，踩坑必填）"},
                "trigger_context": {"type": "string", "description": "场景触发上下文（可选）"},
                "expected_behavior": {"type": "string", "description": "场景期望行为（可选）"},
                "reason": {"type": "string", "description": "变更原因（与 change_scenario 同时提供时自动写变更记录）"},
                "change_scenario": {"type": "string", "description": "触发场景（与 reason 同时提供时自动写变更记录）"},
                "source_tool": {"type": "string", "description": "来源工具（可选）"},
            },
            "required": ["kind", "body"],
        },
    },
    {
        "name": "rule_feedback",
        "description": (
            "记录规则 / 档案被应用后的效果反馈（applied / success / failed / misleading / "
            "not_applicable / corrected / conflict / trigger_miss / scenario_pass / scenario_fail）。"
            "在遵循或验证某条规则后调用，便于审计孤岛与效果异常；不要写对话原文或密钥。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "asset_id": {"type": "string", "description": "资产 ID（如 R001 或 demo/R001）"},
                "event": {
                    "type": "string",
                    "enum": [
                        "applied",
                        "success",
                        "failed",
                        "misleading",
                        "not_applicable",
                        "corrected",
                        "conflict",
                        "trigger_miss",
                        "scenario_pass",
                        "scenario_fail",
                    ],
                    "description": "反馈事件类型",
                },
                "project": {"type": "string", "description": "项目名（可选）"},
                "task_id": {"type": "string", "description": "任务标识（可选）"},
                "note": {"type": "string", "description": "简短备注（可选，不要写对话原文或密钥）"},
                "source": {"type": "string", "description": "来源标记", "default": "mcp"},
            },
            "required": ["asset_id", "event"],
        },
    },
    {
        "name": "rule_audit",
        "description": (
            "审计本机金库资产健康度：结构孤岛、长期未被参考的使用孤岛、效果异常/被纠正/冲突、"
            "踩坑缺场景、证据只剩 ID 无摘要、重复标题、有效期临近或长期未复核。"
            "只给复核 / 合并 / 归档建议，不自动删除或修改资产。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "description": "只看某类资产，逗号分隔：rule,gotcha,scenario,memory（可选）"},
                "status": {
                    "type": "string",
                    "enum": ["ok", "review", "orphan", "stale"],
                    "description": "只看某个健康状态（可选）",
                },
                "stale_days": {"type": "integer", "description": "有效期临近阈值（天）", "default": 30},
                "review_days": {"type": "integer", "description": "长期未更新阈值（天）", "default": 180},
                "orphan_days": {"type": "integer", "description": "使用孤岛阈值（天）", "default": 30},
            },
        },
    },
    {
        "name": "rule_submit",
        "description": (
            "开发端预升维提交：在开发过程中遇到错误、被用户纠正或踩坑时，"
            "结合项目上下文先做一次贴合项目的升维，再作为候选资产（status=candidate）提交到个人金库。"
            "必须写清升维后的正文、scope 假设（适用项目/模块/语言/场景）与证据摘要；"
            "可在同一轮附带 self_check（同轮自检）与 behavior_test（隔离上下文中两个子 agent 的无提示行为对照证据），"
            "服务端优先采信完整本地证据以减少重复模型调用。"
            "候选只在本机可见，同步后其它设备默认过滤，随后由服务端夜间验收判断泛化性与误导风险："
            "通过晋级 confirmed、越界收紧 scope、驳回标 deprecated。"
            "踩坑需带已有 scenario，或同时提供 trigger_context 与 expected_behavior 自动建场景。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["rule", "gotcha"], "default": "rule"},
                "project": {"type": "string", "description": "所属项目（必填）"},
                "body": {
                    "type": "string",
                    "description": "开发端升维后的正文：保留定位问题所需模块与约束，不写死具体路径/变量名",
                },
                "title": {"type": "string", "description": "标题（可选）"},
                "scope": {
                    "type": "string",
                    "description": "scope 假设，逗号分隔（如 project:demo,python,api）",
                },
                "scope_hypothesis": {
                    "type": "string",
                    "description": "为什么这样定 scope、哪些条件下应扩大或收紧",
                },
                "evidence": {"type": "string", "description": "证据来源 ID，逗号分隔（可选）"},
                "evidence_notes": {
                    "type": "string",
                    "description": "证据摘要，逗号分隔（写清复现现象/报错要点，不写对话原文和密钥）",
                },
                "trigger_context": {
                    "type": "string",
                    "description": "踩坑/场景触发上下文（gotcha 无 scenario 时必填）",
                },
                "expected_behavior": {
                    "type": "string",
                    "description": "踩坑/场景期望行为（gotcha 无 scenario 时必填）",
                },
                "scenario": {"type": "string", "description": "已有场景编号（如 S0001，可省略）"},
                "confidence": {"type": "number", "description": "开发端对升维结论的置信度 0~1（可选）"},
                "self_check": {
                    "type": "object",
                    "description": "开发端同轮自检（不额外调模型）：generalizable / scope_fit / suggested_scope / misleading_risk / confidence / verdict / reason",
                    "properties": {
                        "generalizable": {"type": "boolean"},
                        "scope_fit": {"type": "string", "enum": ["overbroad", "fit", "narrow"]},
                        "suggested_scope": {"type": "array", "items": {"type": "string"}},
                        "misleading_risk": {"type": "string", "enum": ["low", "medium", "high"]},
                        "confidence": {"type": "number"},
                        "verdict": {"type": "string", "enum": ["confirm", "narrow", "reject"]},
                        "reason": {"type": "string"},
                    },
                },
                "behavior_test": {
                    "type": "object",
                    "description": "开发端子 agent 行为对照证据：method / isolation / probes；每个 probe 含 scenario、expected、baseline（无规则）、with_rule（带规则）、verdict（helpful/neutral/misleading）、reason、confidence。提示词不得包含规则原文或期望结论的暗示。",
                    "properties": {
                        "method": {"type": "string", "default": "subagent_contrast"},
                        "isolation": {"type": "string", "default": "clean_context"},
                        "probes": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "scenario": {"type": "string"},
                                    "expected": {"type": "string"},
                                    "baseline": {"type": "string"},
                                    "with_rule": {"type": "string"},
                                    "verdict": {"type": "string", "enum": ["helpful", "neutral", "misleading"]},
                                    "reason": {"type": "string"},
                                    "confidence": {"type": "number"},
                                },
                                "required": ["scenario", "expected", "baseline", "with_rule", "verdict"],
                            },
                        },
                    },
                    "required": ["probes"],
                },
                "trigger_event": {
                    "type": "string",
                    "description": "触发信号：error / failed / misleading / corrected / trigger_miss / gotcha 等",
                    "default": "user_correction",
                },
                "source": {"type": "string", "description": "来源标记", "default": "mcp.rule_submit"},
            },
            "required": ["kind", "project", "body"],
        },
    },
    {
        "name": "skill_record_change",
        "description": (
            "模型在开发软件里修改、新增或修复已安装 skill 后必须调用：记录这次修改的原因和触发场景，"
            "写入工具技能目录的隐藏便签，客户端回传时自动读取。只写本机便签，不改金库。"
            "修改完成后调用；如果同时修改多个技能文件，按技能名分别记录。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "技能名（与工具技能目录下的安装目录名一致）"},
                "reason": {"type": "string", "description": "为什么修改这个 skill（具体改动目的）"},
                "scenario": {"type": "string", "description": "在什么使用场景/错误下触发了这次修改"},
                "source_tool": {"type": "string", "description": "来源工具名（如 trae/claude-code，可选）"},
                "target": {"type": "string", "description": "技能安装目录（可选；缺省用已登记目录）"},
            },
            "required": ["name", "reason", "scenario"],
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


TOOL_DEFINITIONS.extend(MODEL_TOOL_DEFINITIONS)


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
                surface_source="mcp.get_context",
            )
            return {"result": {"markdown": text, "chars": len(text)}}
        payload = vault_context(
            root=None,
            project=project,
            since=since,
            query=query,
            top_k=top_k,
            surface_source="mcp.get_context",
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

_LOCAL_TOOL_NAMES = (
    *_MEMORY_TOOL_NAMES,
    "asset_add",
    "rule_feedback",
    "rule_audit",
    "rule_submit",
    "skill_record_change",
    *MODEL_TOOL_NAMES,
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
    from server.vault import assets, memory, memory_graph, rule_events, rule_health, skills
    from server.vault.asset_meta import string_list
    from server.vault.context import resolve_vault_root

    try:
        root = resolve_vault_root(None)
    except Exception as exc:  # noqa: BLE001 - 找不到本机 vault 时给出明确原因
        return {"error": str(exc)}

    try:
        if tool_name == "skill_record_change":
            name = str(arguments.get("name", "") or "").strip()
            if not name:
                return {"error": "必须提供 name"}
            target = str(arguments.get("target", "") or "").strip()
            payload = skills.write_skill_note(
                root,
                name,
                reason=str(arguments.get("reason", "") or ""),
                scenario=str(arguments.get("scenario", "") or ""),
                source_tool=str(arguments.get("source_tool", "") or ""),
                targets=[target] if target else None,
            )
            return {"result": payload}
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
            rule_events.record_surfaced(
                root,
                [
                    str(item.get("id") or "")
                    for item in payload.get("hits") or []
                    if str(item.get("kind") or "") in rule_events.ASSET_EVENT_KINDS
                ],
                project=str(arguments.get("project", "") or ""),
                source="mcp.memory_search",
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
        if tool_name == "asset_add":
            kind = str(arguments.get("kind", "") or "").strip().lower()
            body = str(arguments.get("body", "") or "").strip()
            if not kind:
                return {"error": "必须提供 kind"}
            if not body:
                return {"error": "必须提供 body"}
            payload = assets.add_asset(
                root,
                kind,
                body,
                project=str(arguments.get("project", "") or ""),
                title=str(arguments.get("title", "") or ""),
                category=str(arguments.get("category", "") or ""),
                tags=string_list(arguments.get("tags")),
                aliases=string_list(arguments.get("aliases")),
                related=string_list(arguments.get("related")),
                status=str(arguments.get("status", "") or "confirmed"),
                confidence=arguments.get("confidence"),
                scope=string_list(arguments.get("scope")),
                valid_from=str(arguments.get("valid_from", "") or ""),
                valid_to=str(arguments.get("valid_to", "") or ""),
                evidence=string_list(arguments.get("evidence")),
                evidence_notes=string_list(arguments.get("evidence_notes")),
                supersedes=string_list(arguments.get("supersedes")),
                source=str(arguments.get("source", "") or "mcp"),
                asset_id=str(arguments.get("asset_id", "") or ""),
                scenario=str(arguments.get("scenario", "") or ""),
                trigger_context=str(arguments.get("trigger_context", "") or ""),
                expected_behavior=str(arguments.get("expected_behavior", "") or ""),
                change_reason=str(arguments.get("reason", "") or ""),
                change_scenario=str(arguments.get("change_scenario", "") or ""),
                source_tool=str(arguments.get("source_tool", "") or ""),
            )
            return {"result": payload}
        if tool_name == "rule_feedback":
            asset_id = str(arguments.get("asset_id", "") or "").strip()
            event = str(arguments.get("event", "") or "").strip().lower()
            if not asset_id:
                return {"error": "必须提供 asset_id"}
            if event not in rule_events.FEEDBACK_EVENTS:
                return {
                    "error": (
                        f"未知反馈事件：{event!r}，可选：{' / '.join(rule_events.FEEDBACK_EVENTS)}"
                    )
                }
            payload = rule_events.record_event(
                root,
                asset_id,
                event,
                project=str(arguments.get("project", "") or ""),
                task_id=str(arguments.get("task_id", "") or ""),
                note=str(arguments.get("note", "") or ""),
                source=str(arguments.get("source", "") or "mcp"),
            )
            return {"result": payload}
        if tool_name == "rule_audit":
            report = rule_health.audit_vault(
                root,
                stale_days=_int_argument(arguments, "stale_days", 30),
                review_days=_int_argument(arguments, "review_days", 180),
                orphan_days=_int_argument(arguments, "orphan_days", 30),
            )
            items = report.get("assets") or []
            kind_filter = arguments.get("kind")
            if kind_filter:
                wanted = set(string_list(kind_filter))
                items = [item for item in items if item.get("kind") in wanted]
            status_filter = str(arguments.get("status", "") or "").strip()
            if status_filter:
                items = [item for item in items if item.get("health") == status_filter]
            report["assets"] = items
            report["counts"] = {**report.get("counts", {}), "filtered_total": len(items)}
            return {"result": report}
        if tool_name == "rule_submit":
            from server.vault import pipeline

            kind = str(arguments.get("kind", "") or "rule").strip().lower()
            project = str(arguments.get("project", "") or "").strip()
            body = str(arguments.get("body", "") or "").strip()
            if not project:
                return {"error": "必须提供 project"}
            if not body:
                return {"error": "必须提供 body"}
            trigger_event = str(arguments.get("trigger_event", "") or "user_correction")
            ctx = pipeline.StageContext(root=root, project=project)
            gate = pipeline.run_stage(root, "trigger", ctx=ctx, event=trigger_event)
            if isinstance(gate, dict) and not gate.get("proceed", True):
                return {
                    "result": {
                        "ok": True,
                        "skipped": True,
                        "candidate": None,
                        "gate": gate,
                        "message": gate.get("reason") or "触发环节判定不提交",
                    }
                }
            payload = pipeline.run_stage(
                root,
                "record",
                ctx=ctx,
                action="pre_distill",
                kind=kind,
                project=project,
                body=body,
                title=str(arguments.get("title", "") or ""),
                scope=string_list(arguments.get("scope")),
                scope_hypothesis=str(arguments.get("scope_hypothesis", "") or ""),
                evidence=string_list(arguments.get("evidence")),
                evidence_notes=string_list(arguments.get("evidence_notes")),
                trigger_context=str(arguments.get("trigger_context", "") or ""),
                expected_behavior=str(arguments.get("expected_behavior", "") or ""),
                scenario=str(arguments.get("scenario", "") or ""),
                confidence=arguments.get("confidence"),
                self_check=arguments.get("self_check"),
                behavior_test=arguments.get("behavior_test"),
                source=str(arguments.get("source", "") or "mcp.rule_submit"),
            )
            payload["gate"] = gate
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
        if tool_name in MODEL_TOOL_NAMES:
            return execute_model_tool(tool_name, arguments)
        if tool_name in _LOCAL_TOOL_NAMES:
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
