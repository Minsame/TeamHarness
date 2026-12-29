"""内置种子规则包的加载与幂等导入。

职责：
- 从 `seed_assets/<pack>/rules/*.md` 读取带 frontmatter 的种子规则
- 通过 `assets.add_asset` 写入当前 vault，自动分配 Rxxx 编号并刷新图谱
- 按 frontmatter 的 `seed_id` 识别已导入规则，重复执行不新增

不负责：
- 生成或编辑种子内容（由仓库内数据文件维护）
- 覆盖或改写已存在的规则（已导入即跳过）
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from server.vault import assets
from server.vault.asset_meta import split_frontmatter

DEFAULT_PACK = "baseline"
_SEED_ROOT = Path(__file__).resolve().parent / "seed_assets"
_PACK_REQUIRED = ("seed_id", "title", "category")


class SeedImportError(ValueError):
    """种子包不存在、命名非法或种子文件格式不完整。"""


def _rules_dir(pack: str) -> Path:
    name = str(pack or "").strip()
    if not name or name in (".", "..") or any(ch in name for ch in ("/", "\\", ":", "\0")):
        raise SeedImportError(f"种子包名不合法：{pack!r}")
    folder = _SEED_ROOT / name / "rules"
    if not folder.is_dir():
        raise SeedImportError(f"种子包不存在或缺少 rules 目录：{folder}")
    return folder


def load_seed_rules(pack: str = DEFAULT_PACK) -> list[dict[str, Any]]:
    """读取并校验一个种子包的全部规则，按文件名排序返回。"""
    folder = _rules_dir(pack)
    rules: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in sorted(folder.glob("*.md")):
        raw = path.read_text(encoding="utf-8")
        meta, body = split_frontmatter(raw)
        missing = [key for key in _PACK_REQUIRED if not str(meta.get(key) or "").strip()]
        if missing:
            raise SeedImportError(f"种子文件缺少字段 {','.join(missing)}：{path.name}")
        seed_id = str(meta["seed_id"]).strip()
        if seed_id in seen:
            raise SeedImportError(f"种子 seed_id 重复：{seed_id}")
        if not body.strip():
            raise SeedImportError(f"种子正文为空：{path.name}")
        seen.add(seed_id)
        rules.append({"path": path.name, "meta": meta, "body": body.strip()})
    if not rules:
        raise SeedImportError(f"种子包为空：{folder}")
    return rules


def _existing_seed_ids(root: Path) -> dict[str, str]:
    """扫描 vault 现有规则，返回已导入 seed_id -> 资产 ID。"""
    result: dict[str, str] = {}
    folder = root / "harness" / "rules"
    if not folder.is_dir():
        return result
    for path in sorted(folder.glob("*.md")):
        try:
            meta, _body = split_frontmatter(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
        seed_id = str(meta.get("seed_id") or "").strip()
        if seed_id and seed_id not in result:
            result[seed_id] = path.stem
    return result


def _import_one(base: Path, rule: dict[str, Any], existing: dict[str, str]) -> tuple[dict[str, Any], str, str]:
    """导入单条种子规则，返回 (结果项, 状态, 警告)。"""
    meta = rule["meta"]
    seed_id = str(meta["seed_id"]).strip()
    title = str(meta["title"]).strip()
    if seed_id in existing:
        item = {"seed_id": seed_id, "asset_id": existing[seed_id], "title": title,
                "status": "skipped", "reason": "already_imported"}
        return item, "skipped", ""
    try:
        result = assets.add_asset(
            base,
            "rule",
            rule["body"],
            title=title,
            category=str(meta.get("category") or "").strip(),
            tags=list(meta.get("tags") or []),
            aliases=list(meta.get("aliases") or []),
            scope=list(meta.get("scope") or []),
            status=str(meta.get("status") or "inferred"),
            confidence=meta.get("confidence"),
            evidence_notes=list(meta.get("evidence_notes") or []),
            source=str(meta.get("source") or "seed"),
            extra_meta={"seed_id": seed_id},
        )
    except (assets.AssetWriteError, OSError, ValueError) as exc:
        item = {"seed_id": seed_id, "asset_id": "", "title": title,
                "status": "error", "error": str(exc)}
        return item, "error", ""

    created = bool(result.get("created"))
    asset_id = str(result.get("asset_id") or "")
    item = {"seed_id": seed_id, "asset_id": asset_id,
            "title": str(result.get("title") or title),
            "status": "created" if created else "skipped",
            "path": str(result.get("path") or "")}
    warning = f"{seed_id}: {result['warning']}" if result.get("warning") else ""
    if not created:
        item["reason"] = "duplicate_body"
        if asset_id:
            try:
                assets.update_asset_meta(base / item["path"], {"seed_id": seed_id})
                existing[seed_id] = asset_id
            except (assets.AssetWriteError, OSError, ValueError) as exc:
                warning = f"{seed_id}: 补记 seed_id 失败：{exc}"
    return item, item["status"], warning


def import_seed_pack(root: Path | str, *, pack: str = DEFAULT_PACK) -> dict[str, Any]:
    """把种子包规则幂等导入 vault，返回逐条结果与汇总计数。"""
    base = Path(root)
    if not base.is_dir():
        raise SeedImportError(f"vault 目录不存在：{base}")
    if not (base / "harness").is_dir():
        raise SeedImportError(f"vault 尚未初始化骨架：{base}")
    rules = load_seed_rules(pack)
    existing = _existing_seed_ids(base)
    items: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    warnings: list[str] = []
    counts = {"created": 0, "skipped": 0, "error": 0}

    for rule in rules:
        item, status, warning = _import_one(base, rule, existing)
        items.append(item)
        counts[status] += 1
        if status == "error":
            errors.append({"seed_id": item["seed_id"], "error": item.get("error", "")})
        if warning:
            warnings.append(warning)

    return {
        "pack": pack,
        "total": len(rules),
        "created": counts["created"],
        "skipped": counts["skipped"],
        "failed": counts["error"],
        "errors": errors,
        "warnings": warnings,
        "items": items,
    }


__all__ = [
    "DEFAULT_PACK",
    "SeedImportError",
    "import_seed_pack",
    "load_seed_rules",
]