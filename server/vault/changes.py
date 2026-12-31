"""金库变更记录：保存原因、场景与影响目标，供同步、审查和查询使用。

职责：读写 `harness/changes/` 与 `projects/<p>/changes/` 下的 Markdown 记录；
校验资产改动是否带有有效记录；供请求审查按提交内容检查。
不负责：判断业务改动是否正确，也不负责自动生成修改原因。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from server.vault import git_ops

CHANGES_DIR = "harness/changes"
PROJECT_CHANGES = "changes"
ASSET_PREFIXES = (
    "harness/rules/",
    "harness/memory/",
    "harness/skills/",
    "harness/references/",
    "harness/tools/",
    "harness/prompts/",
)
PROJECT_ASSET_DIRS = {"rules", "gotchas", "scenarios"}
_SAFE_ID = re.compile(r"^C\d{3,}$")


class ChangeRecordError(ValueError):
    """变更记录缺少必填字段或格式非法。"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _norm_target(target: str) -> str:
    rel = str(target or "").strip().replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    if not rel or rel.startswith("/") or ".." in rel.split("/"):
        raise ChangeRecordError(f"变更目标路径不合法：{target!r}")
    return rel


def is_change_record_path(path: str) -> bool:
    rel = str(path or "").replace("\\", "/")
    return rel.startswith(CHANGES_DIR + "/") or bool(
        re.match(r"^projects/[^/]+/changes/", rel)
    )


def is_tracked_asset_path(path: str) -> bool:
    """判断路径是否属于需要变更记录的规则/本体/技能资产。"""
    rel = str(path or "").replace("\\", "/")
    if not rel or is_change_record_path(rel):
        return False
    if rel in ("harness/README.md", "harness/INDEX.md"):
        return False
    if rel.startswith(ASSET_PREFIXES):
        return PurePath_name(rel) != "README.md"
    parts = rel.split("/")
    return (
        len(parts) >= 4
        and parts[0] == "projects"
        and parts[2] in PROJECT_ASSET_DIRS
    )


def PurePath_name(rel: str) -> str:
    return rel.rsplit("/", 1)[-1]


def change_dir_for(root: Path, project: str = "") -> Path:
    if project:
        return Path(root) / "projects" / project / PROJECT_CHANGES
    return Path(root) / CHANGES_DIR


def _project_of(targets: list[str]) -> str:
    projects = {
        t.split("/")[1]
        for t in targets
        if t.startswith("projects/") and len(t.split("/")) > 2
    }
    return next(iter(projects)) if len(projects) == 1 and all(
        t.startswith(f"projects/{next(iter(projects))}/") for t in targets
    ) else ""


def next_change_id(root: Path | str) -> str:
    base = Path(root)
    highest = 0
    candidates = [base / CHANGES_DIR]
    projects = base / "projects"
    if projects.is_dir():
        candidates.extend(projects.glob(f"*/{PROJECT_CHANGES}"))
    for folder in candidates:
        if not folder.is_dir():
            continue
        for path in folder.glob("C*.md"):
            m = _SAFE_ID.match(path.stem)
            if m:
                highest = max(highest, int(path.stem[1:]))
    return f"C{highest + 1:03d}"


def _dump_record(meta: dict[str, Any], notes: str = "") -> str:
    front = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).strip()
    body = notes.strip() or "（无补充说明）"
    return f"---\n{front}\n---\n\n{body}\n"


def parse_record_text(text: str) -> dict[str, Any] | None:
    if not text.startswith("---"):
        return None
    parts = text.split("---", 2)
    if len(parts) < 3:
        return None
    try:
        meta = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError:
        return None
    return meta if isinstance(meta, dict) else None


def record_change(
    root: Path | str,
    *,
    targets: list[str] | str,
    reason: str,
    scenario: str,
    action: str = "update",
    source: str = "manual",
    source_tool: str = "",
    evidence: str = "",
    status: str = "candidate",
    project: str = "",
    change_id: str = "",
    before_hashes: dict[str, str] | None = None,
    after_hashes: dict[str, str] | None = None,
    notes: str = "",
) -> dict[str, Any]:
    """写入一条变更记录；reason 与 scenario 必须非空。"""
    base = Path(root)
    clean_reason = str(reason or "").strip()
    clean_scenario = str(scenario or "").strip()
    if not clean_reason:
        raise ChangeRecordError("必须填写变更原因 reason")
    if not clean_scenario:
        raise ChangeRecordError("必须填写触发场景 scenario")
    raw_targets = [targets] if isinstance(targets, str) else list(targets)
    clean_targets = sorted({_norm_target(t) for t in raw_targets if str(t or "").strip()})
    if not clean_targets:
        raise ChangeRecordError("变更记录至少需要一个目标路径 targets")
    action_value = str(action or "update").strip().lower()
    if action_value not in {"create", "update", "delete"}:
        raise ChangeRecordError(f"不支持的变更动作：{action!r}")
    target_project = str(project or "").strip() or _project_of(clean_targets)
    cid = str(change_id or "").strip() or next_change_id(base)
    if not _SAFE_ID.match(cid):
        raise ChangeRecordError(f"变更记录编号不合法：{cid!r}")
    folder = change_dir_for(base, target_project)
    folder.mkdir(parents=True, exist_ok=True)
    meta: dict[str, Any] = {
        "change_id": cid,
        "targets": clean_targets,
        "action": action_value,
        "reason": clean_reason,
        "scenario": clean_scenario,
        "source": str(source or "manual"),
        "source_tool": str(source_tool or ""),
        "evidence": str(evidence or ""),
        "status": str(status or "candidate"),
        "created_at": _now_iso(),
        "before_hashes": {k: str(v) for k, v in (before_hashes or {}).items()},
        "after_hashes": {k: str(v) for k, v in (after_hashes or {}).items()},
    }
    path = folder / f"{cid}.md"
    if path.exists():
        raise ChangeRecordError(f"变更记录已存在：{path}")
    path.write_text(_dump_record(meta, notes), encoding="utf-8")
    return {"ok": True, "change_id": cid, "path": str(path), "record": meta}


