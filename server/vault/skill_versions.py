"""技能版本识别、跨工具查重与版本缓存。

职责：从技能 SKILL.md frontmatter 读取版本号、按技能内容计算修订哈希 revision，
扫描已登记与已知开发工具技能目录，输出 identical/vault_newer/vault_older/
local_modified/conflict/unregistered 状态、重复副本与缓存文件。
不负责：安装、回传写入与业务资产；这些仍由 skills.py 处理。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import yaml

VERSION_CACHE_RELPATH = ".harness-cache/skill-versions.json"
DEFAULT_VERSION = "0.0.0"
_IGNORED_PARTS = {"__pycache__", ".git", ".DS_Store"}


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_skill_version(path: Path) -> str:
    """读取 SKILL.md frontmatter 的 version；缺失或非法时返回默认版本。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return DEFAULT_VERSION
    if not text.startswith("---"):
        return DEFAULT_VERSION
    parts = text.split("---", 2)
    if len(parts) < 3:
        return DEFAULT_VERSION
    try:
        data = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError:
        return DEFAULT_VERSION
    if not isinstance(data, dict):
        return DEFAULT_VERSION
    value = str(data.get("version") or "").strip()
    return value or DEFAULT_VERSION


def _version_tuple(version: str) -> tuple[int, ...]:
    parts: list[int] = []
    for piece in str(version or "").split("."):
        digits = ""
        for ch in piece.strip():
            if not ch.isdigit():
                break
            digits += ch
        if digits:
            parts.append(int(digits))
    return tuple(parts) or (0,)


def compare_versions(left: str, right: str) -> int:
    """比较两个版本号：left < right 返回 -1，相等 0，大于 1。"""
    a, b = _version_tuple(left), _version_tuple(right)
    width = max(len(a), len(b))
    a = a + (0,) * (width - len(a))
    b = b + (0,) * (width - len(b))
    return (a > b) - (a < b)


