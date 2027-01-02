"""把 vault 里的 harness 物化到本机 coding 软件的记忆目录。

这是「换机后立刻能用」的关键一步：仓库里有规则，但 Trae / Claude Code / Cursor
读的是各自固定位置的记忆目录。物化就是把 `harness/<分区>/*.md` 复制过去。

三条硬规则（都为了不破坏用户已有的东西）：
1. **默认不覆盖**：本机已存在同名文件且内容不同 → 记为 `conflict` 并保留本机版本。
2. **只认自己写的文件**：每个目标目录留一份 `.harness-manifest.json`，记录来源与哈希；
   没有 manifest 佐证的文件不参与覆盖，避免误伤用户手写内容。
3. **dry_run 可完整预演**：不落任何字节，只返回将要发生的动作，便于先看一眼再执行。

与旧 `server/client/mapping.py` 的差异：旧映射假设「仓库根 = 记忆目录根」，
这里两者分离（vault 一个位置，软件目录另一个位置），所以不复用旧映射表，
直接按 `coding_adapters.SOFTWARE_FINGERPRINTS` 里声明的 `memory` 模板解析。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from server.coding_adapters.fingerprints import SOFTWARE_FINGERPRINTS, resolve_path
from server.vault import host_slots
from server.vault.layout import HARNESS_SECTIONS

# 目标目录里记录「我们写过什么」的清单文件名
MANIFEST_FILENAME = ".harness-manifest.json"

# 物化时在记忆目录下再建一层，避免和软件自带的文件混在一起
TARGET_SUBDIR = "harness"

# 动作类型：copied 已写入 / skipped 无需处理 / private-skipped 宿主私有槽位保留 /
# conflict 有冲突未写入 / error 无法处理
ACTION_COPIED = "copied"
ACTION_SKIPPED = "skipped"
ACTION_PRIVATE = "private-skipped"
ACTION_CONFLICT = "conflict"
ACTION_ERROR = "error"


def _utcnow_iso() -> str:
    """统一 ISO 时间（与 profile 保持同样的格式，便于比对）。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256(path: Path) -> str:
    """计算文件内容哈希；读取失败返回空字符串（由调用方按 conflict 处理）。"""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


@dataclass
class MaterializeAction:
    """单个文件的物化动作。"""

    software: str
    source: str  # 源文件相对 vault 的路径
    target: str  # 目标绝对路径（字符串，便于 CLI 直接展示）
    action: str  # copied / skipped / private-skipped / conflict / error
    detail: str = ""


@dataclass
class MaterializeReport:
    """一次物化的汇总。"""

    softwares: list[str] = field(default_factory=list)
    actions: list[MaterializeAction] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    # 提示类信息（如「仓库还没有资产」），不影响成败
    notes: list[str] = field(default_factory=list)
    dry_run: bool = False

    def counts(self) -> dict[str, int]:
        """按动作类型统计，用于 CLI 一行摘要。"""
        tally = {
            ACTION_COPIED: 0,
            ACTION_SKIPPED: 0,
            ACTION_PRIVATE: 0,
            ACTION_CONFLICT: 0,
            ACTION_ERROR: 0,
        }
        for item in self.actions:
            tally[item.action] = tally.get(item.action, 0) + 1
        return tally

    @property
    def ok(self) -> bool:
        """无 error 且无冲突即视为成功（冲突是提示而非失败）。"""
        return not self.errors and self.counts().get(ACTION_ERROR, 0) == 0

    def to_dict(self) -> dict[str, Any]:
        """结构化输出（CLI --json 用）。"""
        return {
            "dry_run": self.dry_run,
            "softwares": self.softwares,
            "counts": self.counts(),
            "errors": self.errors,
            "notes": self.notes,
            "actions": [
                {
                    "software": a.software,
                    "source": a.source,
                    "target": a.target,
                    "action": a.action,
                    "detail": a.detail,
                }
                for a in self.actions
            ],
        }


def memory_root_for(software: str) -> Path | None:
    """解析某款软件的记忆目录根。

    `memory` 为 None（如 aider 没有记忆目录）时返回 None，由调用方跳过。
    """
    fingerprint = SOFTWARE_FINGERPRINTS.get(software)
    if not fingerprint:
        return None
    template = fingerprint.get("memory")
    if not template:
        return None
    return resolve_path(str(template))


def detect_softwares(*, registry: Any | None = None) -> list[str]:
    """探测本机已安装的 coding 软件名列表。

    Args:
        registry: 可注入 `CodingSoftwareRegistry` 实例；None 时现场构造，
                  测试可传假对象避免依赖真实目录。

    Returns:
        按名字排序的软件标识列表（命中指纹的才返回）。
    """
    if registry is None:
        from server.coding_adapters.registry import CodingSoftwareRegistry

        registry = CodingSoftwareRegistry()
    discovered = registry.discover_installed()
    names = sorted({item.name for item in discovered})
    return names


