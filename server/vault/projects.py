"""项目登记与初始化。

职责：在 `projects/<project>/` 下补齐项目目录，并把项目登记进根目录 `INDEX.md`，
让开发软件按约定把项目规则 / 踩坑 / 场景 / 决策写到稳定位置。
不负责：导入旧规则文件、改写已有项目内容、生成全局规则。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from server.vault.layout import INDEX_FILENAME, ensure_project

_PROJECTS_BLOCK_RE = re.compile(r"(?ms)^projects:\s*(?:\[\]|(?:\n[ \t]+-\s+.*)+)")
_COUNTS_PROJECTS_RE = re.compile(r"(?m)^(  projects:\s*)\d+\s*$")
_DECISIONS_TEMPLATE = """# 项目决策记录

> 只记录该项目内已经拍板、后续工作需要知道的决定；跨项目可复用的经验提炼成规则候选。

- （待记录：日期 / 决定 / 原因 / 影响范围）
"""
_TODO_TEMPLATE = """# 项目待办

> 只放该项目当前未完成的动作项；完成后移除，不要堆积历史。

- [ ] （待补充）
"""


class ProjectError(ValueError):
    """项目名或项目登记操作失败。"""


def validate_project_name(project: str) -> str:
    value = str(project or "").strip()
    if not value:
        raise ProjectError("项目名不能为空")
    if value in (".", "..") or any(ch in value for ch in ("/", "\\", ":", "\0")):
        raise ProjectError(f"项目名不合法：{project!r}")
    return value


def _parse_projects(block: str) -> list[str]:
    first, *rest = block.splitlines()
    if first.split(":", 1)[1].strip() == "[]":
        return []
    names: list[str] = []
    for line in rest:
        item = line.strip()
        if not item.startswith("-"):
            continue
        raw = item[1:].strip()
        try:
            value = json.loads(raw) if raw.startswith('"') else raw
        except json.JSONDecodeError:
            value = raw.strip('"')
        name = str(value).strip()
        if name and name not in names:
            names.append(name)
    return names


def _update_index(index_path: Path, project: str) -> dict[str, Any]:
    if not index_path.is_file():
        return {"updated": False, "projects": [], "reason": "INDEX.md 不存在"}
    text = index_path.read_text(encoding="utf-8")
    match = _PROJECTS_BLOCK_RE.search(text)
    if match is None:
        text = text.rstrip() + "\n\nprojects: []\n"
        match = _PROJECTS_BLOCK_RE.search(text)
    assert match is not None
    names = _parse_projects(match.group(0))
    added = project not in names
    if added:
        names.append(project)
    ordered = sorted(names)
    block = "projects: []" if not ordered else "projects:\n" + "\n".join(
        f"  - {json.dumps(name, ensure_ascii=False)}" for name in ordered
    )
    new_text = text[: match.start()] + block + text[match.end() :]
    new_text = _COUNTS_PROJECTS_RE.sub(lambda m: f"{m.group(1)}{len(ordered)}", new_text)
    if new_text != text:
        index_path.write_text(new_text, encoding="utf-8")
    return {"updated": added or bool(ordered), "added": added, "projects": ordered}


def init_project(root: Path | str, project: str) -> dict[str, Any]:
    """补齐项目目录与基础文档，并登记到 INDEX.md；重复调用幂等。"""
    base = Path(root)
    name = validate_project_name(project)
    created_dirs = ensure_project(base, name)
    project_dir = base / "projects" / name
    docs_dir = project_dir / "docs"
    created_files: list[str] = []
    for filename, content in (
        ("decisions.md", _DECISIONS_TEMPLATE),
        ("todo.md", _TODO_TEMPLATE),
    ):
        target = docs_dir / filename
        if not target.exists():
            target.write_text(content, encoding="utf-8")
            created_files.append(str(target.relative_to(base)).replace("\\", "/"))
    index_result = _update_index(base / INDEX_FILENAME, name)
    return {
        "ok": True,
        "project": name,
        "path": str(project_dir),
        "created_dirs": created_dirs,
        "created_files": created_files,
        "registered": bool(index_result.get("added")),
        "projects": index_result.get("projects", []),
        "index_updated": bool(index_result.get("updated")),
    }


def list_projects(root: Path | str) -> list[str]:
    """列出 vault 中已有项目目录（按名称排序）。"""
    projects_dir = Path(root) / "projects"
    if not projects_dir.is_dir():
        return []
    return sorted(
        item.name
        for item in projects_dir.iterdir()
        if item.is_dir() and not item.name.startswith(".")
    )


__all__ = ["ProjectError", "init_project", "list_projects", "validate_project_name"]
