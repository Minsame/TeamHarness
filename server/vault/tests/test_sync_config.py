"""按项目同步开关的单元测试：配置解析与路径判定。"""

from __future__ import annotations

from pathlib import Path

import pytest

from server.vault.sync_config import (
    disabled_projects,
    is_upload_disabled,
    load_project_config,
    project_of,
)


def _write(root: Path, project: str, body: str) -> None:
    cfg = root / "projects" / project / "sync.yaml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(body, encoding="utf-8")


def test_missing_config_uploads(tmp_path: Path) -> None:
    cfg = load_project_config(tmp_path, "alpha")
    assert cfg.upload is True
    assert cfg.note == ""


def test_upload_false_disables(tmp_path: Path) -> None:
    _write(tmp_path, "alpha", "upload: false\n")
    cfg = load_project_config(tmp_path, "alpha")
    assert cfg.upload is False
    assert disabled_projects(tmp_path) == {"alpha"}


def test_upload_true_explicit(tmp_path: Path) -> None:
    _write(tmp_path, "alpha", "upload: true\n")
    assert load_project_config(tmp_path, "alpha").upload is True
    assert disabled_projects(tmp_path) == set()


def test_non_bool_upload_treated_as_upload(tmp_path: Path) -> None:
    _write(tmp_path, "alpha", "upload: maybe\n")
    cfg = load_project_config(tmp_path, "alpha")
    assert cfg.upload is True
    assert "非布尔" in cfg.note


def test_malformed_yaml_treated_as_upload(tmp_path: Path) -> None:
    _write(tmp_path, "alpha", "upload: [unclosed\n")
    cfg = load_project_config(tmp_path, "alpha")
    assert cfg.upload is True
    assert "损坏" in cfg.note


def test_non_mapping_config_treated_as_upload(tmp_path: Path) -> None:
    _write(tmp_path, "alpha", "- just\n- a list\n")
    cfg = load_project_config(tmp_path, "alpha")
    assert cfg.upload is True
    assert "非映射" in cfg.note


def test_disabled_projects_skips_files_and_other_dirs(tmp_path: Path) -> None:
    _write(tmp_path, "alpha", "upload: false\n")
    _write(tmp_path, "beta", "upload: false\n")
    # 顶层散落文件不应被当成项目
    (tmp_path / "projects" / "notes.md").parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "projects" / "notes.md").write_text("x", encoding="utf-8")
    assert disabled_projects(tmp_path) == {"alpha", "beta"}


def test_project_of_path() -> None:
    assert project_of("projects/alpha/rules/x.md") == "alpha"
    assert project_of("harness/rules/x.md") == ""
    assert project_of("projects/alpha") == "alpha"


def test_is_upload_disabled() -> None:
    disabled = {"alpha"}
    assert is_upload_disabled("projects/alpha/rules/x.md", disabled) is True
    assert is_upload_disabled("projects/beta/rules/x.md", disabled) is False
    assert is_upload_disabled("harness/rules/x.md", disabled) is False
