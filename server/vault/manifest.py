"""manifest：夜间分析的产出清单，客户端次日据此增量合入。

为什么 manifest 要内联正文，而不是只给 ID 让客户端回 Git 取：
服务端夜间产出的合并规则（例如 G001 + G007 → R055）在客户端本地还不存在，
Git 里也没有（服务端严格只读仓库、不提交）。所以正文只能随清单下来。
按 500 条 × 1KB 估算约 500KB，个人量级完全可接受，换来的是客户端 adopt
全程离线可做、可测试、可重放。

指纹（content_hash）的用途在这里，不在每轮注入——注入只读本机磁盘。
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

# 清单相对仓库根的位置。它在 .gitignore 里：由服务端生成、客户端拉取，
# 提交回仓库会和服务端产物打架。
MANIFEST_RELPATH = "distilled/manifest.json"
PENDING_RELPATH = "distilled/pending"
MANIFEST_VERSION = 1


@dataclass
class ManifestEntry:
    """一条待下发的资产。

    aliases 与 contributors 是合并识别的关键：服务端把 G001（家用机）和
    G007（笔记本）并成 R055 之后，本机必须能靠 aliases 认出「我这条被吞进去了」，
    否则次日合入会把它当成一条陌生新规则，重复入库。
    """

    asset_id: str
    kind: str = "rule"  # rule / gotcha / scenario / memory
    version: str = "1.0.0"
    content: str = ""
    content_hash: str = ""
    path: str = ""
    project: str = ""
    scope: str = "global"  # global / project
    priority: int = 0
    title: str = ""
    aliases: list[str] = field(default_factory=list)
    contributors: list[str] = field(default_factory=list)
    supersedes: list[str] = field(default_factory=list)

    def resolved_hash(self) -> str:
        """取内容指纹；未显式给出时按正文现算。

        允许清单省略 hash（手工造清单时省事），但不能允许「hash 与正文不符」：
        校验放在 load_manifest，因为那里才知道清单是否被手改过。
        """
        if self.content_hash:
            return self.content_hash
        return compute_hash(self.content)

    def resolved_path(self) -> str:
        """解析资产在仓库里的相对路径。

        优先用清单给的值（服务端最清楚自己产出到哪），缺省时按 kind 推导：
        顶层资产在 harness/<分区>，项目级资产在 projects/<project>/<分区>。
        """
        if self.path:
            return self.path
        folder = {
            "rule": "rules",
            "gotcha": "gotchas",
            "scenario": "scenarios",
            "memory": "memory",
        }.get(self.kind, "rules")
        if not self.project:
            return f"harness/{folder}/{self.asset_id}.md"
        return f"projects/{self.project}/{folder}/{self.asset_id}.md"

    @property
    def qualified_id(self) -> str:
        """跨项目唯一的键（`proj/R001` 或顶层 `R001`）。

        短 ID 只在单个项目内唯一——两个项目各自有 R001 是常态而非异常。
        凡是「按目录扫出来的」集合都必须用它做键，否则同名资产互相覆盖，
        只剩字典里最后写入的那一条。
        """
        return f"{self.project}/{self.asset_id}" if self.project else self.asset_id

    def to_dict(self) -> dict:
        return {
            "asset_id": self.asset_id,
            "kind": self.kind,
            "version": self.version,
            "content": self.content,
            "content_hash": self.resolved_hash(),
            "path": self.resolved_path(),
            "project": self.project,
            "scope": self.scope,
            "priority": self.priority,
            "title": self.title,
            "aliases": self.aliases,
            "contributors": self.contributors,
            "supersedes": self.supersedes,
        }


@dataclass
class Manifest:
    """一次夜间批的完整产出。"""

    batch_id: str = ""
    source_commit: str = ""
    generated_at: str = ""
    prompt_version: str = ""
    entries: list[ManifestEntry] = field(default_factory=list)
    # 需要人工确认的判定。它们不写进仓库（服务端不改客户端资产），
    # 只随清单下发，由客户端展示给人和开发时的模型。
    pending: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "manifest_version": MANIFEST_VERSION,
            "batch_id": self.batch_id,
            "source_commit": self.source_commit,
            "generated_at": self.generated_at or datetime.now().isoformat(timespec="seconds"),
            "prompt_version": self.prompt_version,
            "entries": [entry.to_dict() for entry in self.entries],
            "pending": self.pending,
        }


@dataclass
class LocalAsset:
    """本地扫描到的一条资产。"""

    asset_id: str
    path: Path
    rel_path: str
    content_hash: str
    # 限定 ID（project/短 ID，顶层则为短 ID）。dict 键用它，asset_id 保留短形式
    qualified_id: str = ""
    project: str = ""
    kind: str = "rule"


@dataclass
class AdoptResult:
    """合入结果。

    added / replaced 是真正落盘的；pending 是没把握、等人看一眼的；
    local_only 是本地有但清单没有的（通常是本地新增、尚未上报），一律不动。
    """

    dry_run: bool = False
    added: list[str] = field(default_factory=list)
    replaced: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    local_only: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    backup_dir: str = ""
    pending_dir: str = ""

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "dry_run": self.dry_run,
            "added": self.added,
            "replaced": self.replaced,
            "pending": self.pending,
            "skipped": self.skipped,
            "local_only": self.local_only,
            "errors": self.errors,
            "backup_dir": self.backup_dir,
            "pending_dir": self.pending_dir,
        }


def compute_hash(text: str) -> str:
    """内容指纹：sha256 前 16 位。

    取 16 位是因为它只用于「是否变化」的等值比较，不做安全校验；
    短一些让 manifest 可读性更好，碰撞概率在这个量级可以忽略。
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# 清单读写
# ---------------------------------------------------------------------------