def _skill_package_files(skill_dir: Path) -> list[Path]:
    """列出目录式 Skill 的全部文件：包含 SKILL.md 及脚本、参考等附件。"""
    files: list[Path] = []
    for path in sorted(skill_dir.rglob("*")):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(skill_dir).parts
        if any(part.startswith(".") or part == "__pycache__" for part in rel_parts):
            continue
        if path.suffix.lower() in {".pyc", ".pyo"}:
            continue
        files.append(path)
    return files


def _skill_slot(section: str, rel_source_in_section: Path) -> str:
    """从 skills 分区的相对路径取槽位名；非 skills 分区返回空串。

    目录式 `demo-skill/SKILL.md` 取首段 `demo-skill`；平铺 `vault-curation.md`
    取去扩展名的文件名。
    """
    if section != "skills":
        return ""
    parts = rel_source_in_section.parts
    if len(parts) > 1:
        return parts[0]
    return rel_source_in_section.stem


def harness_files(root: Path | str) -> list[tuple[str, Path]]:
    """列出 vault 内全部待物化的 harness 文件。

    候选资产（status: candidate 且带 origin_device）只在提交它的本机物化，
    其它设备默认过滤，避免未经服务端验收的候选扩散到别处。
    除根级 `*.md` 资产外，也支持 `skills/<name>/SKILL.md` 目录式 Skill，
    会连同其 references / scripts 等附件一并物化。

    Returns:
        [(分区名, 绝对路径)]，按分区、文件名排序，保证多次运行顺序稳定。
    """
    from server.vault import rule_events
    from server.vault.asset_meta import meta_fields, split_frontmatter

    base = Path(root)
    results: list[tuple[str, Path]] = []
    device_id: str | None = None
    for section in HARNESS_SECTIONS:
        section_dir = base / "harness" / section
        # glob 前先 is_dir 短路，避免异常路径抛错
        if not section_dir.is_dir():
            continue
        flat_files = sorted(
            p
            for p in section_dir.glob("*.md")
            if p.is_file()
            and not (section == "skills" and p.name.lower() == "readme.md")
        )
        for path in flat_files:
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                text = ""
            if text:
                meta, _body = split_frontmatter(text)
                fields = meta_fields(text)
                if fields["status"] == "candidate" and meta.get("origin_device"):
                    if device_id is None:
                        device_id = rule_events.read_device_id_for_vault(base)
                    if not rule_events.candidate_visible_locally(
                        "candidate",
                        str(meta.get("origin_device") or ""),
                        device_id=device_id,
                    ):
                        continue
            results.append((section, path))
        if section == "skills":
            for entry in sorted(section_dir.iterdir()):
                if entry.is_dir() and (entry / "SKILL.md").is_file():
                    for path in _skill_package_files(entry):
                        results.append((section, path))
    return results


def _managed_manifest_path(target_harness_dir: Path) -> Path:
    """目标记忆目录里清单文件的位置。"""
    return target_harness_dir / MANIFEST_FILENAME


