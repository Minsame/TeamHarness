"""物化（vault → 本机记忆目录）的测试。

覆盖四种判定路径：写入、内容一致跳过、本机被改过则冲突、--force 覆盖并留备份。
再加一条反向验证：dry_run 不得落任何字节。
"""

from __future__ import annotations

from pathlib import Path

from server.vault.layout import ensure_layout
from server.vault.materialize import (
    ACTION_COPIED,
    ACTION_CONFLICT,
    ACTION_PRIVATE,
    ACTION_SKIPPED,
    MANIFEST_FILENAME,
    TARGET_SUBDIR,
    materialize,
)


def _write_hosts(root: Path, hosts_yaml: str) -> None:
    """写入宿主私有槽位登记册。"""
    cfg = root / ".teamharness"
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "hosts.yaml").write_text(hosts_yaml, encoding="utf-8")


def _seed_vault(root: Path) -> None:
    """建一个带两条规则的最小 vault。"""
    ensure_layout(root, account="alice")
    (root / "harness" / "rules" / "rule-lint.md").write_text("提交前跑 lint\n", encoding="utf-8")
    (root / "harness" / "memory" / "mem-stack.md").write_text("后端用 FastAPI\n", encoding="utf-8")


def test_first_run_copies_files(vault_root: Path, fake_memory_root: Path) -> None:
    """首次物化把两类资产写到目标记忆目录的 harness/ 下。"""
    _seed_vault(vault_root)
    report = materialize(vault_root, account="alice", softwares=["trae"])

    assert report.ok
    assert report.counts()[ACTION_COPIED] == 10
    assert (fake_memory_root / TARGET_SUBDIR / "rules" / "rule-lint.md").is_file()
    assert (fake_memory_root / TARGET_SUBDIR / "memory" / "mem-stack.md").is_file()
    # 骨架自带目录式升维与日常记录 Skill（SKILL.md + references）随 harness 一起物化
    assert (fake_memory_root / TARGET_SUBDIR / "skills" / "vault-curation" / "SKILL.md").is_file()
    assert (fake_memory_root / TARGET_SUBDIR / "skills" / "vault-recording" / "SKILL.md").is_file()
    assert (fake_memory_root / TARGET_SUBDIR / "skills" / "vault-recording" / "references" / "recording-types.md").is_file()
    assert not (fake_memory_root / TARGET_SUBDIR / "skills" / "README.md").exists()
    assert not (fake_memory_root / TARGET_SUBDIR / "skills" / "personal-ontology.md").exists()


def test_second_run_skips_identical(vault_root: Path, fake_memory_root: Path) -> None:
    """内容一致时第二轮全部 skipped，不重写。"""
    _seed_vault(vault_root)
    materialize(vault_root, account="alice", softwares=["trae"])
    report = materialize(vault_root, account="alice", softwares=["trae"])

    assert report.counts()[ACTION_SKIPPED] == 10
    assert report.counts()[ACTION_COPIED] == 0


def test_conflict_when_target_edited(vault_root: Path, fake_memory_root: Path) -> None:
    """本机文件被改过时保持本机版本并报冲突。"""
    _seed_vault(vault_root)
    materialize(vault_root, account="alice", softwares=["trae"])

    target = fake_memory_root / TARGET_SUBDIR / "rules" / "rule-lint.md"
    target.write_text("我自己改的规则\n", encoding="utf-8")

    report = materialize(vault_root, account="alice", softwares=["trae"])

    assert report.counts()[ACTION_CONFLICT] == 1
    assert "我自己改的规则" in target.read_text(encoding="utf-8")
    # 源文件更新后仍不该覆盖用户手改内容
    assert report.ok is True  # 冲突不是失败，只是提示


def test_force_overwrites_with_backup(vault_root: Path, fake_memory_root: Path) -> None:
    """--force 允许覆盖，但要留下 .bak 备份。"""
    _seed_vault(vault_root)
    materialize(vault_root, account="alice", softwares=["trae"])

    target = fake_memory_root / TARGET_SUBDIR / "rules" / "rule-lint.md"
    target.write_text("我自己改的规则\n", encoding="utf-8")

    report = materialize(vault_root, account="alice", softwares=["trae"], force=True)

    assert report.counts()[ACTION_COPIED] == 1
    assert "提交前跑 lint" in target.read_text(encoding="utf-8")
    backup = target.with_suffix(".md.bak")
    assert backup.is_file()
    assert "我自己改的规则" in backup.read_text(encoding="utf-8")


