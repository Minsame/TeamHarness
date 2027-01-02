"""金库入口文档、项目登记与技能安装测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from server.vault import projects, skills
from server.vault.cli import main
from server.vault.layout import ENTRY_GUIDE_RELPATH, INDEX_FILENAME, ensure_layout


def test_layout_creates_entry_guide_and_project_section(vault_root: Path) -> None:
    ensure_layout(vault_root, account="alice")
    guide = vault_root / ENTRY_GUIDE_RELPATH
    assert guide.is_file()
    text = guide.read_text(encoding="utf-8")
    assert "vault-recording" in text
    assert "harness project init" in text
    assert "requests/<device_id>" in text
    recording = (vault_root / "harness/skills/vault-recording/references/recording-types.md").read_text(encoding="utf-8")
    assert "项目接入与项目级内容" in recording
    listed = {item.name: item for item in skills.list_skills(vault_root)}
    assert listed["vault-recording"].kind == "directory"
    assert listed["vault-recording"].version == "2"
    assert listed["vault-curation"].kind == "directory"
    assert "README" not in listed


def test_project_init_registers_index_and_is_idempotent(vault_root: Path) -> None:
    ensure_layout(vault_root, account="alice")
    first = projects.init_project(vault_root, "demo")
    assert first["registered"] is True
    assert first["projects"] == ["demo"]
    for sub in ("rules", "gotchas", "scenarios", "docs"):
        assert (vault_root / "projects" / "demo" / sub).is_dir()
    assert (vault_root / "projects/demo/docs/decisions.md").is_file()
    assert (vault_root / "projects/demo/docs/todo.md").is_file()
    index = (vault_root / INDEX_FILENAME).read_text(encoding="utf-8")
    assert '"demo"' in index
    assert "projects: 1" in index

    second = projects.init_project(vault_root, "其它项目")
    assert second["projects"] == ["demo", "其它项目"]
    again = projects.init_project(vault_root, "demo")
    assert again["registered"] is False
    assert again["created_dirs"] == []
    assert again["created_files"] == []
    assert projects.list_projects(vault_root) == ["demo", "其它项目"]

    with pytest.raises(projects.ProjectError):
        projects.init_project(vault_root, "../escape")


def test_skill_list_and_install_directory_and_flat(vault_root: Path, tmp_path: Path) -> None:
    ensure_layout(vault_root, account="alice")
    skill_dir = vault_root / "harness/skills/demo-pack"
    (skill_dir / "references").mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: demo-pack\ndescription: 演示技能包\n---\n正文\n", encoding="utf-8"
    )
    (skill_dir / "references/note.md").write_text("参考", encoding="utf-8")
    (skill_dir / "scripts").mkdir()
    (skill_dir / "scripts/run.py").write_text("print('ok')\n", encoding="utf-8")
    (skill_dir / "__pycache__").mkdir()
    (skill_dir / "__pycache__/x.pyc").write_bytes(b"ignore")
    (vault_root / "harness/skills/flat.md").write_text(
        "---\nname: flat\ndescription: 平铺技能\n---\n正文\n", encoding="utf-8"
    )

    listed = {item.name: item for item in skills.list_skills(vault_root)}
    assert listed["demo-pack"].kind == "directory"
    assert listed["flat"].kind == "file"
    assert listed["flat"].description == "平铺技能"

    target = tmp_path / "trae-skills"
    installed = skills.install_skill(vault_root, "demo-pack", target)
    assert installed["action"] == "copied"
    assert installed["copied"] == 3
    assert (target / "demo-pack/SKILL.md").is_file()
    assert (target / "demo-pack/references/note.md").is_file()
    assert not (target / "demo-pack/__pycache__").exists()

    again = skills.install_skill(vault_root, "demo-pack", target)
    assert again["action"] == "skipped"
    assert again["copied"] == 0

    flat_result = skills.install_skill(vault_root, "flat", target)
    assert flat_result["action"] == "copied"
    assert (target / "flat/SKILL.md").is_file()

    # 目标被改动后不静默覆盖；显式 force 才覆盖
    (target / "flat/SKILL.md").write_text("用户改过", encoding="utf-8")
    with pytest.raises(skills.SkillError):
        skills.install_skill(vault_root, "flat", target)
    forced = skills.install_skill(vault_root, "flat", target, force=True)
    assert forced["action"] == "copied"
    assert forced["overwritten"] == ["flat/SKILL.md"]
    assert "平铺技能" in (target / "flat/SKILL.md").read_text(encoding="utf-8")

    with pytest.raises(skills.SkillError):
        skills.install_skill(vault_root, "not-exists", target)
    with pytest.raises(skills.SkillError):
        skills.install_skill(vault_root, "../escape", target)


def test_cli_project_and_skill_commands(
    app_home: Path, vault_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ensure_layout(vault_root, account="alice")
    assert main(["login", "alice", "--local-root", str(vault_root)]) == 0
    capsys.readouterr()
    code = main(["project", "init", "demo", "--account", "alice", "--json"])
    assert code == 0
    payload = __import__("json").loads(capsys.readouterr().out)
    assert payload["project"] == "demo"
    assert payload["registered"] is True

    assert main(["project", "list", "--account", "alice"]) == 0
    assert "demo" in capsys.readouterr().out

    target = tmp_path / "skills"
    assert main(["skill", "list", "--account", "alice"]) == 0
    assert "vault-curation" in capsys.readouterr().out
    assert (
        main(
            [
                "skill",
                "install",
                "vault-curation",
                "--target",
                str(target),
                "--account",
                "alice",
                "--json",
            ]
        )
        == 0
    )
    payload = __import__("json").loads(capsys.readouterr().out)
    assert payload["name"] == "vault-curation"
    assert (target / "vault-curation/SKILL.md").is_file()