def load_changes(root: Path | str) -> list[dict[str, Any]]:
    base = Path(root)
    folders = [base / CHANGES_DIR]
    projects = base / "projects"
    if projects.is_dir():
        folders.extend(sorted(projects.glob(f"*/{PROJECT_CHANGES}")))
    records: list[dict[str, Any]] = []
    for folder in folders:
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.md")):
            try:
                meta = parse_record_text(path.read_text(encoding="utf-8"))
            except OSError:
                meta = None
            if not meta:
                continue
            item = dict(meta)
            item["_path"] = str(path)
            item["_relpath"] = str(path.relative_to(base)).replace("\\", "/")
            records.append(item)
    records.sort(key=lambda r: (str(r.get("created_at") or ""), str(r.get("change_id") or "")), reverse=True)
    return records


def valid_record(meta: dict[str, Any] | None) -> bool:
    if not isinstance(meta, dict):
        return False
    if not str(meta.get("reason") or "").strip():
        return False
    if not str(meta.get("scenario") or "").strip():
        return False
    if str(meta.get("status") or "").lower() == "rejected":
        return False
    targets = meta.get("targets")
    return isinstance(targets, list) and any(str(t or "").strip() for t in targets)


def list_changes(
    root: Path | str,
    *,
    target: str = "",
    project: str = "",
    status: str = "",
    query: str = "",
    limit: int = 100,
) -> dict[str, Any]:
    """按目标、项目、状态或关键字查询变更记录。"""
    wanted_target = _norm_target(target) if str(target or "").strip() else ""
    wanted_project = str(project or "").strip()
    wanted_status = str(status or "").strip().lower()
    needle = str(query or "").strip().lower()
    items: list[dict[str, Any]] = []
    for meta in load_changes(root):
        targets = [str(t) for t in (meta.get("targets") or [])]
        if wanted_target and wanted_target not in targets:
            continue
        if wanted_project and not any(t.startswith(f"projects/{wanted_project}/") for t in targets):
            continue
        if wanted_status and str(meta.get("status") or "").lower() != wanted_status:
            continue
        if needle:
            haystack = " ".join([
                str(meta.get("change_id") or ""), str(meta.get("reason") or ""),
                str(meta.get("scenario") or ""), " ".join(targets),
            ]).lower()
            if needle not in haystack:
                continue
        items.append(meta)
    total = len(items)
    return {"ok": True, "total": total, "items": items[: max(1, int(limit))]}


def show_change(root: Path | str, change_id: str) -> dict[str, Any]:
    wanted = str(change_id or "").strip()
    for meta in load_changes(root):
        if str(meta.get("change_id") or "") == wanted:
            return {"ok": True, "record": meta}
    return {"ok": False, "message": f"未找到变更记录：{wanted}"}


def missing_for_paths(root: Path | str, changed_paths: list[str]) -> list[str]:
    """返回当前工作区中缺少有效变更记录的资产路径。"""
    needed = sorted({p for p in changed_paths if is_tracked_asset_path(p)})
    if not needed:
        return []
    covered: set[str] = set()
    for meta in load_changes(root):
        if valid_record(meta):
            covered.update(str(t) for t in (meta.get("targets") or []))
    return [p for p in needed if p not in covered]


def _changed_record_files_in_commit(root: Path, base: str, sha: str) -> list[str]:
    # 不用 pathspec 通配符：不同 git 版本/平台对 projects/*/changes 的匹配行为不一致，
    # 统一取变更列表后在 Python 侧按统一路径规则过滤。
    out = git_ops.run_git(["diff", "--name-only", base, sha], cwd=root).stdout
    return [
        line.strip()
        for line in out.splitlines()
        if line.strip().endswith(".md") and is_change_record_path(line.strip())
    ]


def _record_text_in_commit(root: Path, sha: str, path: str) -> str:
    done = git_ops.run_git(["show", f"{sha}:{path}"], cwd=root)
    return done.stdout if done.returncode == 0 else ""


def missing_in_commit(root: Path | str, base: str, sha: str, changed_paths: list[str]) -> list[str]:
    """按请求分支新增/修改的变更记录校验资产路径，避免旧记录复用。"""
    repo = Path(root)
    needed = sorted({p for p in changed_paths if is_tracked_asset_path(p)})
    if not needed:
        return []
    covered: set[str] = set()
    for record_path in _changed_record_files_in_commit(repo, base, sha):
        meta = parse_record_text(_record_text_in_commit(repo, sha, record_path))
        if valid_record(meta):
            covered.update(str(t) for t in (meta.get("targets") or []))
    return [p for p in needed if p not in covered]


def status_label(meta: dict[str, Any]) -> str:
    return str(meta.get("status") or "candidate")


__all__ = [
    "CHANGES_DIR",
    "ChangeRecordError",
    "change_dir_for",
    "is_change_record_path",
    "is_tracked_asset_path",
    "list_changes",
    "load_changes",
    "missing_for_paths",
    "missing_in_commit",
    "next_change_id",
    "parse_record_text",
    "record_change",
    "show_change",
    "valid_record",
]