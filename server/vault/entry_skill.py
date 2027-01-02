"""全局开工入口 Skill：让开发模型在新会话里知道去哪个实时金库读说明书。

职责：生成并写入 `<技能目录>/teamharness-entry/SKILL.md`，正文只带金库实时路径、
进入顺序与边界；不写任何项目规则，不改业务仓库。
不负责：安装金库内业务 Skill（由金库 AGENTS.md 与 skill install 完成）。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote

from server.coding_adapters.fingerprints import SOFTWARE_FINGERPRINTS, resolve_path

ENTRY_SKILL_NAME = "teamharness-entry"
ENV_SKILL_DIRS = "HARNESS_GLOBAL_SKILL_DIRS"


def render_entry_skill(root: Path | str) -> str:
    """生成入口 Skill 正文：只含实时金库路径、入口文档位置与硬边界。"""
    vault = Path(root).expanduser().resolve()
    return f"""---
name: {ENTRY_SKILL_NAME}
version: 2
description: TeamHarness 个人金库开工入口：给出实时金库路径，引导先读金库 AGENTS.md 并按需安装金库 Skill；不承载任何项目规则。
---

# TeamHarness 个人金库入口

- 实时金库路径：`{vault}`
- 金库入口文档：`{vault / "AGENTS.md"}`

## 开工顺序

1. 先读上面的 `AGENTS.md`，按其中的进入顺序执行。
2. 开工先读上下文注入里的“待处理失败”区块，或用 CLI `harness error list` 查看失败收件箱；按 `next_actions` 修复后由软件/CLI `harness error resolve` 关闭。单点错误已持久化，不要因此停止其他任务。
3. 先读 `{vault / "harness" / "skills" / "README.md"}`（技能目录、MCP 接入、默认不推送边界）；需要记录或升维时，安装/加载 `{vault / "harness" / "skills"}` 下的目录式 Skill `vault-recording`（`vault-recording/SKILL.md`）与 `vault-curation`（`vault-curation/SKILL.md`），细则按需读同目录 `references/`；它们只服务金库资产。安装、升级前先执行 `harness skill versions`（或读上下文“技能版本提醒”），核对金库与各工具副本的 `version`/`revision` 及重复副本，状态 `local_modified`/`conflict` 时先合并，不要用旧副本整份覆盖；升级用 `harness skill install <name> --target <技能目录>`，脚本会拒绝覆盖本地修改和降级。
4. 进入具体项目时，用 `harness context --cwd <项目目录>` 或读 `{vault / "projects"}` 下对应项目的 `project.yaml` 与 `docs/`。
5. 在开发软件里修改、新增或修复已安装 skill 后，**必须递增技能 frontmatter 的 `version` 并立即记录原因与触发场景**：优先调用 MCP `skill_record_change`，或 CLI `harness skill note <name> --reason <原因> --scenario <场景>`；都不可用时在技能安装目录写隐藏便签 `.harness-change.json`（含 `reason`/`scenario`/`source_tool`）。客户端同步前自动读取便签并校验基准版本，不匹配会拒绝覆盖并记为 `skill_version_mismatch` 失败；不要让用户手动填写；缺便签项只记失败不阻断其他技能。
6. 分工：MCP 只用于需要语义判断的动作（`get_context`、`memory_*`、`asset_add`、`rule_*`、`skill_record_change`、`change_record` 及团队协作工具）。技能列表/安装/回传、项目初始化/接入、同步/状态、失败收件箱查询与关闭等固定流程由软件后台和 CLI（`harness skill/project/sync/status/error ...`）自动处理；MCP 未配置时按 `harness mcp print` 检查，并提示用户用 `harness mcp setup --software <trae|claude_code|cursor|windsurf>` 配置后重启开发软件；工具不可用时直接读写上方金库 Markdown 源文件，禁止假装调用 MCP/CLI。

## 边界（必须遵守）

- **默认只写本机金库：模型不得自行执行 `git push`、`harness sync`、`harness service run` 或其它远端写入命令。** 只有用户在当轮明确要求同步时才允许 `harness sync`，且只进入请求分支 `requests/<device_id>`（或配置的 Fork 分支），绝不直接推/合并 `main`；写完本机后提示用户“需要时请同步”。
- 本 Skill 只指向 TeamHarness 个人金库；这里不存项目规则，不得把金库的同步/请求分支/服务端审查流程套到业务代码仓库。
- 金库路径以本文件为准；路径变化时由 TH 重新生成，不要手工改成旧路径。
"""


def candidate_skill_dirs() -> list[Path]:
    """探测本机可写的全局技能目录：显式环境变量覆盖自动探测，只返回父目录已存在的候选。"""
    candidates: list[Path] = []
    override = os.environ.get(ENV_SKILL_DIRS, "").strip()
    if override:
        candidates = [
            Path(raw.strip()).expanduser()
            for raw in override.split(os.pathsep)
            if raw.strip()
        ]
    else:
        for fingerprint in SOFTWARE_FINGERPRINTS.values():
            memory = fingerprint.get("memory")
            if not memory:
                continue
            skill_dir = resolve_path(str(memory)).parent / "skills"
            if skill_dir.parent.is_dir():
                candidates.append(skill_dir)
    unique: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        key = str(path.resolve()) if path.exists() else str(path)
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def write_entry_skill(
    root: Path | str,
    *,
    targets: Iterable[str | Path] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """把入口 Skill 幂等写入各全局技能目录，返回逐目录动作。"""
    vault = Path(root).expanduser().resolve()
    if not vault.is_dir():
        raise FileNotFoundError(f"金库目录不存在：{vault}")
    content = render_entry_skill(vault)
    chosen = [Path(t).expanduser() for t in targets] if targets is not None else candidate_skill_dirs()
    actions: list[dict[str, str]] = []
    written = 0
    for target in chosen:
        dest = target / ENTRY_SKILL_NAME / "SKILL.md"
        previous = dest.read_text(encoding="utf-8") if dest.is_file() else ""
        if previous == content:
            action = "skipped"
        else:
            action = "written" if previous else "created"
            if not dry_run:
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_suffix(".md.tmp")
                tmp.write_text(content, encoding="utf-8")
                tmp.replace(dest)
            written += 1
        actions.append({
            "target": str(dest),
            "action": action,
            "vault_link": f"file:///{quote(str(vault).replace(chr(92), '/'))}",
        })
    return {
        "ok": True,
        "name": ENTRY_SKILL_NAME,
        "vault_root": str(vault),
        "written": written,
        "actions": actions,
    }


__all__ = [
    "ENTRY_SKILL_NAME",
    "ENV_SKILL_DIRS",
    "candidate_skill_dirs",
    "render_entry_skill",
    "write_entry_skill",
]