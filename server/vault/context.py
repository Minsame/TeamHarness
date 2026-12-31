"""上下文装配：给 MCP `get_context`、CLI `context` / `inject` 共用的离线读取层。

设计取向（与第 5 节前提一致）：**注入只读本机磁盘**。
这里不访问网络、不调模型、不写仓库，只把 MEMORY.md、续接简报与统一资产索引
（个人档案与规则同级：共用分类 / 标签 / 别名 / 关联，按分类分组合并展示）
拼成一份可读文本；结果由本机当前文件唯一决定，断网可注入。

产出的两种形态：
- `vault_context`：完整的上下文载荷（给 MCP 与 CLI context 用，含 markdown）
- `build_injection`：受字数预算约束的每轮注入文本（给 DSH 每轮注入 / 钩子命令用）
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from server.vault import failures, skill_versions
from server.vault.layout import vault_summary
from server.vault.resume import (
    DEFAULT_TOP_K,
    ResumeBrief,
    build_resume,
    group_refs,
    identity_excerpt,
    ordered_refs,
    render_index_line,
    render_resume,
)

# 载荷版本号：字段结构变了就加一，方便调用方判断兼容性
CONTEXT_VERSION = "vault-context-v2"

# 注入文本的默认字符预算：常驻上下文必须短，超长会挤占模型可用窗口
DEFAULT_INJECTION_BUDGET = 4000

# 每轮注入里本体背景的上限（完整内容在 context 里）
_INJECTION_IDENTITY_CHARS = 800

# 每轮注入默认带多少条规则类资产（个人档案单独计数）
DEFAULT_INJECTION_TOP_K = 40

# 注入产物在本机缓存目录下的相对位置（.harness-cache/ 已在 .gitignore）
INJECTION_CACHE_RELPATH = ".harness-cache/injection.md"

# 覆盖 vault 路径的环境变量（MCP 进程被 DSH 拉起时不知道 profile，靠它显式指定）
ENV_VAULT_ROOT = "HARNESS_VAULT_ROOT"

_INJECTION_HEADER = (
    "<!-- 由 harness inject 生成，只读本机金库；需要正文时按索引路径读取 -->"
)


class VaultNotFoundError(RuntimeError):
    """找不到可用的本地 vault（未登录 / 目录不存在）。"""


def resolve_vault_root(root: Path | str | None = None) -> Path:
    """定位当前账号的 vault 目录。

    优先级：显式参数 → 环境变量 HARNESS_VAULT_ROOT → 激活账号的 profile。
    找不到目录时抛 VaultNotFoundError，由调用方转成可读报错。
    """
    if root:
        base = Path(root)
        if base.is_dir():
            return base
        raise VaultNotFoundError(f"vault 目录不存在：{base}")

    override = os.environ.get(ENV_VAULT_ROOT, "").strip()
    if override:
        base = Path(override).expanduser()
        if base.is_dir():
            return base
        raise VaultNotFoundError(f"HARNESS_VAULT_ROOT 指向的目录不存在：{base}")

    from server.vault.bootstrap import default_local_root
    from server.vault.profile import get_active_account, load_profile

    account = get_active_account()
    if not account:
        raise VaultNotFoundError("尚未登录任何账号，且未设置 HARNESS_VAULT_ROOT")
    profile = load_profile(account)
    if profile is None:
        raise VaultNotFoundError(f"账号 {account} 没有 profile 记录")
    base = Path(profile.local_root) if profile.local_root else default_local_root(account)
    if not base.is_dir():
        raise VaultNotFoundError(f"vault 目录不存在：{base}（请先 bootstrap）")
    return base


def _select_project(projects: list[str], requested: str, *, root: Path | str | None = None,
                    cwd: str = "") -> tuple[str, str]:
    """定下本次续接用哪个项目，返回 (项目名, 来源)。

    来源：explicit 显式指定 / cwd 按本地代码仓绑定匹配 / auto 只有一个项目时自动选中 / none。
    """
    if requested:
        return requested, "explicit"
    if cwd and root is not None:
        from server.vault.projects import find_project_by_repo

        matched = find_project_by_repo(root, cwd)
        if matched:
            return matched, "cwd"
    if len(projects) == 1:
        return projects[0], "auto"
    return "", "none"


def vault_context(
    root: Path | str | None = None,
    *,
    project: str = "",
    since: str = "",
    query: str = "",
    top_k: int = DEFAULT_TOP_K,
    surface_source: str = "",
    cwd: str = "",
) -> dict[str, Any]:
    """装配完整上下文载荷（离线）。

    Returns:
        dict，字段见 CONTEXT_VERSION；其中 markdown 可直接给模型阅读。
    """
    base = resolve_vault_root(root)
    summary = vault_summary(base)
    projects: list[str] = list(summary.get("projects") or [])
    selected, source = _select_project(projects, project.strip(), root=base, cwd=cwd)

    if selected:
        resume_brief = build_resume(
            base,
            project=selected,
            since=since,
            query=query,
            top_k=top_k,
        )
    else:
        # 多项目且未指定：仍给出一份不限项目的规则索引（决策 / TODO 无法归属）
        resume_brief = build_resume(base, since=since, query=query, top_k=top_k)

    rule_index = [ref.to_dict() for ref in resume_brief.rules]
    memory_index = [ref.to_dict() for ref in resume_brief.memories]
    # 统一索引：个人档案与规则同级，按分类分组合并（同组内个人档案在前）
    unified_index = [
        {"category": name, "items": [ref.to_dict() for ref in items]}
        for name, items in group_refs([*resume_brief.memories, *resume_brief.rules])
    ]
    failure_summary = failures.open_summary(base, limit=10)
    version_summary = skill_versions.version_summary(skill_versions.load_version_cache(base))
    payload: dict[str, Any] = {
        "version": CONTEXT_VERSION,
        "vault_root": str(base),
        "project": selected,
        "project_source": source,
        "projects": projects,
        "identity_excerpt": identity_excerpt(base),
        "resume": resume_brief.to_dict(),
        "rule_index": rule_index,
        "memory_index": memory_index,
        "index": unified_index,
        "failures": failure_summary,
        "skill_versions": version_summary,
        "counts": {
            "projects": len(projects),
            "rules": summary.get("rules_total", 0),
            "gotchas": summary.get("gotchas_total", 0),
            "scenarios": summary.get("scenario_total", 0),
            "memories": int((summary.get("harness") or {}).get("memory", 0)),
            "harness_total": summary.get("harness_total", 0),
            "open_failures": int(failure_summary["total"]),
            "skill_version_issues": len(version_summary.get("skills") or []),
        },
    }
    payload["markdown"] = render_context(payload, resume_brief=resume_brief)
    if surface_source:
        from server.vault import rule_events

        surfaced_ids = [
            str(item.get("qualified_id") or item.get("asset_id") or "")
            for group in unified_index
            for item in group.get("items") or []
        ]
        rule_events.record_surfaced(
            base,
            surfaced_ids,
            project=selected,
            source=surface_source,
        )
    return payload


def render_context(payload: dict[str, Any], *, resume_brief: ResumeBrief | None = None) -> str:
    """把载荷渲染成 Markdown 全文（CLI context 与 MCP 的文本结果）。

    顺序：本体背景 → 续接简报（仅决策 / 待办，不重复资产）→ 统一资产索引。
    统一索引里个人档案与规则同级，按分类分组：AI 既能按分类找到规则，
    也能在同组规则旁看到对应的个人信息。
    """
    lines: list[str] = ["# 上下文（TeamHarness 个人金库）", ""]
    lines.append(f"- 仓库：{payload.get('vault_root', '')}")
    projects = payload.get("projects") or []
    lines.append(f"- 项目：{'、'.join(projects) if projects else '（暂无）'}")
    counts = payload.get("counts") or {}
    lines.append(
        f"- 资产：规则 {counts.get('rules', 0)}，踩坑 {counts.get('gotchas', 0)}，"
        f"场景 {counts.get('scenarios', 0)}，个人档案 {counts.get('memories', 0)}"
    )
    selected = payload.get("project") or ""
    if selected:
        lines.append(f"- 当前续接项目：{selected}")
    lines.append("")

    failure_summary = payload.get("failures") or {}
    failure_items = failure_summary.get("items") or []
    if failure_items:
        lines.extend(["## 待处理失败（失败收件箱；修完请 resolve 对应编号）", ""])
        lines.append(f"- 未解决共 {failure_summary.get('total', len(failure_items))} 条，优先处理以下记录：")
        lines.extend(failures.render_lines(failure_items, limit=10))
        lines.append("")

    version_lines = skill_versions.render_version_lines(payload.get("skill_versions") or {})
    if version_lines:
        lines.extend([
            "## 技能版本提醒（工具侧副本与金库不一致或有重复；改技能前先核对，见 harness skill versions）",
            "",
        ])
        lines.extend(version_lines)
        lines.append("")

    identity = (payload.get("identity_excerpt") or "").strip()
    lines.extend(["## 本体背景（来自 MEMORY.md）", ""])
    lines.append(identity if identity else "（MEMORY.md 尚未填写）")
    lines.append("")

    if resume_brief is not None:
        # 资产统一放到下面的「资产索引」，续接简报里不再重复列一份
        lines.append(
            render_resume(resume_brief, heading_level=2, show_assets=False).rstrip()
        )
        lines.append("")

    groups = payload.get("index") or []
    lines.extend(["## 资产索引（规则与个人档案同级，按分类；需要正文时按路径读取）", ""])
    if groups:
        for group in groups:
            lines.append(f"### {group.get('category', '')}")
            for item in group.get("items") or []:
                lines.append(render_index_line(item, show_group=False))
            lines.append("")
    else:
        lines.append("- （暂无资产）")
    return "\n".join(lines).rstrip() + "\n"


def build_injection(
    root: Path | str | None = None,
    *,
    project: str = "",
    since: str = "",
    query: str = "",
    top_k: int = DEFAULT_INJECTION_TOP_K,
    budget_chars: int = DEFAULT_INJECTION_BUDGET,
    surface_source: str = "",
    cwd: str = "",
) -> str:
    """生成每轮注入文本（离线、确定性、受字数预算约束）。

    顺序就是优先级：本体背景 → 当前项目续接（决策 / TODO）→ 统一资产索引
    （个人档案与规则同级，个人分类组排在自定义分类与默认规则组之前，
    每条带类型、标签、别名与关联）。超预算时从索引尾部裁剪并注明省略条数，
    保证前面几块永远完整，个人档案优先保留。
    """
    base = resolve_vault_root(root)
    budget = max(int(budget_chars), 200)

    projects: list[str] = list(vault_summary(base).get("projects") or [])
    selected, _source = _select_project(projects, project.strip(), root=base, cwd=cwd)

    # 规则索引：指定项目时取「本项目 + 顶层」，否则全部
    index_query = query
    if not index_query and selected:
        index_query = selected
    brief = build_resume(base, project=selected, since=since, query=index_query, top_k=top_k)
    identity = identity_excerpt(base, max_chars=_INJECTION_IDENTITY_CHARS)

    kept: list[str] = []
    used = 0

    def add(block: str) -> bool:
        """按预算追加一段；放不下返回 False。"""
        nonlocal used
        cost = len(block) + 1
        if used + cost > budget:
            return False
        kept.append(block)
        used += cost
        return True

    header = "# TeamHarness 上下文（本地金库，离线）"
    add(header)
    failure_summary = failures.open_summary(base, limit=5)
    if failure_summary["items"]:
        add("## 待处理失败（先读并修复；修完 resolve 对应编号）")
        for line in failures.render_lines(failure_summary["items"], limit=5):
            add(line)
        if failure_summary["total"] > len(failure_summary["items"]):
            kept.append(
                f"- （其余 {failure_summary['total'] - len(failure_summary['items'])} 条失败省略，"
                "用 harness error list 查看）"
            )
    version_lines = skill_versions.render_version_lines(
        skill_versions.version_summary(skill_versions.load_version_cache(base)), limit=5
    )
    if version_lines:
        add("## 技能版本提醒（改技能前先核对版本，避免覆盖旧副本）")
        for line in version_lines:
            add(line)
    if identity:
        add("## 本体背景")
        for line in identity.splitlines():
            add(line.strip())
    if selected:
        add(f"## 当前项目：{selected}")
        add("最近决策：")
        if brief.decisions:
            for item in brief.decisions[:5]:
                add(f"- {item.date + ' ' if item.date else ''}{item.text}")
        else:
            add("- （暂无）")
        add("未完成 TODO：")
        if brief.open_todos:
            for todo in brief.open_todos[:5]:
                add(f"- [ ] {todo.date + ' ' if todo.date else ''}{todo.text}")
        else:
            add("- （暂无）")

    index_refs = ordered_refs([*brief.memories, *brief.rules])
    index_lines: list[tuple[str, str]] = [
        (render_index_line(ref.to_dict(), show_group=True), ref.qualified_id)
        for ref in index_refs
    ]
    surfaced_ids: list[str] = []
    if index_lines:
        if add("## 资产索引（规则与个人档案同级，按分类；需要正文时按路径读取）"):
            shown = 0
            for line, ref_id in index_lines:
                if not add(line):
                    break
                surfaced_ids.append(ref_id)
                shown += 1
            remaining = len(index_lines) - shown
            if remaining > 0:
                # 省略说明不占预算：被截断了必须让人看见，否则以为索引就这么多
                kept.append(f"- （其余 {remaining} 条索引因预算省略，可用 harness context 查看全量）")
        else:
            kept.append(f"- （其余 {len(index_lines)} 条索引因预算省略，可用 harness context 查看全量）")
    else:
        add("## 资产索引（规则与个人档案同级，按分类）")
        add("- （暂无资产）")
    if surface_source and surfaced_ids:
        from server.vault import rule_events

        rule_events.record_surfaced(
            base,
            surfaced_ids,
            project=selected,
            source=surface_source,
        )
    return "\n".join(kept).rstrip() + "\n"


def write_injection(
    root: Path | str | None = None,
    *,
    project: str = "",
    since: str = "",
    query: str = "",
    top_k: int = DEFAULT_INJECTION_TOP_K,
    budget_chars: int = DEFAULT_INJECTION_BUDGET,
    surface_source: str = "",
    cwd: str = "",
) -> Path:
    """把注入文本写到 `<vault>/.harness-cache/injection.md` 并返回路径。

    落盘的意义：不接命令钩子的客户端（例如只支持文件注入的 DSH 配置）
    也能每轮读到同一份本地内容，断网可用。
    """
    base = resolve_vault_root(root)
    text = build_injection(
        base,
        project=project,
        since=since,
        query=query,
        top_k=top_k,
        budget_chars=budget_chars,
        surface_source=surface_source,
        cwd=cwd,
    )
    target = base / INJECTION_CACHE_RELPATH
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".md.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(_INJECTION_HEADER + "\n" + text)
    tmp.replace(target)
    return target


__all__ = [
    "CONTEXT_VERSION",
    "DEFAULT_INJECTION_BUDGET",
    "DEFAULT_INJECTION_TOP_K",
    "ENV_VAULT_ROOT",
    "INJECTION_CACHE_RELPATH",
    "VaultNotFoundError",
    "build_injection",
    "render_context",
    "resolve_vault_root",
    "vault_context",
    "write_injection",
]