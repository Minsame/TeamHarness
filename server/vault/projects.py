"""项目登记与初始化。

职责：在 `projects/<project>/` 下补齐项目目录，并把项目登记进根目录 `INDEX.md`，
让开发软件按约定把项目规则 / 踩坑 / 场景 / 决策写到稳定位置。
不负责：导入旧规则文件、改写已有项目内容、生成全局规则。
"""

from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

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
_OVERVIEW_TEMPLATE = """# 项目简介

> 记录该项目是什么、目标与非目标、主要模块与边界；只属于本项目，不复制到全局规则。

- 状态：待补充
"""
_PROGRESS_TEMPLATE = """# 项目进度

> 记录已完成、进行中、阻塞与下一步；按日期追加，保持可续接。

- 待补充
"""
_PLAN_TEMPLATE = """# 项目计划

> 记录阶段目标、里程碑与验证方式；只在本项目上下文读取。

- 待补充
"""
_PROJECT_CONFIG_FILENAME = "project.yaml"
AGENTS_MARKER_START = "<!-- teamharness:start -->"
AGENTS_MARKER_END = "<!-- teamharness:end -->"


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


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load_project_config(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ProjectError(f"读取项目配置失败：{path}（{exc}）") from exc
    return data if isinstance(data, dict) else {}


def _save_project_config(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".yaml.tmp")
    tmp.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    tmp.replace(path)


def _ensure_project_config(base: Path, name: str, repo: str = "") -> tuple[Path, bool]:
    path = base / "projects" / name / _PROJECT_CONFIG_FILENAME
    config = _load_project_config(path)
    changed = not path.is_file()
    resolved_repo = str(Path(repo).expanduser().resolve()) if repo else str(config.get("repo") or "")
    if not config:
        config = {
            "name": name,
            "repo": resolved_repo,
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
        }
    elif resolved_repo and config.get("repo") != resolved_repo:
        config["repo"] = resolved_repo
        config["updated_at"] = _now_iso()
        changed = True
    if changed:
        _save_project_config(path, config)
    return path, changed


def init_project(root: Path | str, project: str, repo: str = "") -> dict[str, Any]:
    """补齐项目目录、项目配置与基础文档，并登记到 INDEX.md；重复调用幂等。"""
    base = Path(root)
    name = validate_project_name(project)
    created_dirs = ensure_project(base, name)
    project_dir = base / "projects" / name
    docs_dir = project_dir / "docs"
    config_path, config_changed = _ensure_project_config(base, name, repo)
    created_files: list[str] = []
    if config_changed:
        created_files.append(str(config_path.relative_to(base)).replace("\\", "/"))
    for filename, content in (
        ("overview.md", _OVERVIEW_TEMPLATE),
        ("progress.md", _PROGRESS_TEMPLATE),
        ("plan.md", _PLAN_TEMPLATE),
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


def find_project_by_repo(root: Path | str, cwd: str = "") -> str:
    """按当前工作目录（含子目录）匹配绑定了该代码仓的项目名；找不到返回空串。"""
    if not str(cwd or "").strip():
        return ""
    try:
        target = Path(cwd).expanduser().resolve()
    except OSError:
        return ""
    projects_dir = Path(root) / "projects"
    if not projects_dir.is_dir():
        return ""
    for item in sorted(projects_dir.iterdir()):
        config_path = item / _PROJECT_CONFIG_FILENAME
        if not item.is_dir() or not config_path.is_file():
            continue
        try:
            config = _load_project_config(config_path)
        except ProjectError:
            continue
        repo = str(config.get("repo") or "").strip()
        if not repo:
            continue
        try:
            repo_path = Path(repo).expanduser().resolve()
        except OSError:
            continue
        if target == repo_path or repo_path in target.parents:
            return item.name
    return ""


def _read_limited(path: Path, limit: int = 1200) -> str:
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8").strip()[:limit]
    except (OSError, UnicodeDecodeError):
        return ""


def _summarize_readme(repo: Path) -> str:
    for name in ("README.md", "README.zh-CN.md", "README.rst", "README.txt"):
        text = _read_limited(repo / name, 800)
        if not text:
            continue
        lines = [
            line.strip()
            for line in text.splitlines()
            if line.strip() and not line.strip().startswith(("#", "![", ">", "```"))
        ]
        return "\n".join(lines[:6])
    return ""


def _git_lines(repo: Path, *args: str) -> list[str]:
    try:
        done = subprocess.run(
            ["git", *args], cwd=str(repo), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if done.returncode != 0:
        return []
    return [line.strip() for line in done.stdout.splitlines() if line.strip()]


def _draft_project_docs(base: Path, name: str, repo: Path) -> None:
    """首次接入时从现有仓库确定性提炼四类项目文档（已有内容绝不覆盖）。"""
    docs = base / "projects" / name / "docs"
    overview = docs / "overview.md"
    if overview.is_file() and overview.read_text(encoding="utf-8").strip() == _OVERVIEW_TEMPLATE.strip():
        summary = _summarize_readme(repo)
        overview.write_text(
            "# 项目简介\n\n"
            + (summary or _OVERVIEW_TEMPLATE.split("\n", 2)[2].strip())
            + f"\n\n## 绑定\n\n- 项目名：{name}\n- 代码仓库：`{repo}`\n",
            encoding="utf-8",
        )
    progress = docs / "progress.md"
    if progress.is_file() and progress.read_text(encoding="utf-8").strip() == _PROGRESS_TEMPLATE.strip():
        commits = _git_lines(repo, "log", "-12", "--date=short", "--pretty=format:- %ad %s")
        branch = (_git_lines(repo, "branch", "--show-current") or ["（未知）"])[0]
        body = "# 项目进度\n\n" + f"- 当前分支：`{branch}`\n"
        body += "\n".join(commits) if commits else "- 尚无提交历史"
        progress.write_text(body.rstrip() + "\n", encoding="utf-8")
    plan = docs / "plan.md"
    if plan.is_file() and plan.read_text(encoding="utf-8").strip() == _PLAN_TEMPLATE.strip():
        for candidate in ("ROADMAP.md", "TODO.md", "PLAN.md", "docs/ROADMAP.md", "docs/PLAN.md"):
            text = _read_limited(repo / candidate, 1500)
            if text:
                plan.write_text(f"# 项目计划\n\n> 来源：`{candidate}`\n\n{text}\n", encoding="utf-8")
                break
    decisions = docs / "decisions.md"
    if decisions.is_file() and decisions.read_text(encoding="utf-8").strip() == _DECISIONS_TEMPLATE.strip():
        text = _read_limited(repo / "CHANGELOG.md", 900) or _read_limited(repo / "CHANGES.md", 900)
        if text:
            decisions.write_text(
                "# 项目决策记录\n\n> 来源：现有 CHANGELOG（需人工补全原因与影响范围）\n\n" + text + "\n",
                encoding="utf-8",
            )


def _agents_block(base: Path, name: str, repo: Path) -> str:
    project_dir = base / "projects" / name
    return (
        f"{AGENTS_MARKER_START}\n"
        f"## TeamHarness 个人金库接入\n\n"
        f"- 金库路径：`{base}`\n"
        f"- 金库入口：先读 `{base / 'AGENTS.md'}`\n"
        f"- 项目名：`{name}`；项目档案：`{project_dir}`\n"
        f"- 项目信息：`{project_dir / 'docs' / 'overview.md'}`、`progress.md`、`plan.md`、`decisions.md`、`todo.md`\n"
        f"- 需要记录或升维时，从金库 `harness/skills/` 安装/加载 `vault-recording` 与 `vault-curation`。\n"
        f"- 边界：金库接入只管理本项目在个人金库中的档案与经验；本业务仓库的 Git 分支、PR、CI 仍按本仓库自身约定执行，不套用金库同步规则。\n"
        f"{AGENTS_MARKER_END}\n"
    )


def _write_agents_entry(base: Path, name: str, repo: Path) -> str:
    """在业务仓库 AGENTS.md 标记段写入接入说明；保留标记外全部原内容。"""
    agents = repo / "AGENTS.md"
    existing = agents.read_text(encoding="utf-8") if agents.is_file() else ""
    block = _agents_block(base, name, repo)
    start, end = AGENTS_MARKER_START, AGENTS_MARKER_END
    if start in existing and end in existing and existing.index(start) < existing.index(end):
        head = existing[: existing.index(start)]
        tail = existing[existing.index(end) + len(end) :]
        updated = head + block.rstrip("\n") + tail
    else:
        updated = (existing.rstrip() + "\n\n" if existing.strip() else "") + block
    if updated != existing:
        agents.write_text(updated, encoding="utf-8")
        return "updated" if existing else "created"
    return "skipped"


def join_repo(root: Path | str, repo_path: str, project: str = "") -> dict[str, Any]:
    """首次接入已有代码仓库：建立/绑定项目、提炼项目文档并在仓库 AGENTS.md 留入口。"""
    base = Path(root).expanduser().resolve()
    repo = Path(repo_path).expanduser().resolve()
    if not repo.is_dir():
        raise ProjectError(f"代码仓库目录不存在：{repo}")
    name = validate_project_name(project) if project else validate_project_name(repo.name)
    result = init_project(base, name, repo=str(repo))
    _draft_project_docs(base, name, repo)
    agents_action = _write_agents_entry(base, name, repo)
    result["repo"] = str(repo)
    result["agents_action"] = agents_action
    result["agents_path"] = str(repo / "AGENTS.md")
    return result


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


__all__ = [
    "AGENTS_MARKER_END",
    "AGENTS_MARKER_START",
    "ProjectError",
    "find_project_by_repo",
    "init_project",
    "join_repo",
    "list_projects",
    "validate_project_name",
]
