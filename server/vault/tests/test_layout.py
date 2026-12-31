"""骨架初始化的测试。

核心断言是「幂等 + 不覆盖」：第二次执行不产生改动，用户手改的正文保持原样。
这两条一旦破，bootstrap 就变成会吞用户数据的操作。
"""

from __future__ import annotations

from pathlib import Path

from server.vault.layout import (
    DEFAULT_IDENTITY,
    GITATTRIBUTES_FILENAME,
    HARNESS_SECTIONS,
    IDENTITY_FILENAME,
    INDEX_FILENAME,
    VAULT_DIRS,
    ensure_layout,
    repair_core_files,
    vault_summary,
)


def test_creates_all_dirs_and_default_files(vault_root: Path) -> None:
    """首次执行创建全部目录与默认文件。"""
    result = ensure_layout(vault_root, account="alice")

    for rel in VAULT_DIRS:
        assert (vault_root / rel).is_dir(), f"缺目录 {rel}"
    for rel in (
        IDENTITY_FILENAME,
        INDEX_FILENAME,
        GITATTRIBUTES_FILENAME,
        ".gitignore",
        ".teamharness/vault.yaml",
        "harness/README.md",
    ):
        assert (vault_root / rel).is_file(), f"缺文件 {rel}"

    assert result.created_dirs
    assert result.changed


def test_second_run_is_idempotent(vault_root: Path) -> None:
    """重复执行不再新建目录与文件，只记 skipped。"""
    ensure_layout(vault_root, account="alice")
    again = ensure_layout(vault_root, account="alice")

    assert again.created_dirs == []
    assert again.created_files == []
    assert again.skipped_files
    assert not again.changed


def test_preserves_user_edited_identity(vault_root: Path) -> None:
    """用户改过 MEMORY.md 后，骨架不得覆盖。"""
    ensure_layout(vault_root, account="alice")
    identity = vault_root / IDENTITY_FILENAME
    identity.write_text("# 我的背景\n\n我是后端工程师。\n", encoding="utf-8")

    ensure_layout(vault_root, account="alice")

    assert "后端工程师" in identity.read_text(encoding="utf-8")


def test_identity_template_has_placeholders(vault_root: Path) -> None:
    """默认模板要给出待填字段，而不是空白文件。"""
    ensure_layout(vault_root, account="alice")
    content = (vault_root / IDENTITY_FILENAME).read_text(encoding="utf-8")
    assert content == DEFAULT_IDENTITY
    assert "身份与角色" in content


def test_vault_config_records_account(vault_root: Path) -> None:
    """vault.yaml 记录归属账号、冲突口径与 ID 前缀约定。"""
    ensure_layout(vault_root, account="alice")
    text = (vault_root / ".teamharness" / "vault.yaml").read_text(encoding="utf-8")
    assert "account: alice" in text
    assert "conflict_policy: local_wins" in text
    # ID 前缀决定注入时的用法，属于必须写进仓库的约定
    assert "rule_prefix: R" in text
    assert "gotcha_prefix: G" in text


def test_layout_has_no_conversations_dir(vault_root: Path) -> None:
    """对话原文不入库：骨架里不该出现 conversations 目录。"""
    ensure_layout(vault_root, account="alice")
    assert not (vault_root / "conversations").exists()


def test_gitattributes_forces_lf(vault_root: Path) -> None:
    """全仓库统一 LF，否则 Windows 的 CRLF 会把每一行都变成变更。"""
    ensure_layout(vault_root, account="alice")
    text = (vault_root / GITATTRIBUTES_FILENAME).read_text(encoding="utf-8")
    assert "eol=lf" in text
    assert "text=auto" in text


def test_gitignore_excludes_secret(vault_root: Path) -> None:
    """显式密钥目录必须排除在仓库外。"""
    ensure_layout(vault_root, account="alice")
    text = (vault_root / ".gitignore").read_text(encoding="utf-8")
    assert "secret/" in text


def test_gitignore_excludes_sync_conflicts_and_distilled(vault_root: Path) -> None:
    """冲突留档与服务端产物都不该随仓库传播。"""
    ensure_layout(vault_root, account="alice")
    text = (vault_root / ".gitignore").read_text(encoding="utf-8")
    assert "sync-conflicts/" in text
    assert "distilled/" in text