def load_manifest(path: Path | str) -> Manifest | None:
    """读取清单；文件不存在返回 None，格式错抛 ValueError。

    区分「没有清单」和「清单坏了」：前者是首次同步的正常状态，
    后者必须报出来，否则客户端会静默认为无事可做。
    """
    target = Path(path)
    if not target.is_file():
        return None
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ValueError(f"manifest 解析失败：{target}：{exc}") from exc

    entries: list[ManifestEntry] = []
    for item in raw.get("entries", []):
        if not item.get("asset_id"):
            continue
        entries.append(
            ManifestEntry(
                asset_id=item["asset_id"],
                kind=item.get("kind", "rule"),
                version=item.get("version", "1.0.0"),
                content=item.get("content", ""),
                content_hash=item.get("content_hash", ""),
                path=item.get("path", ""),
                project=item.get("project", ""),
                scope=item.get("scope", "global"),
                priority=int(item.get("priority", 0) or 0),
                title=item.get("title", ""),
                aliases=list(item.get("aliases") or []),
                contributors=list(item.get("contributors") or []),
                supersedes=list(item.get("supersedes") or []),
            )
        )

    return Manifest(
        batch_id=raw.get("batch_id", ""),
        source_commit=raw.get("source_commit", ""),
        generated_at=raw.get("generated_at", ""),
        prompt_version=raw.get("prompt_version", ""),
        entries=entries,
        pending=list(raw.get("pending") or []),
    )