def test_managed_file_updates_without_force(vault_root: Path, fake_memory_root: Path) -> None:
    """清单里登记过且未被改动的文件，源更新后应自动跟进（不需要 --force）。"""
    _seed_vault(vault_root)
    materialize(vault_root, account="alice", softwares=["trae"])

    source = vault_root / "harness" / "rules" / "rule-lint.md"
    source.write_text("提交前跑 lint 和类型检查\n", encoding="utf-8")

    report = materialize(vault_root, account="alice", softwares=["trae"])
    target = fake_memory_root / TARGET_SUBDIR / "rules" / "rule-lint.md"

    assert report.counts()[ACTION_COPIED] == 1
    assert "类型检查" in target.read_text(encoding="utf-8")


def test_manifest_records_files(vault_root: Path, fake_memory_root: Path) -> None:
    """清单记录来源路径与哈希，供下次判定是否被用户改动。"""
    _seed_vault(vault_root)
    materialize(vault_root, account="alice", softwares=["trae"])

    manifest = fake_memory_root / TARGET_SUBDIR / MANIFEST_FILENAME
    assert manifest.is_file()
    text = manifest.read_text(encoding="utf-8")
    assert "harness/rules/rule-lint.md" in text
    assert "sha256" in text


def test_dry_run_writes_nothing(vault_root: Path, fake_memory_root: Path) -> None:
    """预演阶段不得创建任何目录或文件。"""
    _seed_vault(vault_root)
    report = materialize(vault_root, account="alice", softwares=["trae"], dry_run=True)

    assert report.dry_run is True
    assert report.counts()[ACTION_COPIED] == 10  # 动作照常判定
    assert not fake_memory_root.exists()


def test_empty_vault_is_note_not_error(vault_root: Path, fake_memory_root: Path) -> None:
    """空仓库只给提示，不算失败（刚 init 的仓库就是这个状态）。"""
    for section in ("rules", "memory", "skills", "tools", "prompts"):
        (vault_root / "harness" / section).mkdir(parents=True, exist_ok=True)
    report = materialize(vault_root, account="alice", softwares=["trae"])

    assert report.ok
    assert report.notes
    assert report.actions == []


def test_software_without_memory_root(vault_root: Path) -> None:
    """没有记忆目录的软件（aider）记为 error 并说明原因。"""
    _seed_vault(vault_root)
    report = materialize(vault_root, account="alice", softwares=["aider"])

    assert report.counts()["error"] == 1
    assert "没有记忆目录" in report.actions[0].detail
    assert report.ok is False


def test_directory_skill_copies_package_files(
    vault_root: Path, fake_memory_root: Path
) -> None:
    """目录式 Skill 连同 SKILL.md、参考文档和脚本一起物化，忽略隐藏/缓存文件。"""
    _seed_vault(vault_root)
    skill_dir = vault_root / "harness" / "skills" / "demo-skill"
    (skill_dir / "references").mkdir(parents=True)
    (skill_dir / "scripts").mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: demo-skill\n---\n", encoding="utf-8")
    (skill_dir / "references" / "guide.md").write_text("参考\n", encoding="utf-8")
    (skill_dir / "scripts" / "run.py").write_text("print('ok')\n", encoding="utf-8")
    (skill_dir / ".DS_Store").write_bytes(b"hidden")
    (skill_dir / "__pycache__").mkdir()
    (skill_dir / "__pycache__" / "x.pyc").write_bytes(b"cache")

    report = materialize(vault_root, account="alice", softwares=["trae"])
    target_root = fake_memory_root / TARGET_SUBDIR / "skills" / "demo-skill"

    assert report.ok
    assert report.counts()[ACTION_COPIED] == 13
    assert (target_root / "SKILL.md").is_file()
    assert (target_root / "references" / "guide.md").is_file()
    assert (target_root / "scripts" / "run.py").is_file()
    assert not (target_root / ".DS_Store").exists()
    assert not (target_root / "__pycache__").exists()
    manifest = (fake_memory_root / TARGET_SUBDIR / MANIFEST_FILENAME).read_text(
        encoding="utf-8"
    )
    assert "skills/demo-skill/SKILL.md" in manifest

    second = materialize(vault_root, account="alice", softwares=["trae"])
    assert second.counts()[ACTION_SKIPPED] == 13


