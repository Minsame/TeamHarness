"""金库技能包的发现与安装。

职责：列出 `harness/skills/` 下的目录式技能包与平铺技能文件，并把指定技能复制到
开发软件自己的技能目录（`<target>/<name>/SKILL.md` 加随包资源）。
不负责：删除目标目录已有额外技能、修改金库源文件、执行技能脚本。
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from server.vault import skill_versions

SKILLS_RELDIR = "harness/skills"
SKILLS_MANIFEST = ".harness-skills.json"
LOCAL_TARGET_REGISTRY = ".harness-cache/skill-targets.json"
# 模型修改工具侧技能时写入的隐藏便签；以 . 开头，不会进入技能哈希或回传内容。
CHANGE_NOTE = ".harness-change.json"
CHANGE_NOTE_PREFIX = ".harness-change-"
_IGNORED_PARTS = {"__pycache__", ".git", ".DS_Store"}


class SkillError(ValueError):
    """技能不存在、名称非法或安装冲突。"""


@dataclass(frozen=True)
class SkillInfo:
    name: str
    kind: str
    path: Path
    description: str
    version: str = skill_versions.DEFAULT_VERSION
    revision: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "name": self.name,
            "kind": self.kind,
            "path": str(self.path),
            "description": self.description,
            "version": self.version,
            "revision": self.revision,
        }


def _description_of(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    if not text.startswith("---"):
        return ""
    parts = text.split("---", 2)
    if len(parts) < 3:
        return ""
    try:
        data = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError:
        return ""
    if not isinstance(data, dict):
        return ""
    return " ".join(str(data.get("description") or "").split())


def list_skills(root: Path | str) -> list[SkillInfo]:
    """列出金库里的全部技能：目录式优先按目录名，平铺按文件名去扩展名。"""
    skills_dir = Path(root) / SKILLS_RELDIR
    if not skills_dir.is_dir():
        return []
    found: dict[str, SkillInfo] = {}
    for item in sorted(skills_dir.iterdir(), key=lambda p: p.name):
        if item.name.startswith(".") or item.name in _IGNORED_PARTS:
            continue
        if item.is_dir():
            skill_md = item / "SKILL.md"
            if skill_md.is_file():
                found[item.name] = SkillInfo(
                    name=item.name,
                    kind="directory",
                    path=skill_md,
                    description=_description_of(skill_md),
                    version=skill_versions.read_skill_version(skill_md),
                    revision=_install_hash(item),
                )
        elif item.is_file() and item.suffix.lower() == ".md":
            if item.name.lower() == "readme.md":
                continue
            found[item.name[:-3]] = SkillInfo(
                name=item.name[:-3],
                kind="file",
                path=item,
                description=_description_of(item),
                version=skill_versions.read_skill_version(item),
                revision=_flat_install_hash(item),
            )
    return [found[name] for name in sorted(found)]


def _safe_name(name: str) -> str:
    value = str(name or "").strip()
    if not value or value in (".", "..") or any(
        ch in value for ch in ("/", "\\", ":", "\0")
    ):
        raise SkillError(f"技能名不合法：{name!r}")
    return value


def _iter_files(source_dir: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(source_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(source_dir)
        if any(part.startswith(".") or part in _IGNORED_PARTS for part in rel.parts):
            continue
        if path.suffix.lower() in (".pyc", ".pyo"):
            continue
        files.append(path)
    return files


def _resolve_source(root: Path, name: str) -> tuple[str, Path]:
    skills_dir = root / SKILLS_RELDIR
    directory = skills_dir / name
    if (directory / "SKILL.md").is_file():
        return "directory", directory
    flat = skills_dir / f"{name}.md"
    if flat.is_file():
        return "file", flat
    raise SkillError(f"技能不存在：{name}（可先用 harness skill list 查看）")


def _install_hash(dest_dir: Path) -> str:
    files = _iter_files(dest_dir) if dest_dir.is_dir() else []
    digest = hashlib.sha256()
    for path in files:
        rel = path.relative_to(dest_dir).as_posix()
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _load_skill_manifest(target_root: Path) -> dict[str, Any]:
    path = target_root / SKILLS_MANIFEST
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_skill_manifest(target_root: Path, data: dict[str, Any]) -> None:
    path = target_root / SKILLS_MANIFEST
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def _file_hashes(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in _iter_files(root)
    }


def _register_target(root: Path, target_root: Path) -> None:
    """把安装目标登记到本机缓存，供后续反向收集发现工具侧修改。"""
    path = root / LOCAL_TARGET_REGISTRY
    existing: list[str] = []
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            existing = [str(item) for item in data.get("targets", [])] if isinstance(data, dict) else []
        except (OSError, json.JSONDecodeError):
            existing = []
    resolved = str(target_root.resolve())
    if resolved not in existing:
        existing.append(resolved)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"targets": sorted(existing)}, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def list_skill_targets(root: Path | str, extra: list[str] | None = None) -> list[Path]:
    """返回本机登记过的技能安装目标目录（只保留仍存在的目录）。"""
    base = Path(root)
    values: list[str] = list(extra or [])
    path = base / LOCAL_TARGET_REGISTRY
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                values.extend(str(item) for item in data.get("targets", []))
        except (OSError, json.JSONDecodeError):
            pass
    result: list[Path] = []
    seen: set[str] = set()
    for raw in values:
        target = Path(str(raw)).expanduser()
        if not target.is_dir():
            continue
        key = str(target.resolve())
        if key not in seen:
            seen.add(key)
            result.append(target)
    return sorted(result, key=lambda p: str(p))


def install_skill(
    root: Path | str,
    name: str,
    target: Path | str,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """安装或安全升级技能；目标被本地修改时拒绝覆盖，默认拒绝降级。"""
    base = Path(root)
    clean_name = _safe_name(name)
    if not str(target or "").strip():
        raise SkillError("缺少安装目标目录 target")
    kind, source = _resolve_source(base, clean_name)
    target_root = Path(target)
    dest_dir = target_root / clean_name
    manifest = _load_skill_manifest(target_root)
    entries = manifest.get("skills") if isinstance(manifest.get("skills"), dict) else {}
    raw_entry = entries.get(clean_name)
    entry = raw_entry if isinstance(raw_entry, dict) else {}
    pairs, unmodified, previous_version, conflicts, source_revision, current_hash = (
        skill_versions.plan_install(dest_dir, source, kind, entry, force)
    )
    new_rels = {dest.relative_to(dest_dir).as_posix() for _, dest in pairs}
    if (unmodified or force) and dest_dir.is_dir() and current_hash != source_revision:
        skill_versions.remove_obsolete_files(dest_dir, new_rels)
    copied, skipped = skill_versions.copy_install_pairs(pairs)
    content_hash = _install_hash(dest_dir)
    source_version = skill_versions.read_skill_version(
        source / "SKILL.md" if kind == "directory" else source
    )
    entries[clean_name] = {
        "source": str(source),
        "version": source_version,
        "revision": content_hash,
        "sha256": content_hash,
        "files": _file_hashes(dest_dir),
        "installed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    manifest["vault"] = str(base)
    manifest["skills"] = entries
    _save_skill_manifest(target_root, manifest)
    _register_target(base, target_root)
    return {
        "ok": True,
        "name": clean_name,
        "kind": kind,
        "source": str(source),
        "target": str(dest_dir),
        "copied": copied,
        "skipped": skipped,
        "overwritten": [path for path in conflicts],
        "sha256": content_hash,
        "version": source_version,
        "revision": content_hash,
        "previous_version": previous_version,
        "updated": bool(dest_dir.is_dir() and current_hash and current_hash != content_hash),
        "action": "copied" if copied else "skipped",
    }


def skill_status(root: Path | str, target: Path | str) -> dict[str, Any]:
    """比对金库技能与已安装副本：返回每个技能 ok / missing / drift 及详情。"""
    base = Path(root)
    target_root = Path(target)
    manifest = _load_skill_manifest(target_root)
    entries = manifest.get("skills") if isinstance(manifest.get("skills"), dict) else {}
    items: list[dict[str, Any]] = []
    counts = {"ok": 0, "missing": 0, "drift": 0, "untracked": 0}
    for info in list_skills(base):
        dest_dir = target_root / info.name
        recorded = str((entries.get(info.name) or {}).get("sha256") or "")
        if not dest_dir.is_dir():
            state = "missing"
        elif not recorded:
            state = "untracked"
        else:
            state = "ok" if _install_hash(dest_dir) == recorded else "drift"
        counts[state] += 1
        items.append({
            "name": info.name,
            "state": state,
            "version": info.version,
            "revision": info.revision,
            "target": str(dest_dir),
            "recorded_version": str((entries.get(info.name) or {}).get("version") or ""),
            "recorded_sha256": str((entries.get(info.name) or {}).get("sha256") or ""),
            "current_sha256": _install_hash(dest_dir) if dest_dir.is_dir() else "",
        })
    return {"ok": counts["drift"] == 0, "target": str(target_root), "counts": counts, "skills": items}


def _sha_file(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise SkillError(f"读取技能文件失败：{path}（{exc}）") from exc


def _flat_install_hash(path: Path) -> str:
    if not path.is_file():
        return ""
    digest = hashlib.sha256()
    digest.update(b"SKILL.md\0")
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _source_rel(root: Path, recorded_source: Any, info: SkillInfo) -> str:
    source = Path(str(recorded_source or ""))
    try:
        rel = source.resolve().relative_to(root.resolve()).as_posix()
        if rel.startswith(SKILLS_RELDIR + "/"):
            return rel
    except (ValueError, OSError):
        pass
    if info.kind == "directory":
        return f"{SKILLS_RELDIR}/{info.name}"
    return f"{SKILLS_RELDIR}/{info.name}.md"


def _new_group(tool: str, kind: str, name: str, source_rel: str, target_root: Path) -> dict[str, Any]:
    return {
        "tool": tool,
        "kind": kind,
        "name": name,
        "source_rel": source_rel,
        "target_root": str(target_root),
        "files": [],
        "conflicts": [],
        "deleted_in_tool": [],
        "base_version": "",
        "base_revision": "",
    }


def _add_file(group: dict[str, Any], vault_rel: str, target_path: Path, base_sha: str, action: str) -> None:
    group["files"].append({
        "vault_rel": vault_rel,
        "target_path": str(target_path),
        "base_sha": base_sha,
        "current_sha": _sha_file(target_path),
        "action": action,
    })


def _scan_install_group(root: Path, target_root: Path, info: SkillInfo, entry: dict[str, Any]) -> dict[str, Any] | None:
    dest_dir = target_root / info.name
    if not dest_dir.is_dir():
        return None
    recorded = str(entry.get("sha256") or "")
    current = _install_hash(dest_dir)
    if recorded and current == recorded:
        return None
    source_rel = _source_rel(root, entry.get("source"), info)
    group = _new_group(f"skills:{target_root}", "install", info.name, source_rel, target_root)
    group["base_version"] = str(entry.get("version") or "")
    group["base_revision"] = str(entry.get("revision") or recorded)
    file_map = entry.get("files") if isinstance(entry.get("files"), dict) else {}
    vault_source = root / source_rel
    if info.kind == "file":
        vault_rel = f"{SKILLS_RELDIR}/{info.name}.md"
        target_file = dest_dir / "SKILL.md"
        vault_path = root / vault_rel
        if vault_path.is_file() and _sha_file(vault_path) == _sha_file(target_file):
            return None
        if not vault_path.is_file():
            _add_file(group, vault_rel, target_file, "", "create")
        elif recorded and _flat_install_hash(vault_path) == recorded:
            _add_file(group, vault_rel, target_file, recorded, "update")
        else:
            group["conflicts"].append(f"金库与工具副本都已修改：{vault_rel}")
        return group if group["files"] or group["conflicts"] else None
    vault_aggregate = _install_hash(vault_source) if vault_source.is_dir() else ""
    vault_unchanged = bool(recorded and vault_aggregate == recorded)
    for file_path in _iter_files(dest_dir):
        rel = file_path.relative_to(dest_dir).as_posix()
        vault_rel = f"{source_rel}/{rel}"
        vault_path = root / vault_rel
        current_sha = _sha_file(file_path)
        base_file = str(file_map.get(rel) or "")
        if vault_path.is_file():
            vault_sha = _sha_file(vault_path)
            if vault_sha == current_sha:
                continue
            safe = (base_file and vault_sha == base_file) or (not base_file and vault_unchanged)
            if not safe:
                group["conflicts"].append(f"金库与工具副本都已修改：{vault_rel}")
                continue
            _add_file(group, vault_rel, file_path, base_file or recorded, "update")
        else:
            if base_file:
                group["conflicts"].append(f"金库文件已删除但工具副本仍被修改：{vault_rel}")
            else:
                _add_file(group, vault_rel, file_path, "", "create")
    for vault_file in _iter_files(vault_source) if vault_source.is_dir() else []:
        rel = vault_file.relative_to(vault_source).as_posix()
        if not (dest_dir / rel).is_file():
            group["deleted_in_tool"].append(f"{source_rel}/{rel}")
    return group if group["files"] or group["conflicts"] else None


def _scan_new_install_group(root: Path, target_root: Path, name: str) -> dict[str, Any] | None:
    dest_dir = target_root / name
    if not dest_dir.is_dir() or not (dest_dir / "SKILL.md").is_file():
        return None
    source_rel = f"{SKILLS_RELDIR}/{name}"
    vault_dir = root / source_rel
    group = _new_group(f"skills:{target_root}", "install", name, source_rel, target_root)
    if vault_dir.is_dir():
        same = True
        for vf in _iter_files(vault_dir):
            rel = vf.relative_to(vault_dir).as_posix()
            tf = dest_dir / rel
            if not tf.is_file() or _sha_file(tf) != _sha_file(vf):
                same = False
        if same and len(_iter_files(dest_dir)) == len(_iter_files(vault_dir)):
            return None
        group["conflicts"].append(f"未登记技能与金库同名但内容不同：{source_rel}")
        return group
    for file_path in _iter_files(dest_dir):
        rel = file_path.relative_to(dest_dir).as_posix()
        _add_file(group, f"{source_rel}/{rel}", file_path, "", "create")
    return group if group["files"] else None


def _scan_install(root: Path, target_root: Path) -> list[dict[str, Any]]:
    manifest = _load_skill_manifest(target_root)
    entries = manifest.get("skills") if isinstance(manifest.get("skills"), dict) else {}
    groups: list[dict[str, Any]] = []
    known: set[str] = set()
    for info in list_skills(root):
        entry = entries.get(info.name)
        if not isinstance(entry, dict):
            continue
        known.add(info.name)
        group = _scan_install_group(root, target_root, info, entry)
        if group:
            groups.append(group)
    for child in sorted(target_root.iterdir()) if target_root.is_dir() else []:
        if child.name in known or child.name.startswith(".") or child.name == SKILLS_MANIFEST:
            continue
        if child.is_dir() and (child / "SKILL.md").is_file():
            group = _scan_new_install_group(root, target_root, child.name)
            if group:
                groups.append(group)
    return groups


def _group_for_materialized(
    groups: dict[str, dict[str, Any]], root: Path, software: str, vault_rel: str, target_base: Path
) -> dict[str, Any]:
    rest = vault_rel[len(SKILLS_RELDIR) + 1:]
    if rest.endswith(".md") and "/" not in rest:
        name = rest[:-3]
        source_rel = f"{SKILLS_RELDIR}/{rest}"
    else:
        name = rest.split("/", 1)[0]
        source_rel = f"{SKILLS_RELDIR}/{name}"
    if name not in groups:
        groups[name] = _new_group(f"materialize:{software}", "materialize", name, source_rel, target_base)
    return groups[name]


def _scan_materialize(root: Path, software: str) -> list[dict[str, Any]]:
    from server.vault import materialize

    mem_root = materialize.memory_root_for(software)
    if mem_root is None:
        return []
    target_base = mem_root / materialize.TARGET_SUBDIR
    manifest_path = target_base / materialize.MANIFEST_FILENAME
    if not manifest_path.is_file():
        return []
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SkillError(f"物化清单无法读取：{manifest_path}（{exc}）") from exc
    manifest_vault = str(manifest.get("vault") or "").strip()
    if manifest_vault:
        try:
            if Path(manifest_vault).resolve() != root.resolve():
                return []
        except OSError:
            return []
    files = manifest.get("files") if isinstance(manifest.get("files"), dict) else {}
    groups: dict[str, dict[str, Any]] = {}
    for key, entry in sorted(files.items()):
        if not str(key).startswith("skills/") or not isinstance(entry, dict):
            continue
        target_path = target_base / key
        if not target_path.is_file():
            continue
        recorded = str(entry.get("sha256") or "")
        current = _sha_file(target_path)
        if recorded and current == recorded:
            continue
        vault_rel = str(entry.get("source") or "")
        if not vault_rel.startswith(SKILLS_RELDIR + "/"):
            continue
        vault_path = root / vault_rel
        group = _group_for_materialized(groups, root, software, vault_rel, target_base)
        if vault_path.is_file() and _sha_file(vault_path) == current:
            continue
        if not vault_path.is_file():
            group["conflicts"].append(f"金库文件不存在但工具副本被修改：{vault_rel}")
        elif recorded and _sha_file(vault_path) == recorded:
            _add_file(group, vault_rel, target_path, recorded, "update")
        else:
            group["conflicts"].append(f"金库与工具副本都已修改：{vault_rel}")
    skills_dir = target_base / "skills"
    for skill_dir in sorted(skills_dir.iterdir()) if skills_dir.is_dir() else []:
        if not skill_dir.is_dir() or not (skill_dir / "SKILL.md").is_file():
            continue
        source_rel = f"{SKILLS_RELDIR}/{skill_dir.name}"
        for file_path in _iter_files(skill_dir):
            rel = file_path.relative_to(skill_dir).as_posix()
            key = f"skills/{skill_dir.name}/{rel}"
            if key in files:
                continue
            vault_rel = f"{source_rel}/{rel}"
            vault_path = root / vault_rel
            group = _group_for_materialized(groups, root, software, vault_rel, target_base)
            if vault_path.is_file() and _sha_file(vault_path) == _sha_file(file_path):
                continue
            if vault_path.exists():
                group["conflicts"].append(f"工具副本新增文件与金库冲突：{vault_rel}")
            else:
                _add_file(group, vault_rel, file_path, "", "create")
    return [g for g in groups.values() if g["files"] or g["conflicts"]]


def _note_path_for_group(group: dict[str, Any]) -> Path:
    target_root = Path(group["target_root"])
    if group["kind"] == "install":
        return target_root / group["name"] / CHANGE_NOTE
    skills_root = target_root / "skills"
    skill_dir = skills_root / group["name"]
    if skill_dir.is_dir():
        return skill_dir / CHANGE_NOTE
    return skills_root / f"{CHANGE_NOTE_PREFIX}{group['name']}.json"


def _attach_change_note(group: dict[str, Any]) -> None:
    path = _note_path_for_group(group)
    note = skill_versions.read_change_note(path)
    group["note_path"] = str(path)
    group["note"] = note
    group["needs_record"] = not bool(note.get("complete"))
    missing = []
    if not note.get("reason"):
        missing.append("reason")
    if not note.get("scenario"):
        missing.append("scenario")
    group["missing_note_fields"] = missing


def pending_harvest(
    root: Path | str,
    *,
    targets: list[str] | None = None,
    softwares: list[str] | None = None,
) -> dict[str, Any]:
    """只扫描不回写：返回工具侧与清单不一致的技能修改，并附带模型便签。"""
    base = Path(root)
    groups: list[dict[str, Any]] = []
    for target_root in list_skill_targets(base, targets):
        groups.extend(_scan_install(base, target_root))
    # 物化目录只在调用方明确提供软件列表时扫描，避免测试或后台任务误扫真实用户目录。
    for software in sorted({str(item).strip() for item in (softwares or []) if str(item).strip()}):
        groups.extend(_scan_materialize(base, software))
    deduped: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for group in groups:
        key = (group["target_root"], group["name"])
        if key in seen:
            continue
        seen.add(key)
        _attach_change_note(group)
        deduped.append(group)
    return {"ok": True, "pending": deduped, "count": len(deduped)}


# 写便签与基准版本逻辑在 skill_versions.py，这里保留既有导入名。
write_skill_note = skill_versions.write_skill_note


def _update_skill_manifest_after_harvest(group: dict[str, Any]) -> None:
    target_root = Path(group["target_root"])
    if group["kind"] == "install":
        manifest = _load_skill_manifest(target_root)
        entries = manifest.get("skills") if isinstance(manifest.get("skills"), dict) else {}
        dest_dir = target_root / group["name"]
        entry = entries.get(group["name"]) if isinstance(entries.get(group["name"]), dict) else {}
        new_hash = _install_hash(dest_dir)
        entry["sha256"] = new_hash
        entry["revision"] = new_hash
        entry["version"] = skill_versions.read_skill_version(dest_dir / "SKILL.md")
        entry["files"] = _file_hashes(dest_dir)
        entry["harvested_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        entries[group["name"]] = entry
        manifest["skills"] = entries
        _save_skill_manifest(target_root, manifest)
        return
    from server.vault import materialize

    manifest_path = target_root / materialize.MANIFEST_FILENAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = manifest.get("files") if isinstance(manifest.get("files"), dict) else {}
    for item in group["files"]:
        target_path = Path(item["target_path"])
        rel_target = (target_path.relative_to(target_root)).as_posix()
        vault_rel = item["vault_rel"]
        files[rel_target] = {
            "source": vault_rel,
            "sha256": _sha_file(target_path),
            "size": target_path.stat().st_size,
            "written_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    manifest["files"] = files
    manifest["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = manifest_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(manifest_path)


def _archive_conflict(base: Path, stamp: str, group: dict[str, Any]) -> str:
    archive = base / "sync-conflicts" / f"skill-harvest-{stamp}" / group["name"]
    target_root = Path(group["target_root"])
    copied_any = False
    if group["kind"] == "install":
        source_dir = target_root / group["name"]
        if source_dir.is_dir():
            archive.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(source_dir, archive, dirs_exist_ok=True)
            copied_any = True
    else:
        skill_dir = target_root / "skills" / group["name"]
        flat_file = target_root / "skills" / f"{group['name']}.md"
        if skill_dir.is_dir():
            shutil.copytree(skill_dir, archive, dirs_exist_ok=True)
            copied_any = True
        elif flat_file.is_file():
            archive.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(flat_file, archive / flat_file.name)
            copied_any = True
    if not copied_any:
        for item in group["files"]:
            target_path = Path(item["target_path"])
            if target_path.is_file():
                dest = archive / target_path.name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(target_path, dest)
                copied_any = True
    return str(archive if copied_any else archive.parent)


def _change_meta_for_group(
    group: dict[str, Any],
    explicit_reason: str,
    explicit_scenario: str,
    explicit_source_tool: str,
) -> tuple[str, str, str]:
    note = group.get("note") or {}
    reason = explicit_reason or str(note.get("reason") or "")
    scenario = explicit_scenario or str(note.get("scenario") or "")
    source_tool = explicit_source_tool or str(note.get("source_tool") or "") or group["tool"]
    return reason, scenario, source_tool


def _missing_change_records(
    pending: list[dict[str, Any]],
    explicit_reason: str,
    explicit_scenario: str,
    explicit_source_tool: str,
) -> list[dict[str, Any]]:
    missing: list[dict[str, Any]] = []
    for group in pending:
        if group["conflicts"]:
            continue
        reason, scenario, _ = _change_meta_for_group(
            group, explicit_reason, explicit_scenario, explicit_source_tool
        )
        if reason and scenario:
            continue
        note = group.get("note") or {}
        fields = []
        if not reason:
            fields.append("reason")
        if not scenario:
            fields.append("scenario")
        missing.append({
            "name": group["name"],
            "tool": group["tool"],
            "note_path": group.get("note_path") or "",
            "missing_fields": fields,
            "note_error": note.get("error") or "",
        })
    return missing


def _harvest_single_group(
    base: Path,
    group: dict[str, Any],
    *,
    explicit_reason: str,
    explicit_scenario: str,
    source_tool: str,
    warnings: list[str],
) -> dict[str, Any]:
    """回传单个无冲突且便签齐全的技能修改，返回 imported 条目。"""
    from server.vault import changes, failures

    before: dict[str, str] = {}
    after: dict[str, str] = {}
    written_paths: list[str] = []
    for item in group["files"]:
        target_path = Path(item["target_path"])
        vault_path = base / item["vault_rel"]
        existed = vault_path.is_file()
        before[item["vault_rel"]] = _sha_file(vault_path) if existed else ""
        vault_path.parent.mkdir(parents=True, exist_ok=True)
        vault_path.write_bytes(target_path.read_bytes())
        after[item["vault_rel"]] = _sha_file(vault_path)
        written_paths.append(item["vault_rel"])
    _update_skill_manifest_after_harvest(group)
    action = "create" if all(not v for v in before.values()) else "update"
    group_reason, group_scenario, group_source = _change_meta_for_group(
        group, explicit_reason, explicit_scenario, source_tool
    )
    record = changes.record_change(
        base, targets=written_paths, reason=group_reason, scenario=group_scenario,
        action=action, source="tool_harvest", source_tool=group_source,
        before_hashes=before, after_hashes=after,
        notes=f"从工具侧技能副本自动收集：{group['tool']}",
    )
    note_path = group.get("note_path")
    cleanup_ok = True
    if note_path and Path(note_path).is_file():
        try:
            Path(note_path).unlink()
        except OSError as exc:
            cleanup_ok = False
            warnings.append(f"已回传但清理便签失败：{note_path}（{exc}）")
            failures.record_failure(
                base, source="skills", operation="harvest_note_cleanup",
                error_code="skill_note_cleanup_failed", category="model_fix",
                action_key=f"skill_note_cleanup:{group['tool']}:{group['name']}",
                targets=[group["name"]], retryable=True,
                message=f"技能「{group['name']}」已回传但便签未清理：{note_path}（{exc}）",
                next_actions=["删除残留便签文件，或确认权限后重新同步"],
                details={"note_path": note_path},
            )
    if cleanup_ok:
        failures.resolve_action_key(
            base, f"skill_note_cleanup:{group['tool']}:{group['name']}",
            resolution="残留便签已清理",
        )
    return {
        "name": group["name"], "tool": group["tool"], "targets": written_paths,
        "change_id": record["change_id"], "deleted_in_tool": group["deleted_in_tool"],
        "reason": group_reason, "scenario": group_scenario,
        "note_cleanup_ok": cleanup_ok,
    }


def _stale_version_reason(base: Path, group: dict[str, Any]) -> str:
    """回传前校验工具副本的基准版本/哈希是否仍与金库一致。"""
    base_revision = str(group.get("base_revision") or "")
    if not base_revision:
        return ""
    current = skill_versions.vault_skill_meta(base, group["name"])
    if not current or current["revision"] == base_revision:
        note = group.get("note") or {}
        note_base = str(note.get("base_revision") or "")
        if note_base and note_base != base_revision:
            return f"便签基准版本不匹配：便签 r{note_base[:8]}，工具基线 r{base_revision[:8]}"
        return ""
    base_version = str(group.get("base_version") or skill_versions.DEFAULT_VERSION)
    return (
        f"技能基准版本已过期：工具副本基于 v{base_version}/r{base_revision[:8]}，"
        f"金库当前 v{current['version']}/r{current['revision'][:8]}"
    )


def _harvest_conflict_item(
    group: dict[str, Any],
    version_mismatch: bool,
) -> tuple[dict[str, Any], str, str]:
    error_code = "skill_version_mismatch" if version_mismatch else "skill_harvest_conflict"
    key_prefix = "skill_version_mismatch" if version_mismatch else "skill_conflict"
    return (
        {
            "error_code": error_code,
            "action_key": f"{key_prefix}:{group['tool']}:{group['name']}",
            "category": "model_fix" if version_mismatch else "human_action",
            "next_actions": (
                ["用 harness skill install 更新工具副本后重新修改并写便签",
                 f"harness skill versions 核对 {group['name']} 版本"]
                if version_mismatch else
                ["打开冲突归档并合并后重新同步", f"harness skill pending 查看 {group['tool']}/{group['name']}"]
            ),
        },
        error_code,
        f"{key_prefix}:{group['tool']}:{group['name']}",
    )


def _resolve_other_harvest_failures(base: Path, tool: str, name: str, keep_key: str) -> None:
    """同一技能状态切换时关闭旧失败项，避免缺便签/冲突等键并存造成重复报错。"""
    from server.vault import failures as failure_store

    for prefix in (
        "skill_missing_note", "skill_harvest_conflict",
        "skill_version_mismatch", "skill_harvest_failed",
        "skill_conflict", "skill_note_cleanup",
    ):
        key = f"{prefix}:{tool}:{name}"
        if key != keep_key:
            failure_store.resolve_action_key(
                base, key, resolution=f"技能「{name}」状态已更新，旧失败项关闭",
            )


def _resolve_cleaned_note_failures(base: Path) -> None:
    """残留便签已不存在时关闭对应的清理失败项，避免问题恢复后失败收件箱永久残留。"""
    from server.vault import failures as failure_store

    listing = failure_store.list_failures(base, source="skills")
    for item in listing.get("items") or []:
        key = str(item.get("action_key") or "")
        if not key.startswith("skill_note_cleanup:"):
            continue
        note_path = str((item.get("details") or {}).get("note_path") or "")
        if note_path and not Path(note_path).is_file():
            failure_store.resolve_action_key(base, key, resolution="残留便签已不存在")


def harvest_skill_changes(
    root: Path | str,
    *,
    reason: str = "",
    scenario: str = "",
    targets: list[str] | None = None,
    softwares: list[str] | None = None,
    source_tool: str = "",
    dry_run: bool = False,
) -> dict[str, Any]:
    """把工具侧技能副本改动回写金库；原因/场景优先读取模型便签，显式参数可兜底。"""
    from server.vault import changes

    base = Path(root)
    scan = pending_harvest(base, targets=targets, softwares=softwares)
    if not scan.get("ok"):
        return scan
    pending = scan["pending"]
    if not pending:
        _resolve_cleaned_note_failures(base)
        return {"ok": True, "pending": [], "imported": [], "conflicts": [], "change_ids": [], "message": "未发现工具侧技能修改"}
    explicit_reason = str(reason or "").strip()
    explicit_scenario = str(scenario or "").strip()
    if bool(explicit_reason) != bool(explicit_scenario):
        return {
            "ok": False, "needs_record": True, "pending": pending, "imported": [],
            "conflicts": [], "change_ids": [], "missing_records": [],
            "message": "显式传入的变更原因和触发场景必须同时提供；留空则自动读取模型便签",
        }
    missing_all = _missing_change_records(pending, explicit_reason, explicit_scenario, source_tool)
    if dry_run:
        return {
            "ok": not missing_all, "dry_run": True, "pending": pending, "imported": [],
            "conflicts": [], "change_ids": [], "missing_records": missing_all,
            "failures": [], "message": "仅预演，未写入金库",
        }
    from server.vault import failures as failure_store

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    imported: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    missing_records: list[dict[str, Any]] = []
    failure_items: list[dict[str, Any]] = []
    change_ids: list[str] = []
    warnings: list[str] = []
    for group in pending:
        name, tool = group["name"], group["tool"]
        version_reason = "" if group["conflicts"] else _stale_version_reason(base, group)
        if group["conflicts"] or version_reason:
            archive = _archive_conflict(base, stamp, group)
            reasons = group["conflicts"] or [version_reason]
            conflicts.append({"name": name, "tool": tool, "reasons": reasons, "archive": archive})
            meta, error_code, key = _harvest_conflict_item(group, bool(version_reason))
            rec = failure_store.record_failure(
                base, source="skills", operation="harvest", error_code=error_code,
                category=meta["category"], action_key=meta["action_key"], targets=[name],
                message=(
                    f"技能「{name}」在工具 {tool} 中与金库版本冲突（{error_code}），已归档到 {archive}"
                    if version_reason else
                    f"技能「{name}」在工具 {tool} 中的修改与金库版本冲突，已归档到 {archive}"
                ),
                next_actions=meta["next_actions"],
                details={"archive": archive, "reasons": reasons},
            )
            failure_items.append({"name": name, "tool": tool, "action_key": key, "error_id": rec["id"], "error_code": error_code})
            _resolve_other_harvest_failures(base, tool, name, key)
            continue
        missing = _missing_change_records([group], explicit_reason, explicit_scenario, source_tool)
        if missing:
            item = missing[0]
            missing_records.append(item)
            key = f"skill_missing_note:{tool}:{name}"
            message = f"技能「{name}」（{tool}）有未回传修改，但缺少变更原因/场景便签：{item.get('note_path') or '未找到便签'}"
            rec = failure_store.record_failure(
                base, source="skills", operation="harvest", error_code="skill_missing_change_note",
                category="model_fix", action_key=key, targets=[name],
                message=message,
                next_actions=[
                    "模型调用 skill_record_change 写入原因和触发场景（或 harness skill note）",
                    "重新运行同步或 harness skill harvest，客户端会自动读取便签并回传",
                ],
                details={"note_path": item.get("note_path"), "missing_fields": item.get("missing_fields"), "note_error": item.get("note_error")},
            )
            failure_items.append({"name": name, "tool": tool, "action_key": key, "error_id": rec["id"], "error_code": "skill_missing_change_note"})
            _resolve_other_harvest_failures(base, tool, name, key)
            continue
        try:
            item = _harvest_single_group(
                base, group, explicit_reason=explicit_reason, explicit_scenario=explicit_scenario,
                source_tool=source_tool, warnings=warnings,
            )
        except Exception as exc:  # noqa: BLE001 - 单技能失败持久化后继续处理其余技能
            key = f"skill_harvest_failed:{tool}:{name}"
            rec = failure_store.record_failure(
                base, source="skills", operation="harvest", error_code="skill_harvest_failed",
                category="model_fix", action_key=key, targets=[name], retryable=True,
                message=f"技能「{name}」（{tool}）回传失败：{exc}",
                next_actions=["查看失败详情并修复对应文件权限/格式后重新同步"],
                details={"error": type(exc).__name__, "group": {"name": name, "tool": tool, "files": [f.get("vault_rel") for f in group.get("files", [])]}},
            )
            failure_items.append({"name": name, "tool": tool, "action_key": key, "error_id": rec["id"], "error_code": "skill_harvest_failed"})
            _resolve_other_harvest_failures(base, tool, name, key)
            continue
        change_ids.append(item["change_id"])
        imported.append(item)
        prefixes = (
            "skill_missing_note", "skill_harvest_conflict",
            "skill_version_mismatch", "skill_harvest_failed",
            "skill_conflict",
        )
        if item.get("note_cleanup_ok", True):
            prefixes = (*prefixes, "skill_note_cleanup")
        for prefix in prefixes:
            failure_store.resolve_action_key(base, f"{prefix}:{tool}:{name}", resolution=f"技能「{name}」已成功回传")
    _resolve_cleaned_note_failures(base)
    ok = not conflicts and not missing_records and not failure_items
    message = f"已回传 {len(imported)} 个技能修改"
    if missing_records:
        message += f"，{len(missing_records)} 个缺少变更便签（已记录失败，等待模型补写）"
    if conflicts:
        message += f"，{len(conflicts)} 个冲突待处理"
    if failure_items:
        message += f"，{len(failure_items)} 条失败已写入收件箱"
    return {
        "ok": ok, "needs_record": bool(missing_records), "pending": pending,
        "imported": imported, "conflicts": conflicts, "change_ids": change_ids,
        "missing_records": missing_records, "failures": failure_items,
        "warnings": warnings, "message": message,
    }


__all__ = [
    "CHANGE_NOTE",
    "LOCAL_TARGET_REGISTRY",
    "SKILLS_MANIFEST",
    "SKILLS_RELDIR",
    "SkillError",
    "SkillInfo",
    "harvest_skill_changes",
    "install_skill",
    "list_skill_targets",
    "list_skills",
    "pending_harvest",
    "skill_status",
    "write_skill_note",
]