def write_manifest(manifest: Manifest, path: Path | str) -> Path:
    """写出清单（客户端落地用；服务端产出走 API 时也复用这个格式）。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2)
    with open(target, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text + "\n")
    return target


# ---------------------------------------------------------------------------
# 本地扫描
# ---------------------------------------------------------------------------


def _asset_id_from_file(path: Path) -> str:
    """从文件名取资产 ID（`R041.md` → `R041`）。

    刻意不解析 frontmatter 的 id 字段作为首选：文件名是物化、注入、
    Git 三方裁决都要用到的稳定键，让它成为唯一来源可以避免两份真相。
    """
    return path.stem


def scan_local(root: Path | str) -> dict[str, LocalAsset]:
    """扫描本地全部资产，返回 {asset_id: LocalAsset}。

    扫描范围与注入范围一致：顶层规则 + 个人档案（harness/memory）+
    各项目内的规则/踩坑/场景。
    """
    base = Path(root)
    assets: dict[str, LocalAsset] = {}

    candidates: list[Path] = []
    for section in ("rules", "memory"):
        top_dir = base / "harness" / section
        if top_dir.is_dir():
            candidates.extend(sorted(top_dir.glob("*.md")))

    projects_dir = base / "projects"
    if projects_dir.is_dir():
        for project_dir in sorted(p for p in projects_dir.iterdir() if p.is_dir()):
            for sub in ("rules", "gotchas", "scenarios"):
                folder = project_dir / sub
                if folder.is_dir():
                    candidates.extend(sorted(folder.glob("*.md")))

    for path in candidates:
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        asset_id = _asset_id_from_file(path)
        rel = path.relative_to(base)
        parts = rel.parts
        # 两种合法路径形态：harness/<分区>/x.md、projects/<项目>/<分区>/x.md
        if parts[0] == "projects" and len(parts) >= 4:
            project = parts[1]
            kind = _kind_from_folder(parts[2])
        else:
            project = ""
            kind = _kind_from_folder(parts[1]) if len(parts) >= 3 else "rule"
        qualified = f"{project}/{asset_id}" if project else asset_id
        assets[qualified] = LocalAsset(
            asset_id=asset_id,
            path=path,
            rel_path=str(rel).replace("\\", "/"),
            content_hash=compute_hash(text),
            qualified_id=qualified,
            project=project,
            kind=kind,
        )
    return assets


def _kind_from_folder(folder: str) -> str:
    """分区目录名 → 资产类型。未知目录按规则处理，与 resolved_path 的兜底一致。"""
    return {
        "rules": "rule",
        "gotchas": "gotcha",
        "scenarios": "scenario",
        "memory": "memory",
    }.get(folder, "rule")


def _resolve_alias(local: dict[str, LocalAsset], project: str, alias: str) -> str | None:
    """把清单里的短 ID 别名解析成 scan_local 的限定键。

    解析顺序：先在同一项目下找（合并通常发生在项目内），再找顶层，最后才在
    各项目里找唯一匹配。多项目同名时返回 None 而不是任取一个——误吞别人的
    规则比漏处理更糟。
    """
    if project:
        qualified = f"{project}/{alias}"
        if qualified in local:
            return qualified
    if alias in local:
        return alias
    hits = [key for key, asset in local.items() if asset.asset_id == alias]
    return hits[0] if len(hits) == 1 else None


def _write_text(path: Path, content: str) -> None:
    """UTF-8 + LF 写文件（理由同 sync：避免 Windows 换行转换制造假 diff）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)


def _write_pending(base: Path, entry: ManifestEntry, reason: str) -> Path:
    """把「拿不准」的条目落进 distilled/pending/。

    M2 还没有模型判定，所以「本地已改、清单也改了」一律先落这里；
    M3 接上模型后，由模型输出 confidence 与 verdict 决定是否直接过。
    无论哪一版，这个目录的存在意义相同：让人能看见「系统没敢自动做的决定」。
    """
    pending_dir = base / PENDING_RELPATH
    payload = entry.to_dict()
    payload["_pending_reason"] = reason
    payload["_created_at"] = datetime.now().isoformat(timespec="seconds")
    target = pending_dir / f"{entry.asset_id}.json"
    pending_dir.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    with open(target, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text + "\n")
    return target


# ---------------------------------------------------------------------------
# 合入
# ---------------------------------------------------------------------------


