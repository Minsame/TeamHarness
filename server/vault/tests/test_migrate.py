"""旧仓库布局 → vault 布局迁移测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from server.vault.layout import CONFIG_DIR, GITIGNORE_FILENAME
from server.vault.migrate import (
    ACTION_CONFLICT,
    ACTION_MOVED,
    ACTION_SKIPPED,
    ACTION_UPDATED,
    LEGACY_PRIVATE_RELPATH,
    map_legacy_path,
    migrate_legacy,
)


def _write(base: Path, rel: str, content: str) -> Path:
    target = base / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
    return target


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)).replace("\\", "/"): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _make_legacy_repo(root: Path) -> None:
    """构造一个典型旧布局仓库。"""
    _write(root, "rules/R001.md", "---\nid: R001\ntype: rule\n---\n\n根级规则\n")
    _write(root, "memory/notes.md", "# 笔记\n")
    _write(root, "skills/s1.md", "# 技能\n")
    _write(root, "tools/t1.md", "# 工具\n")
    _write(root, "prompts/p1.md", "# 提示词\n")
    _write(root, "modules/backend/INDEX.md", "# backend 索引\n")
    _write(root, "modules/backend/rules/R010.md", "---\nid: R010\n---\n\n项目规则\n")
    _write(root, "modules/backend/gotchas/G001.md", "---\nid: G001\n---\n\n踩坑\n")
    _write(root, "modules/backend/scenarios/S001.md", "---\nid: S001\n---\n\n场景\n")
    _write(root, "modules/backend/memory/m1.md", "模块笔记\n")
    _write(root, "modules/backend/submodules/auth/rules/R020.md", "子模块规则\n")
    _write(
        root,
        "modules/backend/submodules/auth/submodules/oauth/gotchas/G002.md",
        "二级子模块踩坑\n",
    )


class TestMapLegacyPath:
    @pytest.mark.parametrize(
        ("parts", "expected"),
        [
            (("rules", "R001.md"), ("harness", "rules", "R001.md")),
            (("memory", "a", "b.md"), ("harness", "memory", "a", "b.md")),
            (("modules", "backend", "rules", "R010.md"), ("projects", "backend", "rules", "R010.md")),
            (("modules", "backend", "INDEX.md"), ("projects", "backend", "INDEX.md")),
            (
                ("modules", "backend", "submodules", "auth", "rules", "R020.md"),
                ("projects", "backend-auth", "rules", "R020.md"),
            ),
            (
                ("modules", "a", "submodules", "b", "submodules", "c", "gotchas", "G001.md"),
                ("projects", "a-b-c", "gotchas", "G001.md"),
            ),
        ],
    )
    def test_旧路径映射到新布局(self, parts: tuple[str, ...], expected: tuple[str, ...]) -> None:
        assert map_legacy_path(parts) == expected

    @pytest.mark.parametrize(
        "parts",
        [
            (),
            ("projects", "x", "rules", "R.md"),
            ("harness", "rules", "R.md"),
            ("modules", "only"),
            ("rules",),
            ("random.txt",),
        ],
    )
    def test_非旧布局路径返回None(self, parts: tuple[str, ...]) -> None:
        assert map_legacy_path(parts) is None


class TestInPlaceMigration:
    def test_原地迁移根级与模块分区(self, tmp_path: Path) -> None:
        root = tmp_path / "legacy"
        root.mkdir()
        _make_legacy_repo(root)

        result = migrate_legacy(root, account="alice")

        assert result.ok is True
        counts = result.counts()
        assert counts[ACTION_MOVED] == 12
        assert counts[ACTION_CONFLICT] == 0

        # 根级分区 → harness/*
        assert (root / "harness" / "rules" / "R001.md").read_text(encoding="utf-8").startswith("---\nid: R001")
        for section, rel in [
            ("memory", "notes.md"),
            ("skills", "s1.md"),
            ("tools", "t1.md"),
            ("prompts", "p1.md"),
        ]:
            assert (root / "harness" / section / rel).is_file()
            assert not (root / section).exists()

        # 模块 → projects
        assert (root / "projects" / "backend" / "INDEX.md").is_file()
        assert "项目规则" in (root / "projects" / "backend" / "rules" / "R010.md").read_text(encoding="utf-8")
        assert (root / "projects" / "backend" / "gotchas" / "G001.md").is_file()
        assert (root / "projects" / "backend" / "scenarios" / "S001.md").is_file()
        assert "模块笔记" in (root / "projects" / "backend" / "memory" / "m1.md").read_text(encoding="utf-8")
        # 子模块压平为 <模块>-<子模块>
        assert (root / "projects" / "backend-auth" / "rules" / "R020.md").is_file()
        assert (root / "projects" / "backend-auth-oauth" / "gotchas" / "G002.md").is_file()
        assert not (root / "modules").exists()

        # vault 骨架补齐
        assert (root / "MEMORY.md").is_file()
        assert (root / ".teamharness" / "vault.yaml").read_text(encoding="utf-8").find("alice") >= 0
        assert (root / GITIGNORE_FILENAME).is_file()

        # 提示：非 R/G/S 分区原样保留
        assert any("memory" in note for note in result.notes)

    def test_重复执行幂等(self, tmp_path: Path) -> None:
        root = tmp_path / "legacy"
        root.mkdir()
        _make_legacy_repo(root)
        migrate_legacy(root, account="alice")

        snapshot = _snapshot(root)
        result = migrate_legacy(root, account="alice")

        assert result.ok is True
        assert result.counts()[ACTION_MOVED] == 0
        assert result.counts()[ACTION_CONFLICT] == 0
        assert result.counts()[ACTION_UPDATED] == 0
        assert _snapshot(root) == snapshot

    def test_dry_run预演不改动任何文件(self, tmp_path: Path) -> None:
        root = tmp_path / "legacy"
        root.mkdir()
        _make_legacy_repo(root)
        before = _snapshot(root)

        result = migrate_legacy(root, account="alice", dry_run=True)

        assert result.dry_run is True
        assert result.counts()[ACTION_MOVED] == 12
        assert _snapshot(root) == before
        assert not (root / "harness").exists()
        assert not (root / ".teamharness").exists()
        assert not (root / "projects").exists()

    def test_目标同名同内容记跳过(self, tmp_path: Path) -> None:
        root = tmp_path / "legacy"
        root.mkdir()
        _write(root, "rules/R001.md", "same")
        _write(root, "harness/rules/R001.md", "same")

        result = migrate_legacy(root, account="alice")

        assert result.ok is True
        assert result.counts()[ACTION_SKIPPED] == 1
        assert result.counts()[ACTION_MOVED] == 0
        assert (root / "rules" / "R001.md").is_file()
        assert (root / "harness" / "rules" / "R001.md").read_text(encoding="utf-8") == "same"

    def test_目标同名不同内容记冲突且保留双方(self, tmp_path: Path) -> None:
        root = tmp_path / "legacy"
        root.mkdir()
        _write(root, "rules/R001.md", "old")
        _write(root, "harness/rules/R001.md", "new")

        result = migrate_legacy(root, account="alice")

        assert result.ok is False
        conflicts = [a for a in result.actions if a.kind == ACTION_CONFLICT]
        assert len(conflicts) == 1
        assert conflicts[0].source == "rules/R001.md"
        assert conflicts[0].target == "harness/rules/R001.md"
        assert (root / "rules" / "R001.md").read_text(encoding="utf-8") == "old"
        assert (root / "harness" / "rules" / "R001.md").read_text(encoding="utf-8") == "new"

    def test_私有资产迁移与secret兜底(self, tmp_path: Path) -> None:
        root = tmp_path / "legacy"
        root.mkdir()
        _write(root, f"{LEGACY_PRIVATE_RELPATH}/modules/p/rules/R100.md", "私有项目规则\n")
        _write(root, f"{LEGACY_PRIVATE_RELPATH}/rules/R200.md", "私有全局规则\n")
        _write(root, f"{LEGACY_PRIVATE_RELPATH}/misc/scratch.txt", "未归类\n")

        result = migrate_legacy(root, account="alice")

        assert result.ok is True
        assert (root / "projects" / "p" / "rules" / "R100.md").is_file()
        assert (root / "harness" / "rules" / "R200.md").is_file()
        assert (root / "secret" / "private" / "misc" / "scratch.txt").is_file()
        assert not (root / CONFIG_DIR / "private").exists()
        assert any(".teamharness/private" in note for note in result.notes)

    def test_已有gitignore补齐必需忽略项(self, tmp_path: Path) -> None:
        root = tmp_path / "legacy"
        root.mkdir()
        _write(root, GITIGNORE_FILENAME, "# mine\nnode_modules/\n")
        _write(root, "rules/R001.md", "rule")

        result = migrate_legacy(root, account="alice")

        text = (root / GITIGNORE_FILENAME).read_text(encoding="utf-8")
        assert text.startswith("# mine\nnode_modules/\n")
        for entry in ("secret/", "sync-conflicts/", "distilled/", ".harness-cache/", "*.local.yaml"):
            assert entry in text
        updated = [a for a in result.actions if a.kind == ACTION_UPDATED]
        assert len(updated) == 1
        assert updated[0].source == GITIGNORE_FILENAME

    def test_返回结构可序列化(self, tmp_path: Path) -> None:
        root = tmp_path / "legacy"
        root.mkdir()
        _write(root, "rules/R001.md", "rule")

        payload = migrate_legacy(root, account="alice").to_dict()

        assert set(payload) == {
            "ok",
            "dry_run",
            "source_root",
            "target_root",
            "counts",
            "actions",
            "notes",
            "errors",
        }
        assert payload["actions"][0]["kind"] == ACTION_MOVED or any(
            a["kind"] == ACTION_MOVED for a in payload["actions"]
        )


class TestCrossDirectoryMigration:
    def test_源与目标分离时迁入目标(self, tmp_path: Path) -> None:
        src = tmp_path / "legacy"
        dst = tmp_path / "vault"
        src.mkdir()
        _make_legacy_repo(src)

        result = migrate_legacy(src, account="alice", target=dst)

        assert result.ok is True
        assert result.target_root == dst
        assert (dst / "harness" / "rules" / "R001.md").is_file()
        assert (dst / "projects" / "backend" / "rules" / "R010.md").is_file()
        assert (dst / ".teamharness" / "vault.yaml").is_file()
        # 源目录旧分区被搬空清理，且不在源目录建新骨架
        assert not (src / "rules").exists()
        assert not (src / "modules").exists()
        assert not (src / "harness").exists()
        assert not (src / ".teamharness").exists()


class TestValidation:
    def test_源目录不存在报错(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="源目录不存在"):
            migrate_legacy(tmp_path / "missing", account="alice")

    def test_account为空报错(self, tmp_path: Path) -> None:
        root = tmp_path / "legacy"
        root.mkdir()
        with pytest.raises(ValueError, match="account"):
            migrate_legacy(root, account="  ")