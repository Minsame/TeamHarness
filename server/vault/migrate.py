"""旧 TeamHarness 仓库布局 → 个人金库（vault）布局的迁移。

旧布局（团队共享仓库，见 TECH_PROPOSAL 3.1.4）::

    rules/ memory/ skills/ tools/ prompts/      # 根级资产分区
    modules/<模块>/{rules,memory,…,submodules/<子>/…}
    .teamharness/private/…                       # 本地私有资产（不入库）

新布局（个人金库，见 REDESIGN_PERSONAL_VAULT.md 第 3 节）::

    harness/{rules,memory,skills,tools,prompts}/
    projects/<项目>/{rules,gotchas,scenarios,docs}/
    secret/                                      # 显式密钥目录，永不入库

迁移原则：
- 只做「改名 + 挪位置」，不改写任何文件内容；
- 目标已存在同名文件时绝不覆盖：内容一致记 skipped，不一致记 conflict；
- 幂等：重复执行不会产生新的移动；
- dry_run 可完整预演。
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from server.vault.layout import (
    CONFIG_DIR,
    GITIGNORE_FILENAME,
    HARNESS_SECTIONS,
    ensure_layout,
)

# 旧布局的根级资产分区（与 harness 的五分区同名）
LEGACY_ROOT_SECTIONS: tuple[str, ...] = HARNESS_SECTIONS

# 旧布局的模块目录名与子模块目录名
LEGACY_MODULES_DIR = "modules"
LEGACY_SUBMODULES_DIR = "submodules"

# 旧本地私有资产目录（相对仓库根）
LEGACY_PRIVATE_RELPATH = f"{CONFIG_DIR}/private"

# 新布局显式密钥目录（无法归类的旧私有文件落到 secret/private/ 下，继续排除在同步外）
SECRET_DIR = "secret"

# 项目内会被新扫描器识别的分区（其余旧分区原样保留但不入扫描）
FIRST_CLASS_PROJECT_DIRS: tuple[str, ...] = ("rules", "gotchas", "scenarios")
FIRST_CLASS_PROJECT_FILES: tuple[str, ...] = ("INDEX.md",)

# vault 必需的 .gitignore 条目（旧仓库已有 .gitignore 时按缺补齐）
VAULT_REQUIRED_IGNORES: tuple[str, ...] = (
    "secret/",
    "sync-conflicts/",
    "distilled/",
    ".harness-cache/",
    "*.local.yaml",
)

# 动作类型
ACTION_MOVED = "moved"
ACTION_SKIPPED = "skipped"
ACTION_CONFLICT = "conflict"
ACTION_UPDATED = "updated"


@dataclass
class MigrationAction:
    """单个文件的迁移动作。"""

    source: str  # 相对源根目录（POSIX 风格）
    target: str  # 相对目标根目录（POSIX 风格）
    kind: str  # moved / skipped / conflict / updated
    detail: str = ""


@dataclass
class MigrationResult:
    """一次迁移的汇总。"""

    source_root: Path
    target_root: Path
    dry_run: bool = False
    actions: list[MigrationAction] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """无错误且无冲突才算干净完成（冲突需人工处理）。"""
        return not self.errors and not any(
            action.kind == ACTION_CONFLICT for action in self.actions
        )

    def counts(self) -> dict[str, int]:
        tally = {
            ACTION_MOVED: 0,
            ACTION_SKIPPED: 0,
            ACTION_CONFLICT: 0,
            ACTION_UPDATED: 0,
        }
        for action in self.actions:
            if action.kind in tally:
                tally[action.kind] += 1
        return tally

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "dry_run": self.dry_run,
            "source_root": str(self.source_root),
            "target_root": str(self.target_root),
            "counts": self.counts(),
            "actions": [
                {
                    "source": a.source,
                    "target": a.target,
                    "kind": a.kind,
                    "detail": a.detail,
                }
                for a in self.actions
            ],
            "notes": self.notes,
            "errors": self.errors,
        }


# ---------------------------------------------------------------------------
# 路径映射
# ---------------------------------------------------------------------------


def _rel_posix(path: Path, base: Path) -> str:
    return str(path.relative_to(base)).replace("\\", "/")


def _module_target_project(parts: tuple[str, ...]) -> tuple[str, tuple[str, ...]]:
    """把旧 modules/ 内的相对路径拆成（项目名，项目内相对路径）。

    - modules/<m>/… → 项目名 <m>
    - modules/<m>/submodules/<s>/… → 项目名 <m>-<s>（逐层用 - 连接）

    压平而不是保留嵌套目录：`scan_local` 只看 `projects/<项目>/` 一级子目录，
    嵌套子模块会被漏扫；用连字符拼接保证文件仍被扫到。
    """
    project_parts = [parts[0]]
    rest = parts[1:]
    while len(rest) >= 2 and rest[0] == LEGACY_SUBMODULES_DIR:
        project_parts.append(rest[1])
        rest = rest[2:]
    return "-".join(project_parts), rest


def map_legacy_path(rel_parts: tuple[str, ...]) -> tuple[str, ...] | None:
    """旧布局相对路径 → 新布局相对路径；不属于旧布局时返回 None。

    - rules/… → harness/rules/…
    - modules/<m>/… → projects/<项目>/…
    """
    if not rel_parts:
        return None
    head = rel_parts[0]
    if head in LEGACY_ROOT_SECTIONS and len(rel_parts) >= 2:
        return ("harness", head, *rel_parts[1:])
    if head == LEGACY_MODULES_DIR and len(rel_parts) >= 3:
        project, inner = _module_target_project(rel_parts[1:])
        return ("projects", project, *inner)
    return None


# ---------------------------------------------------------------------------
# 文件操作
# ---------------------------------------------------------------------------


def _collect_files(directory: Path) -> list[Path]:
    """递归列出目录下全部文件（排序稳定）。"""
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.rglob("*") if p.is_file())


def _same_bytes(left: Path, right: Path) -> bool:
    try:
        return left.read_bytes() == right.read_bytes()
    except OSError:
        return False


def _move_file(
    src: Path,
    dst: Path,
    *,
    src_root: Path,
    dst_root: Path,
    result: MigrationResult,
) -> None:
    """把单个文件迁到目标位置；目标已存在时不覆盖。"""
    src_rel = _rel_posix(src, src_root)
    dst_rel = _rel_posix(dst, dst_root)

    if dst.exists():
        if dst.is_file() and _same_bytes(src, dst):
            result.actions.append(
                MigrationAction(src_rel, dst_rel, ACTION_SKIPPED, "目标已存在且内容一致")
            )
        else:
            result.actions.append(
                MigrationAction(
                    src_rel,
                    dst_rel,
                    ACTION_CONFLICT,
                    "目标已存在且内容不同，双方均保留原样，请人工合并",
                )
            )
        return

    if not result.dry_run:
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
        except OSError as exc:
            result.errors.append(f"移动失败：{src_rel} → {dst_rel}：{exc}")
            return
    result.actions.append(MigrationAction(src_rel, dst_rel, ACTION_MOVED))


def _prune_empty_dirs(directory: Path) -> None:
    """自底向上删除空目录（只应在旧分区子目录上调用，不会动到仓库根）。"""
    if not directory.is_dir():
        return
    for child in sorted(directory.iterdir()):
        if child.is_dir():
            _prune_empty_dirs(child)
    try:
        if not any(directory.iterdir()):
            directory.rmdir()
    except OSError:
        # 目录非空或权限不足：不是错误，跳过
        return


def _ensure_gitignore(dst_root: Path, result: MigrationResult) -> None:
    """把 vault 必需的忽略项补进已有 .gitignore（不覆盖现有内容）。"""
    path = dst_root / GITIGNORE_FILENAME
    if not path.is_file():
        return
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        result.errors.append(f"读取 {GITIGNORE_FILENAME} 失败：{exc}")
        return
    existing = {line.strip() for line in text.splitlines()}
    missing = [entry for entry in VAULT_REQUIRED_IGNORES if entry not in existing]
    if not missing:
        return

    prefix = "" if (not text or text.endswith("\n")) else "\n"
    addition = prefix + "\n# vault: 由 harness migrate 补齐\n" + "\n".join(missing) + "\n"
    if not result.dry_run:
        try:
            with open(path, "a", encoding="utf-8", newline="\n") as handle:
                handle.write(addition)
        except OSError as exc:
            result.errors.append(f"更新 {GITIGNORE_FILENAME} 失败：{exc}")
            return
    result.actions.append(
        MigrationAction(
            GITIGNORE_FILENAME,
            GITIGNORE_FILENAME,
            ACTION_UPDATED,
            "补齐忽略项：" + "、".join(missing),
        )
    )


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------


def migrate_legacy(
    root: Path | str,
    *,
    account: str,
    target: Path | str | None = None,
    dry_run: bool = False,
) -> MigrationResult:
    """把旧 TeamHarness 仓库布局迁移到 vault 布局。

    Args:
        root: 旧仓库根目录（源）。
        account: 写入 `.teamharness/vault.yaml` 的归属账号。
        target: 目标 vault 目录；None 表示原地迁移（目标 = 源）。
        dry_run: 只预演，不移动任何文件、不改任何文件。

    Returns:
        MigrationResult：逐文件动作、提示与错误。
    """
    src_root = Path(root)
    if not src_root.is_dir():
        raise ValueError(f"源目录不存在：{src_root}")
    if not account or not account.strip():
        raise ValueError("account 不能为空：迁移需要写入 vault.yaml 的归属账号")

    dst_root = Path(target) if target else src_root
    result = MigrationResult(source_root=src_root, target_root=dst_root, dry_run=dry_run)

    # 1. 目标骨架：只补缺，不覆盖已有文件
    if not dry_run:
        layout = ensure_layout(dst_root, account=account)
        if layout.created_dirs or layout.created_files:
            result.notes.append(
                f"补齐 vault 骨架：新建目录 {len(layout.created_dirs)} 个、"
                f"文件 {len(layout.created_files)} 个"
            )
    else:
        result.notes.append("预演模式：不创建骨架、不移动文件")

    # 2. 根级分区 rules/ memory/ skills/ tools/ prompts/ → harness/<分区>/
    for section in LEGACY_ROOT_SECTIONS:
        for file in _collect_files(src_root / section):
            mapped = map_legacy_path(file.relative_to(src_root).parts)
            if mapped is None:
                continue
            _move_file(
                file,
                dst_root.joinpath(*mapped),
                src_root=src_root,
                dst_root=dst_root,
                result=result,
            )

    # 3. modules/<模块>/… → projects/<项目>/…
    non_first_class: set[str] = set()
    for file in _collect_files(src_root / LEGACY_MODULES_DIR):
        rel_parts = file.relative_to(src_root).parts
        mapped = map_legacy_path(rel_parts)
        if mapped is None:
            continue
        inner = mapped[2:]
        if inner and inner[0] not in (*FIRST_CLASS_PROJECT_DIRS, *FIRST_CLASS_PROJECT_FILES):
            non_first_class.add(inner[0])
        _move_file(
            file,
            dst_root.joinpath(*mapped),
            src_root=src_root,
            dst_root=dst_root,
            result=result,
        )
    if non_first_class:
        result.notes.append(
            "项目下非 R/G/S 旧分区（"
            + "、".join(sorted(non_first_class))
            + "）原样保留在 projects/<项目>/<分区>/，不参与新布局的资产扫描"
        )

    # 4. .teamharness/private/：资产类按同一规则纳入 vault，无法归类的进 secret/private/
    private_dir = src_root / LEGACY_PRIVATE_RELPATH
    private_files = _collect_files(private_dir)
    if private_files:
        result.notes.append(
            "原 .teamharness/private 资产按新模型纳入 vault（新模型只排除 secret/）："
            "资产类迁入 harness/ 与 projects/，无法归类的进 secret/private/"
        )
    for file in private_files:
        rel_parts = file.relative_to(private_dir).parts
        mapped = map_legacy_path(rel_parts) or (SECRET_DIR, "private", *rel_parts)
        _move_file(
            file,
            dst_root.joinpath(*mapped),
            src_root=src_root,
            dst_root=dst_root,
            result=result,
        )

    # 5. 清理搬空后的旧目录（只在真正执行时做）
    if not dry_run:
        for section in LEGACY_ROOT_SECTIONS:
            _prune_empty_dirs(src_root / section)
        _prune_empty_dirs(src_root / LEGACY_MODULES_DIR)
        _prune_empty_dirs(private_dir)

        # 6. 已有 .gitignore 时补齐 vault 必需忽略项
        _ensure_gitignore(dst_root, result)

    return result


__all__ = [
    "ACTION_CONFLICT",
    "ACTION_MOVED",
    "ACTION_SKIPPED",
    "ACTION_UPDATED",
    "LEGACY_MODULES_DIR",
    "LEGACY_ROOT_SECTIONS",
    "MigrationAction",
    "MigrationResult",
    "map_legacy_path",
    "migrate_legacy",
]