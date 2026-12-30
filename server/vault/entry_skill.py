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
description: TeamHarness 个人金库开工入口：给出实时金库路径，引导先读金库 AGENTS.md 并按需安装金库 Skill；不承载任何项目规则。
---

# TeamHarness 个人金库入口

- 实时金库路径：`{vault}`
- 金库入口文档：`{vault / "AGENTS.md"}`

## 开工顺序

1. 先读上面的 `AGENTS.md`，按其中的进入顺序执行。
2. 需要记录或升维时，从 `{vault / "harness" / "skills"}` 安装/加载 `vault-recording` 与 `vault-curation`；它们只服务金库资产。
3. 进入具体项目时，用 `harness context --cwd <项目目录>` 或读 `{vault / "projects"}` 下对应项目的 `project.yaml` 与 `docs/`。
4. 工具不可用时可退回 CLI `harness ...`，再不行直接读写上方金库 Markdown 源文件。

## 边界（必须遵守）

- 本 Skill 只指向 TeamHarness 个人金库；这里不存项目规则，不得把金库的同步/请求分支/服务端审查流程套到业务代码仓库。
- 金库路径以本文件为准；路径变化时由 TH 重新生成，不要手工改成旧路径。
"""


def candidate_skill_dirs() -> list[Path]:
    """探测本机可写的全局技能目录：只返回父目录已存在的候选，外加环境变量显式目录。"""
    candidates: list[Path] = []
    override = os.environ.get(ENV_SKILL_DIRS, "").strip()
    if override:
        for raw in override.split(os.pathsep):
            value = raw.strip()
            if value:
                candidates.append(Path(value).expanduser())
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