def test_requires_account(vault_root: Path) -> None:
    """账号为空时拒绝初始化（归属不明会让后面所有判断失据）。"""
    import pytest

    with pytest.raises(ValueError):
        ensure_layout(vault_root, account="  ")


def test_summary_counts(vault_root: Path) -> None:
    """摘要分别统计三层资产：顶层规则、项目踩坑、项目场景。"""
    ensure_layout(vault_root, account="alice")
    (vault_root / "harness" / "rules" / "R041.md").write_text("x", encoding="utf-8")

    project = vault_root / "projects" / "demo"
    for sub in ("rules", "gotchas", "scenarios"):
        (project / sub).mkdir(parents=True, exist_ok=True)
    (project / "rules" / "R100.md").write_text("x", encoding="utf-8")
    (project / "gotchas" / "G001.md").write_text("x", encoding="utf-8")
    (project / "scenarios" / "S0001.md").write_text("x", encoding="utf-8")

    summary = vault_summary(vault_root)

    assert summary["harness"]["rules"] == 1
    # 骨架自带升维与日常记录两个金库 Skill（personal-ontology 降为 references 文档）
    assert summary["harness"]["skills"] == 2
    assert summary["harness_total"] == 3
    assert (vault_root / "harness" / "references" / "personal-ontology.md").is_file()
    assert summary["projects"] == ["demo"]
    # 规则总数含顶层与项目内，踩坑/场景只按项目统计
    assert summary["rules_total"] == 2
    assert summary["gotchas_total"] == 1
    assert summary["scenario_total"] == 1
    assert summary["has_identity"] is True
    assert summary["has_git"] is False


def test_ensure_project_creates_subdirs(vault_root: Path) -> None:
    """项目目录不预建，用到时才补出四个子目录。"""
    from server.vault.layout import PROJECT_SUBDIRS, ensure_project

    ensure_layout(vault_root, account="alice")
    created = ensure_project(vault_root, "demo")

    assert len(created) == len(PROJECT_SUBDIRS)
    for sub in PROJECT_SUBDIRS:
        assert (vault_root / "projects" / "demo" / sub).is_dir()
    # 重复调用不再新建
    assert ensure_project(vault_root, "demo") == []


def test_summary_on_missing_dir(tmp_path: Path) -> None:
    """目录不存在时全部归零，不抛异常。"""
    summary = vault_summary(tmp_path / "nope")
    assert summary["harness_total"] == 0
    assert summary["projects"] == []
    assert all(summary["harness"][s] == 0 for s in HARNESS_SECTIONS)


def test_repair_core_files_restores_missing_and_empty_only(vault_root: Path) -> None:
    """核心引导文件缺失或为空白时补回模板，非空自定义内容保持原样。"""
    ensure_layout(vault_root, account="alice")
    custom_agents = "# 用户自定义入口\n"
    (vault_root / "AGENTS.md").write_text(custom_agents, encoding="utf-8")
    (vault_root / "harness" / "README.md").write_text("  \n\t", encoding="utf-8")
    (vault_root / "harness" / "skills" / "vault-recording.md").unlink()

    repaired = repair_core_files(vault_root)

    assert repaired == ["harness/README.md", "harness/skills/vault-recording.md"]
    assert (vault_root / "AGENTS.md").read_text(encoding="utf-8") == custom_agents
    assert (vault_root / "harness" / "README.md").stat().st_size > 100
    assert b"\r\n" not in (vault_root / "harness" / "README.md").read_bytes()
    assert "TeamHarness 个人金库日常记录 Skill" in (
        vault_root / "harness" / "skills" / "vault-recording.md"
    ).read_text(encoding="utf-8")
    assert repair_core_files(vault_root) == []


def test_ensure_layout_repairs_emptied_entry_guide(vault_root: Path) -> None:
    """已有 vault 的 AGENTS.md 被清空后，ensure_layout 会补回模板。"""
    ensure_layout(vault_root, account="alice")
    (vault_root / "AGENTS.md").write_text("", encoding="utf-8")

    result = ensure_layout(vault_root, account="alice")

    assert "AGENTS.md" in result.created_files
    assert (vault_root / "AGENTS.md").read_text(encoding="utf-8").startswith("# 个人金库协作入口")