def _load_manifest(path: Path) -> dict[str, Any]:
    """读取已有清单；损坏时返回空字典（不阻断物化）。"""
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_manifest(
    path: Path,
    *,
    vault_root: Path,
    account: str,
    software: str,
    managed: dict[str, Any],
) -> None:
    """写清单（原子替换，防止并发读到半个 JSON）。"""
    payload: dict[str, Any] = {
        "vault": str(vault_root),
        "account": account,
        "software": software,
        "updated_at": _utcnow_iso(),
        "files": managed,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    tmp.replace(path)


def _materialize_one(
    *,
    software: str,
    root: Path,
    files: Iterable[tuple[str, Path]],
    force: bool,
    dry_run: bool,
    account: str,
    report: MaterializeReport,
) -> None:
    """把一款软件的 harness 全部物化，并把动作追加进 report。"""
    mem_root = memory_root_for(software)
    if mem_root is None:
        # 没有记忆目录的软件（aider）：明确记录，不静默跳过
        report.actions.append(
            MaterializeAction(
                software=software,
                source="",
                target="",
                action=ACTION_ERROR,
                detail="该软件没有记忆目录约定，无法物化；可用 MCP 接入代替",
            )
        )
        return

    target_base = mem_root / TARGET_SUBDIR
    manifest_path = _managed_manifest_path(target_base)
    previous = _load_manifest(manifest_path)
    previous_files = previous.get("files") or {}
    if not isinstance(previous_files, dict):
        previous_files = {}
    managed: dict[str, Any] = {}
    private_existing: dict[str, bool] = {}

    for section, source_path in files:
        rel_source = str(source_path.relative_to(root)).replace("\\", "/")
        try:
            rel_source_in_section = source_path.relative_to(root / "harness" / section)
        except ValueError:
            rel_source_in_section = Path(source_path.name)
        target_path = target_base / section / rel_source_in_section
        rel_target = f"{section}/{rel_source_in_section.as_posix()}"

        source_hash = _sha256(source_path)
        if not source_hash:
            report.actions.append(
                MaterializeAction(
                    software=software,
                    source=rel_source,
                    target=str(target_path),
                    action=ACTION_ERROR,
                    detail="读取源文件失败",
                )
            )
            continue

        slot = _skill_slot(section, rel_source_in_section)
        private_source = host_slots.lookup_slot(root, software, slot) if slot else None
        if private_source is not None:
            is_directory = len(rel_source_in_section.parts) > 1
            private_key = f"{section}/{slot}"
            if private_key not in private_existing:
                private_root = target_base / section / slot
                private_existing[private_key] = (
                    private_root.is_dir() if is_directory else private_root.is_file()
                )
            if private_existing[private_key]:
                # 宿主侧原本已有专有版本（在本次物化写入前判定）：保留它，公库同名件不覆盖，也不计入托管清单。
                # 目标缺失时不跳过，回退物化公库件作为兜底。
                lineage = f"（公库血缘：{private_source}）" if private_source else ""
                report.actions.append(
                    MaterializeAction(
                        software=software,
                        source=rel_source,
                        target=str(target_path),
                        action=ACTION_PRIVATE,
                        detail=f"宿主私有槽位，保留专有版本{lineage}",
                    )
                )
                continue

        exists = target_path.is_file()
        target_hash = _sha256(target_path) if exists else ""

        # 判定顺序：不存在 → 直接复制；内容一致 → 跳过；不一致 → 冲突/覆盖
        if not exists:
            action = ACTION_COPIED
            detail = ""
        elif target_hash == source_hash:
            action = ACTION_SKIPPED
            detail = "内容一致"
        else:
            # 只有「我们写过的文件」或显式 --force 才允许覆盖
            was_managed = rel_target in previous_files
            if force or (was_managed and not _user_edited(target_path, previous_files.get(rel_target))):
                action = ACTION_COPIED
                detail = "覆盖本机旧版本" if was_managed else "按 --force 覆盖"
            else:
                action = ACTION_CONFLICT
                detail = "本机已存在且内容不同，已保留本机版本（--force 可覆盖）"

        if action == ACTION_COPIED and not dry_run:
            target_path.parent.mkdir(parents=True, exist_ok=True)
            if exists:
                # 覆盖前留一份同目录备份，给用户反悔的机会
                backup = target_path.with_suffix(target_path.suffix + ".bak")
                try:
                    backup.write_bytes(target_path.read_bytes())
                except OSError:
                    # 备份失败不阻断主流程，但要在 report 里留下痕迹
                    report.errors.append(f"备份失败：{target_path}")
            target_path.write_bytes(source_path.read_bytes())

        managed[rel_target] = {
            "source": rel_source,
            "sha256": source_hash,
            "size": source_path.stat().st_size if source_path.exists() else 0,
            "written_at": _utcnow_iso(),
        }
        report.actions.append(
            MaterializeAction(
                software=software,
                source=rel_source,
                target=str(target_path),
                action=action,
                detail=detail,
            )
        )

    if not dry_run:
        _write_manifest(
            manifest_path,
            vault_root=root,
            account=account,
            software=software,
            managed=managed,
        )


def _user_edited(target_path: Path, previous_entry: Any) -> bool:
    """判断本机文件是否在「我们上次写入之后」被改过。

    清单里存的是我们写下的哈希；当前内容与它不一致 → 说明用户动过，
    此时**不允许**静默覆盖（哪怕它是我们写过的文件）。
    """
    if not isinstance(previous_entry, dict):
        return False
    recorded = str(previous_entry.get("sha256") or "")
    if not recorded:
        return False
    return _sha256(target_path) != recorded


def materialize(
    root: Path | str,
    *,
    account: str = "",
    softwares: Iterable[str] | None = None,
    force: bool = False,
    dry_run: bool = False,
) -> MaterializeReport:
    """把 vault 的 harness 物化到本机各 coding 软件记忆目录。

    Args:
        root: vault 仓库根。
        account: 归属账号，仅写进清单便于排查（不参与判定）。
        softwares: 指定软件名列表；None 时自动探测本机已安装的软件。
        force: 允许覆盖本机内容不同的同名文件（仍会先写 .bak 备份）。
        dry_run: 只预演，不写任何文件。

    Returns:
        MaterializeReport：逐文件的动作 + 汇总。
    """
    base = Path(root)
    report = MaterializeReport(dry_run=dry_run)

    if softwares is None:
        targets = detect_softwares()
    else:
        targets = sorted({str(s).strip() for s in softwares if str(s).strip()})

    report.softwares = targets

    files = harness_files(base)
    if not files:
        # 空仓库是正常状态（刚 init 还没写规则），只提示不作为失败
        report.notes.append("vault 里没有任何 harness 文件可物化（harness/<分区> 为空）")
        return report

    for software in targets:
        _materialize_one(
            software=software,
            root=base,
            files=files,
            force=force,
            dry_run=dry_run,
            account=account,
            report=report,
        )
    return report


__all__ = [
    "ACTION_COPIED",
    "ACTION_CONFLICT",
    "ACTION_ERROR",
    "ACTION_PRIVATE",
    "ACTION_SKIPPED",
    "MANIFEST_FILENAME",
    "MaterializeAction",
    "MaterializeReport",
    "TARGET_SUBDIR",
    "detect_softwares",
    "harness_files",
    "materialize",
    "memory_root_for",
]