def _skill_files(directory: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(directory.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(directory)
        if any(part.startswith(".") or part in _IGNORED_PARTS for part in rel.parts):
            continue
        if path.suffix.lower() in (".pyc", ".pyo"):
            continue
        files.append(path)
    return files


def content_revision(kind: str, path: Path) -> str:
    """与 skills._install_hash/_flat_install_hash 对齐的技能内容哈希。"""
    if kind == "file":
        if not path.is_file():
            return ""
        return hashlib.sha256(b"SKILL.md\0" + path.read_bytes()).hexdigest()
    if not path.is_dir():
        return ""
    digest = hashlib.sha256()
    for child in _skill_files(path):
        rel = child.relative_to(path).as_posix()
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(child.read_bytes())
    return digest.hexdigest()


def vault_skill_meta(root: Path | str, name: str) -> dict[str, str] | None:
    """返回金库某技能的版本、修订与源路径；不存在返回 None。"""
    base = Path(root) / "harness" / "skills"
    directory = base / name
    if (directory / "SKILL.md").is_file():
        return {
            "kind": "directory",
            "path": str(directory),
            "version": read_skill_version(directory / "SKILL.md"),
            "revision": content_revision("directory", directory),
        }
    flat = base / f"{name}.md"
    if flat.is_file():
        return {
            "kind": "file",
            "path": str(flat),
            "version": read_skill_version(flat),
            "revision": content_revision("file", flat),
        }
    return None


def _doubao_skill_dirs() -> list[Path]:
    """探测豆包工作常用技能目录（只返回真实存在的目录）。"""
    candidates: list[Path] = []
    home = Path.home()
    candidates.append(home / "DoubaoWork" / "skills")
    local = os.environ.get("LOCALAPPDATA", "").strip()
    local_root = Path(local) if local else home / "AppData" / "Local"
    pattern = "DoubaoWork/User Data/Profile */.doubaowork/agent_mode/workspace"
    for workspace in local_root.glob(pattern):
        candidates.extend([workspace / ".skills", workspace / ".user_skills"])
    return [path for path in candidates if path.is_dir()]


def auto_skill_targets(root: Path | str, extra: Iterable[str] = ()) -> list[Path]:
    """汇总已登记目标、全局入口候选目录与已知工具/豆包工作技能目录。"""
    from server.vault import entry_skill, materialize, skills
    from server.coding_adapters.fingerprints import SOFTWARE_FINGERPRINTS, resolve_path

    seen: set[str] = set()
    result: list[Path] = []

    def add(path: Path) -> None:
        if not path.is_dir():
            return
        key = str(path.resolve())
        if key not in seen:
            seen.add(key)
            result.append(path)

    for path in skills.list_skill_targets(root, list(extra)):
        add(path)
    for path in entry_skill.candidate_skill_dirs():
        add(path)
    for fingerprint in SOFTWARE_FINGERPRINTS.values():
        memory = fingerprint.get("memory")
        if memory:
            mem_root = resolve_path(str(memory))
            add(mem_root.parent / "skills")
            add(mem_root / materialize.TARGET_SUBDIR / "skills")
    for path in _doubao_skill_dirs():
        add(path)
    return sorted(result, key=lambda p: str(p))


def _copy_state(vault_revision: str, entry: dict[str, Any], target_revision: str,
                vault_version: str, target_version: str) -> str:
    if target_revision == vault_revision:
        return "identical"
    if not entry:
        return "unregistered"
    recorded = str(entry.get("sha256") or entry.get("revision") or "")
    if recorded and target_revision == recorded:
        recorded_version = str(entry.get("version") or target_version or DEFAULT_VERSION)
        return "vault_older" if compare_versions(vault_version, recorded_version) < 0 else "vault_newer"
    if recorded and vault_revision == recorded:
        return "local_modified"
    return "conflict"


def _check_one_target(base: Path, info: Any, target_root: Path) -> dict[str, Any] | None:
    from server.vault import skills

    dest_dir = target_root / info.name
    if not (dest_dir / "SKILL.md").is_file():
        return None
    manifest = skills._load_skill_manifest(target_root)
    entries = manifest.get("skills") if isinstance(manifest.get("skills"), dict) else {}
    raw_entry = entries.get(info.name)
    entry = raw_entry if isinstance(raw_entry, dict) else {}
    target_revision = content_revision("directory", dest_dir)
    target_version = read_skill_version(dest_dir / "SKILL.md")
    state = _copy_state(info.revision, entry, target_revision, info.version, target_version)
    return {
        "target": str(target_root),
        "path": str(dest_dir),
        "version": target_version,
        "revision": target_revision,
        "recorded_version": str(entry.get("version") or ""),
        "recorded_revision": str(entry.get("sha256") or entry.get("revision") or ""),
        "state": state,
    }


def _copies_for(root: Path, info: Any, targets: list[Path]) -> list[dict[str, Any]]:
    copies: list[dict[str, Any]] = []
    for target in targets:
        item = _check_one_target(root, info, target)
        if item:
            copies.append(item)
    return copies


def check_versions(
    root: Path | str,
    *,
    targets: Iterable[str | Path] | None = None,
    auto_detect: bool = True,
) -> dict[str, Any]:
    """比对金库技能与工具侧副本，返回状态、重复副本与汇总计数。"""
    from server.vault import skills

    base = Path(root)
    chosen = [Path(item) for item in targets] if targets is not None else (
        auto_skill_targets(base) if auto_detect else skills.list_skill_targets(base)
    )
    counts = {
        "identical": 0, "vault_newer": 0, "vault_older": 0,
        "local_modified": 0, "conflict": 0, "unregistered": 0,
    }
    items: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    for info in skills.list_skills(base):
        copies = _copies_for(base, info, chosen)
        for copy in copies:
            counts[copy["state"]] = counts.get(copy["state"], 0) + 1
        duplicate_targets = [copy["target"] for copy in copies]
        if len(duplicate_targets) > 1:
            duplicates.append({"name": info.name, "targets": duplicate_targets})
        items.append({
            "name": info.name,
            "version": info.version,
            "revision": info.revision,
            "copies": copies,
            "duplicate": len(duplicate_targets) > 1,
        })
    return {
        "version": 1,
        "generated_at": _utcnow_iso(),
        "vault": str(base.resolve()),
        "skills": items,
        "duplicates": duplicates,
        "counts": counts,
    }


def actionable_skills(report: dict[str, Any]) -> list[dict[str, Any]]:
    """筛出需要模型/软件关注的技能（状态不一致或存在重复副本）。"""
    result: list[dict[str, Any]] = []
    for item in report.get("skills") or []:
        copies = item.get("copies") or []
        changed = [copy for copy in copies if copy.get("state") != "identical"]
        if changed or item.get("duplicate"):
            result.append(item)
    return result


def render_version_lines(report: dict[str, Any], *, limit: int = 10) -> list[str]:
    """把需要关注的技能版本情况渲染成简短文本行（供上下文注入）。"""
    lines: list[str] = []
    for item in actionable_skills(report)[:limit]:
        parts = []
        for copy in item.get("copies") or []:
            path = Path(str(copy.get("target") or ""))
            label = path.name or str(path)
            parts.append(
                f"{label}@{copy.get('version', '') or DEFAULT_VERSION}"
                f"/r{str(copy.get('revision') or '')[:8]}:{copy.get('state', '')}"
            )
        flag = "；重复副本" if item.get("duplicate") else ""
        lines.append(
            f"- {item.get('name')}（金库 v{item.get('version', '')}"
            f"/r{str(item.get('revision') or '')[:8]}）：{'；'.join(parts) or '无副本'}{flag}"
        )
    total = len(actionable_skills(report))
    if total > limit:
        lines.append(f"- （其余 {total - limit} 项技能版本提醒省略，用 harness skill versions 查看）")
    return lines


def refresh_version_cache(
    root: Path | str,
    *,
    targets: Iterable[str | Path] | None = None,
    auto_detect: bool = True,
) -> dict[str, Any]:
    """执行版本检查并原子写入 `.harness-cache/skill-versions.json`。"""
    base = Path(root)
    report = check_versions(base, targets=targets, auto_detect=auto_detect)
    path = base / VERSION_CACHE_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(path)
    return report


def load_version_cache(root: Path | str) -> dict[str, Any]:
    """读取当前金库对应的版本缓存；缺失、损坏或属于其它金库时返回空字典。"""
    base = Path(root)
    path = base / VERSION_CACHE_RELPATH
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    if str(data.get("vault") or "") != str(base.resolve()):
        return {}
    return data


def version_summary(report: dict[str, Any]) -> dict[str, Any]:
    """提取给上下文载荷使用的紧凑版本摘要（只包含需要关注的技能）。"""
    if not report:
        return {"skills": [], "duplicates": [], "counts": {}}
    return {
        "skills": actionable_skills(report),
        "duplicates": report.get("duplicates") or [],
        "counts": report.get("counts") or {},
    }


def plan_install(
    dest_dir: Path,
    source: Path,
    kind: str,
    entry: dict[str, Any],
    force: bool,
) -> tuple[list[tuple[Path, Path]], bool, str, list[str], str, str]:
    """校验安装/升级是否允许，返回复制计划、目标是否未改动、旧版本与冲突列表。"""
    from server.vault import skills

    if kind == "directory":
        pairs = [(path, dest_dir / path.relative_to(source)) for path in skills._iter_files(source)]
    else:
        pairs = [(source, dest_dir / "SKILL.md")]
    conflicts = [
        str(dest.relative_to(dest_dir.parent)).replace("\\", "/")
        for src, dest in pairs
        if dest.is_file() and dest.read_bytes() != src.read_bytes()
    ]
    source_revision = content_revision(kind, source)
    current_hash = skills._install_hash(dest_dir) if dest_dir.is_dir() else ""
    recorded = str(entry.get("sha256") or "")
    unmodified = bool(dest_dir.is_dir() and recorded and current_hash == recorded)
    previous_version = str(entry.get("version") or "")
    if dest_dir.is_dir() and current_hash != source_revision and not force:
        if not unmodified:
            detail = ", ".join(conflicts[:5]) or "文件集合不同"
            raise skills.SkillError(f"目标已存在不同内容：{detail}（确认覆盖请加 --force）")
        source_version = read_skill_version(source / "SKILL.md" if kind == "directory" else source)
        recorded_version = previous_version or DEFAULT_VERSION
        if compare_versions(source_version, recorded_version) < 0:
            raise skills.SkillError(
                f"拒绝降级：金库 v{source_version} 低于工具侧已安装 v{recorded_version}；"
                "如确认覆盖请加 --force"
            )
    return pairs, unmodified, previous_version, conflicts, source_revision, current_hash


def copy_install_pairs(pairs: list[tuple[Path, Path]]) -> tuple[int, int]:
    """按安装计划复制改动文件，返回 (copied, skipped)。"""
    copied = skipped = 0
    for src, dest in pairs:
        if dest.is_file() and dest.read_bytes() == src.read_bytes():
            skipped += 1
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        copied += 1
    return copied, skipped


def remove_obsolete_files(dest_dir: Path, new_rels: set[str]) -> None:
    """升级技能后清理旧版本遗留文件（跳过隐藏便签，保留历史记录）。"""
    for path in sorted(dest_dir.rglob("*"), reverse=True):
        if not path.is_file():
            continue
        rel = path.relative_to(dest_dir)
        if any(part.startswith(".") for part in rel.parts):
            continue
        if rel.as_posix() not in new_rels:
            path.unlink()
            parent = path.parent
            while parent != dest_dir and parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
                parent = parent.parent


def read_change_note(path: Path) -> dict[str, Any]:
    """读取并解析模型写的技能修改便签（含基准版本字段）。"""
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"error": f"变更便签无法读取或解析：{path}（{exc}）", "path": str(path)}
    if not isinstance(data, dict):
        return {"error": f"变更便签格式应为 JSON 对象：{path}", "path": str(path)}
    note = {
        key: str(data.get(key) or "").strip()
        for key in ("reason", "scenario", "source_tool", "base_version", "base_revision")
    }
    note["recorded_at"] = str(data.get("recorded_at") or "")
    note["path"] = str(path)
    note["complete"] = bool(note["reason"] and note["scenario"])
    return note


def write_skill_note(
    root: Path | str,
    name: str,
    *,
    reason: str,
    scenario: str,
    source_tool: str = "",
    targets: list[str] | None = None,
) -> dict[str, Any]:
    """由模型在修改工具侧技能前后调用：把原因/场景与基准版本写入安装目录隐藏便签。"""
    from server.vault import skills

    base = Path(root)
    clean_name = skills._safe_name(name)
    clean_reason = str(reason or "").strip()
    clean_scenario = str(scenario or "").strip()
    if not clean_reason or not clean_scenario:
        raise skills.SkillError("记录技能修改必须同时提供变更原因和触发场景")
    target_roots = [Path(item) for item in targets] if targets else skills.list_skill_targets(base, None)
    payload = {
        "reason": clean_reason,
        "scenario": clean_scenario,
        "source_tool": str(source_tool or "").strip(),
        "recorded_at": _utcnow_iso(),
    }
    written: list[str] = []
    for target_root in target_roots:
        skill_dir = target_root / clean_name
        if not (skill_dir / "SKILL.md").is_file():
            continue
        manifest = skills._load_skill_manifest(target_root)
        entries = manifest.get("skills") if isinstance(manifest.get("skills"), dict) else {}
        entry = entries.get(clean_name) if isinstance(entries.get(clean_name), dict) else {}
        note_payload = dict(payload)
        note_payload["base_version"] = str(entry.get("version") or "")
        note_payload["base_revision"] = str(entry.get("revision") or entry.get("sha256") or "")
        path = skill_dir / skills.CHANGE_NOTE
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(note_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
        written.append(str(path))
    if not written:
        raise skills.SkillError(
            f"未找到已安装的技能目录：{clean_name}（请先用 harness skill install 安装到开发软件技能目录）"
        )
    return {"ok": True, "name": clean_name, "notes": written, "count": len(written)}


__all__ = [
    "DEFAULT_VERSION",
    "VERSION_CACHE_RELPATH",
    "actionable_skills",
    "auto_skill_targets",
    "check_versions",
    "compare_versions",
    "content_revision",
    "copy_install_pairs",
    "load_version_cache",
    "plan_install",
    "read_change_note",
    "read_skill_version",
    "refresh_version_cache",
    "remove_obsolete_files",
    "render_version_lines",
    "vault_skill_meta",
    "version_summary",
    "write_skill_note",
]