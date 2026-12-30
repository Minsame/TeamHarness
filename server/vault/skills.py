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

SKILLS_RELDIR = "harness/skills"
SKILLS_MANIFEST = ".harness-skills.json"
_IGNORED_PARTS = {"__pycache__", ".git", ".DS_Store"}


class SkillError(ValueError):
    """技能不存在、名称非法或安装冲突。"""


@dataclass(frozen=True)
class SkillInfo:
    name: str
    kind: str
    path: Path
    description: str

    def to_dict(self) -> dict[str, str]:
        return {
            "name": self.name,
            "kind": self.kind,
            "path": str(self.path),
            "description": self.description,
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
                )
        elif item.is_file() and item.suffix.lower() == ".md":
            found[item.name[:-3]] = SkillInfo(
                name=item.name[:-3],
                kind="file",
                path=item,
                description=_description_of(item),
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


def install_skill(
    root: Path | str,
    name: str,
    target: Path | str,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """把技能安装到 `target/<name>/`；内容相同跳过，不同且未 force 时报冲突。"""
    base = Path(root)
    clean_name = _safe_name(name)
    if not str(target or "").strip():
        raise SkillError("缺少安装目标目录 target")
    kind, source = _resolve_source(base, clean_name)
    target_root = Path(target)
    dest_dir = target_root / clean_name
    if kind == "directory":
        pairs = [
            (path, dest_dir / path.relative_to(source))
            for path in _iter_files(source)
        ]
    else:
        pairs = [(source, dest_dir / "SKILL.md")]

    conflicts: list[str] = []
    for src, dest in pairs:
        if dest.is_file() and dest.read_bytes() != src.read_bytes():
            conflicts.append(str(dest.relative_to(target_root)).replace("\\", "/"))
    if conflicts and not force:
        raise SkillError(
            f"目标已存在不同内容：{', '.join(conflicts[:5])}（确认覆盖请加 --force）"
        )

    copied = 0
    skipped = 0
    for src, dest in pairs:
        if dest.is_file() and dest.read_bytes() == src.read_bytes():
            skipped += 1
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        copied += 1
    content_hash = _install_hash(dest_dir)
    manifest = _load_skill_manifest(target_root)
    entries = manifest.get("skills") if isinstance(manifest.get("skills"), dict) else {}
    entries[clean_name] = {
        "source": str(source),
        "sha256": content_hash,
        "installed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    manifest["vault"] = str(base)
    manifest["skills"] = entries
    _save_skill_manifest(target_root, manifest)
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
            "target": str(dest_dir),
            "recorded_sha256": str((entries.get(info.name) or {}).get("sha256") or ""),
            "current_sha256": _install_hash(dest_dir) if dest_dir.is_dir() else "",
        })
    return {"ok": counts["drift"] == 0, "target": str(target_root), "counts": counts, "skills": items}


__all__ = [
    "SKILLS_MANIFEST",
    "SKILLS_RELDIR",
    "SkillError",
    "SkillInfo",
    "install_skill",
    "list_skills",
    "skill_status",
]