def test_private_slot_keeps_host_version(vault_root: Path, fake_memory_root: Path) -> None:
    """登记在册的宿主私有槽位：保留专有版本，公库同名件不覆盖、不进托管清单。"""
    _seed_vault(vault_root)
    target = fake_memory_root / TARGET_SUBDIR / "skills" / "vault-curation" / "SKILL.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("宿主专有版本\n", encoding="utf-8")
    _write_hosts(
        vault_root,
        """
hosts:
  - host: trae
    slots:
      - slot: vault-curation
        vault_source: harness/skills/vault-curation/SKILL.md
""",
    )

    report = materialize(vault_root, account="alice", softwares=["trae"])

    assert report.ok
    assert report.counts()[ACTION_PRIVATE] == 4
    assert report.counts()[ACTION_COPIED] == 6
    assert "宿主专有版本" in target.read_text(encoding="utf-8")
    manifest = (fake_memory_root / TARGET_SUBDIR / MANIFEST_FILENAME).read_text(
        encoding="utf-8"
    )
    assert "skills/vault-curation/" not in manifest


def test_private_slot_falls_back_to_public_when_missing(
    vault_root: Path, fake_memory_root: Path
) -> None:
    """登记了私有槽位但宿主侧缺失时，回退物化公库件作为兜底。"""
    _seed_vault(vault_root)
    _write_hosts(
        vault_root,
        """
hosts:
  - host: trae
    slots:
      - slot: vault-curation
""",
    )

    report = materialize(vault_root, account="alice", softwares=["trae"])

    target = fake_memory_root / TARGET_SUBDIR / "skills" / "vault-curation" / "SKILL.md"
    assert target.is_file()
    assert (target.parent / "references" / "self-check.md").is_file()
    assert report.counts()[ACTION_PRIVATE] == 0
    assert report.counts()[ACTION_COPIED] == 10


def test_broken_hosts_yaml_falls_back_to_public(
    vault_root: Path, fake_memory_root: Path
) -> None:
    """登记册损坏时按无私有槽位处理，公库照常物化，不阻断同步。"""
    _seed_vault(vault_root)
    _write_hosts(vault_root, ": : : 这不是合法 YAML")

    report = materialize(vault_root, account="alice", softwares=["trae"])

    assert report.ok
    assert report.counts()[ACTION_PRIVATE] == 0
    assert report.counts()[ACTION_COPIED] == 10


def test_directory_private_slot_keeps_package(
    vault_root: Path, fake_memory_root: Path
) -> None:
    """目录式私有槽位整包保留：槽位目录已存在即不覆盖，也不补公库附件。"""
    _seed_vault(vault_root)
    skill_dir = vault_root / "harness" / "skills" / "demo-skill"
    (skill_dir / "references").mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text("---\nname: demo-skill\n---\n", encoding="utf-8")
    (skill_dir / "references" / "guide.md").write_text("公库参考\n", encoding="utf-8")

    private_dir = fake_memory_root / TARGET_SUBDIR / "skills" / "demo-skill"
    private_dir.mkdir(parents=True, exist_ok=True)
    (private_dir / "SKILL.md").write_text("宿主专有 SKILL\n", encoding="utf-8")
    _write_hosts(
        vault_root,
        """
hosts:
  - host: trae
    slots:
      - slot: demo-skill
""",
    )

    report = materialize(vault_root, account="alice", softwares=["trae"])

    assert report.ok
    assert report.counts()[ACTION_PRIVATE] == 2
    assert "宿主专有 SKILL" in (private_dir / "SKILL.md").read_text(encoding="utf-8")
    assert not (private_dir / "references").exists()
    manifest = (fake_memory_root / TARGET_SUBDIR / MANIFEST_FILENAME).read_text(
        encoding="utf-8"
    )
    assert "skills/demo-skill/" not in manifest