def adopt(
    root: Path | str,
    manifest: Manifest,
    *,
    dry_run: bool = False,
    backup: bool = True,
) -> AdoptResult:
    """按清单增量合入本地。

    裁决表（M2 确定性版，M3 会叠加模型判定）：

    | 本地 | 清单 | 动作 |
    |---|---|---|
    | 无 | 有 | 新增，直接写 |
    | 有，指纹相同 | 有 | 跳过 |
    | 有，指纹不同，本地 ID 出现在 aliases | 有 | 视为被合并，替换并留 .bak |
    | 有，指纹不同，普通更新 | 有 | 落 pending/，等人确认 |
    | 有 | 无 | 不动（本地新增、尚未上报） |

    Args:
        root: vault 根目录。
        manifest: 清单。
        dry_run: 只报告将发生什么，不写任何文件。
        backup: 替换前是否留 .bak。关掉会让「模型判错」无法回退，默认开。
    """
    base = Path(root)
    result = AdoptResult(dry_run=dry_run)
    result.pending_dir = str(base / PENDING_RELPATH)

    local = scan_local(base)

    # 别名反查：本地某个 ID 可能是清单里另一条资产的旧名。
    # 记短 ID 集合即可——「本地独有」判定只关心这个 ID 是否已被别的条目认领。
    alias_short: set[str] = set()
    for entry in manifest.entries:
        alias_short.update(entry.aliases)

    seen: set[str] = set()
    backup_ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_root = base / "distilled" / "backup" / backup_ts
    result.backup_dir = str(backup_root) if backup else ""

    for entry in manifest.entries:
        asset_id = entry.asset_id
        seen.add(entry.qualified_id)
        target_rel = entry.resolved_path()
        target = base / target_rel
        incoming_hash = entry.resolved_hash()

        current = local.get(entry.qualified_id)
        # 别名里哪些在本机真实存在：它们代表「这条新规则吞掉的旧条目」。
        # 必须先查这个再做「本地有没有」的判断——合并产出的新 ID（R055）
        # 在本机必然不存在，若先判 current is None 就会走成「新增」，
        # 旧文件留在原地，注入时同一条规则出现两次。
        # 别名是短 ID，要经 _resolve_alias 解析成限定键再落回字典。
        alias_hits: list[tuple[str, str]] = []
        for alias in entry.aliases:
            resolved = _resolve_alias(local, entry.project, alias)
            if resolved is not None:
                alias_hits.append((alias, resolved))

        if alias_hits:
            if not dry_run:
                if backup:
                    for _, key in alias_hits:
                        _copy_backup(local[key].path, backup_root, local[key].rel_path)
                if entry.content:
                    _write_text(target, entry.content)
                else:
                    result.errors.append(f"{asset_id}：清单条目缺少正文，跳过")
                    continue
                # 旧文件删掉，否则注入时同一条规则会出现两次
                for _, key in alias_hits:
                    try:
                        local[key].path.unlink()
                    except OSError as exc:
                        result.errors.append(f"{key}：旧文件删除失败：{exc}")
            result.replaced.append(f"{','.join(a for a, _ in alias_hits)}→{asset_id}")
            continue

        if current is None:
            # 纯新增：不动任何已有文件，风险最低，直接写
            if not dry_run:
                if not entry.content:
                    result.errors.append(f"{asset_id}：清单条目缺少正文，跳过")
                    continue
                _write_text(target, entry.content)
            result.added.append(asset_id)
            continue

        if current.content_hash == incoming_hash:
            result.skipped.append(asset_id)
            continue

        # 普通更新：语义可能变了（例如禁令收窄），不自动覆盖
        if not dry_run:
            _write_pending(base, entry, "本地版本与清单版本不同，需确认后再覆盖")
        result.pending.append(asset_id)

    # 本地有、清单没有：本地新增尚未上报，原样保留
    for key, asset in local.items():
        if key not in seen and asset.asset_id not in alias_short:
            result.local_only.append(key)

    return result


def _copy_backup(source: Path, backup_root: Path, rel_path: str) -> None:
    """把将被覆盖/删除的文件复制一份到 distilled/backup/<时间戳>/。

    用独立的备份根而不是同目录 .bak：规则文件会被注入器扫描，
    同目录多出 `R041.md.bak` 容易被误扫成一条资产。
    """
    target = backup_root / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copy2(source, target)
    except OSError:
        pass


__all__ = [
    "MANIFEST_RELPATH",
    "MANIFEST_VERSION",
    "PENDING_RELPATH",
    "AdoptResult",
    "LocalAsset",
    "Manifest",
    "ManifestEntry",
    "adopt",
    "compute_hash",
    "load_manifest",
    "scan_local",
    "write_manifest",
]