"""按项目的出站同步开关：`projects/<项目>/sync.yaml`。

`upload: false` 表示该项目的本地改动不随 `harness sync` 提交、推送；
只影响出站（本机 → 远端），入站拉取照常，远端已有内容不会被本地开关挡掉。

配置缺失或损坏时一律按「可上传」处理：宁可把私有改动留在工作区由人再判断，
也不要因为一份坏配置把其它项目的改动一起吞掉。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

CONFIG_FILENAME = "sync.yaml"


@dataclass
class ProjectSyncConfig:
    """单个项目的同步配置。"""

    project: str
    upload: bool = True
    note: str = ""


def _config_path(root: Path, project: str) -> Path:
    return Path(root) / "projects" / project / CONFIG_FILENAME


def load_project_config(root: Path | str, project: str) -> ProjectSyncConfig:
    """读取某项目的同步配置；缺文件 / 损坏 / 字段类型异常时按可上传处理。"""
    path = _config_path(Path(root), project)
    if not path.is_file():
        return ProjectSyncConfig(project=project)

    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        return ProjectSyncConfig(
            project=project, upload=True, note=f"配置损坏，按可上传处理：{exc}"
        )
    if not isinstance(data, dict):
        return ProjectSyncConfig(project=project, upload=True, note="配置非映射，按可上传处理")

    raw = data.get("upload")
    if raw is None:
        return ProjectSyncConfig(project=project, upload=True)
    if isinstance(raw, bool):
        return ProjectSyncConfig(project=project, upload=raw)
    return ProjectSyncConfig(
        project=project, upload=True, note="upload 非布尔值，按可上传处理"
    )


def disabled_projects(root: Path | str) -> set[str]:
    """返回关闭出站上传的项目名集合。"""
    projects_dir = Path(root) / "projects"
    if not projects_dir.is_dir():
        return set()
    disabled: set[str] = set()
    for child in sorted(projects_dir.iterdir()):
        if not child.is_dir():
            continue
        if not load_project_config(root, child.name).upload:
            disabled.add(child.name)
    return disabled


def project_of(rel_path: str) -> str:
    """从仓库相对路径取项目名；非 `projects/<p>/` 路径返回空串。"""
    parts = Path(rel_path).parts
    if len(parts) < 2 or parts[0] != "projects":
        return ""
    return parts[1]


def is_upload_disabled(rel_path: str, disabled: set[str]) -> bool:
    """判断相对路径是否落在被关闭上传的项目目录下。"""
    return project_of(rel_path) in disabled


__all__ = [
    "CONFIG_FILENAME",
    "ProjectSyncConfig",
    "disabled_projects",
    "is_upload_disabled",
    "load_project_config",
    "project_of",
]
