"""vault 仓库骨架：目录约定与默认文件。

设计原则：
- **只创建缺的东西，绝不覆盖已有内容**。用户手改过的 MEMORY.md 被模板冲掉，
  代价远高于少一个空目录，所以所有写文件动作都先判存在。
- 骨架与 `REDESIGN_PERSONAL_VAULT.md` 第 3 节一致，唯一差异是暂不生成
  `mapping.yaml`：旧 mapping 的 `root` 假设「仓库本身就是软件记忆目录」，
  新模型里二者分离，映射语义要到 M4 重写，现在生成只会留下一个错误配置。
- 空目录 Git 不跟踪，因此分子目录靠运行期补建（物化阶段会 mkdir），
  另写 `harness/README.md` 说明结构，让新克隆的仓库仍能看出意图。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from server.vault.core_templates import (
    CORE_GUIDE_FILES,
    CURATION_SKILL_RELPATH,
    CURATION_SKILL_TEMPLATE,
    ENTRY_GUIDE_RELPATH,
    ENTRY_GUIDE_TEMPLATE,
    HARNESS_README,
    HARNESS_README_PATH,
    LEGACY_CORE_SHA256,
    LEGACY_FLAT_SKILLS,
    ONTOLOGY_SKILL_RELPATH,
    ONTOLOGY_SKILL_TEMPLATE,
    RECORDING_SKILL_RELPATH,
    RECORDING_SKILL_TEMPLATE,
    SKILLS_README_PATH,
)
from server.vault.prompts import BUILTIN_PROMPTS, PROMPTS_DIR_RELPATH, prompt_file_content

# 与 client 包一致的目录名（.teamharness 下的配置文件跨模块共用）
CONFIG_DIR = ".teamharness"
VAULT_CONFIG_FILENAME = "vault.yaml"
PIPELINE_CONFIG_FILENAME = "pipeline.yaml"
PIPELINE_CONFIG_RELPATH = f"{CONFIG_DIR}/{PIPELINE_CONFIG_FILENAME}"

# harness 下的五个资产分区，与既有 AssetType 一一对应
HARNESS_SECTIONS: tuple[str, ...] = ("rules", "memory", "skills", "tools", "prompts")

# 骨架目录（相对仓库根，POSIX 风格统一存储）
#
# 刻意不含 conversations/：对话原文不入库（详见第 3.1 节）。踩坑 G0xx 本身就是
# 对犯错场景的复现，带着复现步骤，等价于留住了关键上下文；存原文只会让仓库
# 无限膨胀，还换不来额外收益。
VAULT_DIRS: tuple[str, ...] = (
    "harness",
    *(f"harness/{section}" for section in HARNESS_SECTIONS),
    "harness/references",
    "projects",
    CONFIG_DIR,
)

# 项目级子目录：新增项目时按此结构补建（不预建空项目）
PROJECT_SUBDIRS: tuple[str, ...] = ("rules", "gotchas", "scenarios", "docs")

IDENTITY_FILENAME = "MEMORY.md"
INDEX_FILENAME = "INDEX.md"
GITATTRIBUTES_FILENAME = ".gitattributes"
GITIGNORE_FILENAME = ".gitignore"

# 环节配置：默认全走内置实现，可把某个环节整体替换成自定义函数
DEFAULT_PIPELINE_CONFIG = """# TeamHarness 环节配置：每个环节默认走内置实现（builtin）
# 要把某个环节整体替换掉，把 handler 改成 "包.模块:函数"；options 会原样传给该实现
# 六环节：trigger（触发）→ record（记录）→ sync（同步）→ distill（提炼）→ validate（验收）→ use（使用）
stages:
  trigger:
    handler: builtin
  record:
    handler: builtin
  sync:
    handler: builtin
  distill:
    handler: builtin
  validate:
    handler: builtin
    options:
      high_confidence: 0.75
      max_probes: 2
      behavior_test: true
      use_local_evidence: true
  use:
    handler: builtin
"""

# ---------------------------------------------------------------------------
# 默认文件内容
# ---------------------------------------------------------------------------

DEFAULT_INDEX = """# INDEX

level: vault
vault: true

# 项目登记表：新增项目必须在这里登记（沿用「防孤岛」规则）
projects: []

counts:
  projects: 0
"""

DEFAULT_IDENTITY = """# 本体背景

> 这份文件是跨设备、跨账号共享的「我是谁、我在做什么」的常驻上下文。
> 换电脑或换 coding 软件后，agent 应先读这一份，再决定去召回哪些资产。
> 正文由本人维护；服务端只做索引与摘要，不改写这里的内容。

## 身份与角色

（待填：职业、角色、主要职责）

## 长期技术栈与偏好

（待填：语言、框架、工程约定、禁用写法）

## 当前主线

（待填：正在推进的项目目标与关键约束）
"""

DEFAULT_GITATTRIBUTES = """# 全仓库统一 LF，防止 Windows 机器的 CRLF 把每一行都变成变更
* text=auto eol=lf

# JSON 快照（manifest 等）按二进制对待，减少无意义 diff
*.json binary
"""

DEFAULT_GITIGNORE = """# 显式密钥目录：永远不进仓库（替换原方案的 private/ 隔离规则）
secret/

# 两侧都改时的远端留档：本地审计材料，不该随仓库传播，否则越积越多
sync-conflicts/

# 夜间分析的产出与待确认队列：由服务端生成、客户端拉取，
# 提交回仓库会和服务端产物打架（服务端严格只读仓库）
distilled/

# 本机缓存与派生索引
.harness-cache/

# 本机专有覆盖（如服务端地址、个人路径）
*.local.yaml
"""

@dataclass
class LayoutResult:
    """骨架初始化结果。

    created_dirs / created_files 用于 CLI 报告；skipped_files 表示「文件已存在，
    按保护规则跳过」，这是正常情况（例如用户已经改过 MEMORY.md）。
    """

    root: Path
    created_dirs: list[str] = field(default_factory=list)
    created_files: list[str] = field(default_factory=list)
    skipped_files: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        """是否有实际改动（用于判断要不要提示用户提交）。"""
        return bool(self.created_dirs or self.created_files)


def vault_config_content(account: str) -> str:
    """生成 .teamharness/vault.yaml 内容。

    这里声明的口径是**约定**而不是生效开关：M2 的 sync 与 M3 的夜间批会读它，
    把口径写进仓库是为了让配置跟着资产一起走，换机时不用另配一份。
    """
    data: dict[str, Any] = {
        "vault_version": 2,
        "account": account,
        "layout": {
            "rules": "harness/rules/",
            "projects": "projects/",
            "gotchas": "projects/<project>/gotchas/",
            "scenarios": "projects/<project>/scenarios/",
        },
        "assets": {
            # ID 前缀决定语义与层级，注入时据此区分用法：
            # R 直接遵守，G 先判断复现条件是否命中
            "rule_prefix": "R",
            "gotcha_prefix": "G",
            "scenario_prefix": "S",
            "archive_prefix": "E",
        },
        "sync": {
            # 本机磁盘是写时权威；同步只在三个时刻发生，非常驻
            "auto_commit": True,
            # 两侧都改时保留本机版本，远端整份落到 sync-conflicts/<时间戳>/
            "conflict_policy": "local_wins",
            # 请求审查策略：manual=严格 PR（默认，不自动合并裸请求分支）；auto=基座阶段显式开启
            "review_policy": "manual",
            # 严格 PR 合并前要求的平台审批通过人数（Gitee assignees.accept / GitHub APPROVED）
            "required_approvals": 1,
        },
        "materialize": {
            # 默认不覆盖本机已有文件，保护用户手改
            "overwrite": False,
        },
    }
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def _normalized_sha256(path: Path) -> str:
    """按 LF 规范化后计算文件哈希，消除 Windows CRLF 对旧模板识别的影响。"""
    try:
        data = path.read_bytes().replace(b"\r\n", b"\n")
    except OSError as exc:
        raise OSError(f"无法读取核心引导文件：{path}") from exc
    return hashlib.sha256(data).hexdigest()


def _has_core_text(target: Path) -> bool:
    """核心引导文件存在且正文非空；读取失败带路径抛错。"""
    if not target.is_file():
        return False
    try:
        return bool(target.read_text(encoding="utf-8", errors="replace").strip())
    except OSError as exc:
        raise OSError(f"无法读取核心引导文件：{target}") from exc


def _write_core_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="\n")


def _migrate_flat_skills(base: Path) -> list[str]:
    """把与旧内置模板完全一致的平铺技能迁成目录式包；用户改过的旧文件保留。"""
    changed: list[str] = []
    core_map = dict(CORE_GUIDE_FILES)
    for name, rel in LEGACY_FLAT_SKILLS:
        flat = base / rel
        if not flat.is_file():
            continue
        was_blank = not _has_core_text(flat)
        if not was_blank and _normalized_sha256(flat) != LEGACY_CORE_SHA256.get(rel, ""):
            continue
        prefix = f"harness/skills/{name}/"
        for key, content in core_map.items():
            if not key.startswith(prefix):
                continue
            target = base / key
            if _has_core_text(target):
                continue
            _write_core_text(target, content)
            changed.append(key)
        flat.unlink()
        changed.append(rel)
    return changed


def _upgrade_legacy_guides(base: Path) -> list[str]:
    """旧内置 AGENTS/README/本体参考文档哈希完全一致时替换为新模板。"""
    changed: list[str] = []
    core_map = dict(CORE_GUIDE_FILES)
    for rel in ("AGENTS.md", "harness/README.md", ONTOLOGY_SKILL_RELPATH):
        target = base / rel
        if not target.is_file():
            continue
        if _normalized_sha256(target) == LEGACY_CORE_SHA256.get(rel, ""):
            _write_core_text(target, core_map[rel])
            changed.append(rel)
    return changed


def _record_core_changes(base: Path, repaired: list[str]) -> None:
    """为自动修复/迁移的技能与本体资产补生成变更记录，保证同步审查可通过。"""
    from server.vault import changes

    tracked = [rel for rel in repaired if changes.is_tracked_asset_path(rel)]
    if not tracked:
        return
    changes.record_change(
        base,
        targets=tracked,
        reason="初始化或升级内置金库核心引导文件（目录式 Skill 与入口文档）",
        scenario="启动、同步或初始化时自动修复/迁移内置模板，且保留用户自定义内容",
        action="update",
        source="core_guide",
        source_tool="teamharness",
        notes="由 repair_core_files 自动生成，用于覆盖自动修复/迁移的可见资产路径。",
    )


def repair_core_files(root: Path | str) -> list[str]:
    """升级旧核心模板并补回缺失/空白的核心引导文件，返回本次变更路径。

    旧平铺技能与 AGENTS/README 仅在内容与 v0.1.7 内置模板哈希一致时迁移；
    用户改过的内容保持原样，并跳过对应新目录的补齐，避免同名技能重复。
    """
    base = Path(root)
    repaired = _migrate_flat_skills(base)
    repaired.extend(_upgrade_legacy_guides(base))
    blocked = {
        name
        for name, rel in LEGACY_FLAT_SKILLS
        if (base / rel).is_file()
    }
    for rel, content in CORE_GUIDE_FILES:
        parts = rel.split("/")
        if len(parts) > 3 and parts[:2] == ["harness", "skills"] and parts[2] in blocked:
            continue
        target = base / rel
        if _has_core_text(target):
            continue
        _write_core_text(target, content)
        repaired.append(rel)
    _record_core_changes(base, repaired)
    return repaired


def _write_if_missing(path: Path, content: str, *, result: LayoutResult) -> None:
    """存在则跳过，不存在则写入（骨架的唯一写文件入口）。"""
    rel = str(path).replace("\\", "/")
    if path.exists():
        result.skipped_files.append(rel)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    result.created_files.append(rel)


def ensure_layout(root: Path | str, *, account: str) -> LayoutResult:
    """初始化 vault 骨架（幂等）。

    Args:
        root: vault 仓库根目录（可以还不存在，或是一个刚 clone 下来的空仓库）。
        account: 仓库归属账号，写入 vault.yaml 作为声明。

    Returns:
        LayoutResult：本次实际创建了什么、跳过了什么。
    """
    if not account or not account.strip():
        raise ValueError("account 不能为空：vault 骨架需要记录归属账号")

    base = Path(root)
    result = LayoutResult(root=base)

    # 1. 目录：先建父再建子，重复创建不会报错，但仍按实际新增记账
    for rel in VAULT_DIRS:
        target = base / rel
        if target.is_dir():
            continue
        target.mkdir(parents=True, exist_ok=True)
        result.created_dirs.append(rel)

    # 2. 普通骨架文件存在即跳过；核心引导统一交给 repair_core_files
    #    完成旧模板迁移与缺失/空白补回，避免平铺旧技能与目录式新技能并存。
    _write_if_missing(base / IDENTITY_FILENAME, DEFAULT_IDENTITY, result=result)
    _write_if_missing(base / INDEX_FILENAME, DEFAULT_INDEX, result=result)
    _write_if_missing(base / GITATTRIBUTES_FILENAME, DEFAULT_GITATTRIBUTES, result=result)
    _write_if_missing(base / GITIGNORE_FILENAME, DEFAULT_GITIGNORE, result=result)
    _write_if_missing(
        base / CONFIG_DIR / VAULT_CONFIG_FILENAME,
        vault_config_content(account),
        result=result,
    )
    _write_if_missing(
        base / PIPELINE_CONFIG_RELPATH,
        DEFAULT_PIPELINE_CONFIG,
        result=result,
    )
    for name in BUILTIN_PROMPTS:
        _write_if_missing(
            base / PROMPTS_DIR_RELPATH / f"{name}.md",
            prompt_file_content(name),
            result=result,
        )

    result.created_files.extend(repair_core_files(base))
    return result


def ensure_project(root: Path | str, project: str) -> list[str]:
    """为某个项目补建子目录，返回本次新建的相对路径。

    项目目录不预建：`projects/` 下有什么，就代表真正在做的项目有哪些，
    预建一堆空壳只会让 `INDEX.md` 的登记失去意义。
    """
    base = Path(root)
    created: list[str] = []
    for sub in PROJECT_SUBDIRS:
        rel = f"projects/{project}/{sub}"
        target = base / "projects" / project / sub
        if target.is_dir():
            continue
        target.mkdir(parents=True, exist_ok=True)
        created.append(rel)
    return created


def vault_summary(root: Path | str) -> dict[str, Any]:
    """统计 vault 现状，供 `status` 与 bootstrap 报告使用。

    统计失败一律降级为 0，不让「目录不存在」这种正常状态抛出异常。
    """
    base = Path(root)

    def _count_md(directory: Path, pattern: str = "*.md") -> int:
        if not directory.is_dir():
            return 0
        return sum(1 for p in directory.glob(pattern) if p.is_file())

    def _count_skills(directory: Path) -> int:
        """统计 skills 分区：平铺技能 + 目录式 SKILL.md 包，README 不算技能。"""
        if not directory.is_dir():
            return 0
        flat = sum(
            1
            for p in directory.glob("*.md")
            if p.is_file() and p.name.lower() != "readme.md"
        )
        packages = sum(
            1
            for item in directory.iterdir()
            if item.is_dir() and (item / "SKILL.md").is_file()
        )
        return flat + packages

    sections: dict[str, int] = {}
    for section in HARNESS_SECTIONS:
        directory = base / "harness" / section
        sections[section] = (
            _count_skills(directory) if section == "skills" else _count_md(directory)
        )

    projects_dir = base / "projects"
    projects = (
        sorted(p.name for p in projects_dir.iterdir() if p.is_dir())
        if projects_dir.is_dir()
        else []
    )

    # 三层资产分开统计：混在一起看不出「规则沉淀到哪一层了」
    rule_total = sections.get("rules", 0)
    gotcha_total = 0
    scenario_total = 0
    for name in projects:
        project_dir = projects_dir / name
        gotcha_total += _count_md(project_dir / "gotchas")
        scenario_total += _count_md(project_dir / "scenarios")
        rule_total += _count_md(project_dir / "rules")

    return {
        "has_git": (base / ".git").exists(),
        "harness": sections,
        "harness_total": sum(sections.values()),
        "projects": projects,
        "rules_total": rule_total,
        "gotchas_total": gotcha_total,
        "scenario_total": scenario_total,
        "has_identity": (base / IDENTITY_FILENAME).is_file(),
    }


__all__ = [
    "CONFIG_DIR",
    "CORE_GUIDE_FILES",
    "CURATION_SKILL_RELPATH",
    "CURATION_SKILL_TEMPLATE",
    "DEFAULT_GITATTRIBUTES",
    "DEFAULT_GITIGNORE",
    "DEFAULT_IDENTITY",
    "DEFAULT_INDEX",
    "ENTRY_GUIDE_RELPATH",
    "ENTRY_GUIDE_TEMPLATE",
    "GITATTRIBUTES_FILENAME",
    "GITIGNORE_FILENAME",
    "HARNESS_README",
    "HARNESS_README_PATH",
    "HARNESS_SECTIONS",
    "IDENTITY_FILENAME",
    "INDEX_FILENAME",
    "LayoutResult",
    "ONTOLOGY_SKILL_RELPATH",
    "ONTOLOGY_SKILL_TEMPLATE",
    "PIPELINE_CONFIG_FILENAME",
    "PIPELINE_CONFIG_RELPATH",
    "PROJECT_SUBDIRS",
    "RECORDING_SKILL_RELPATH",
    "RECORDING_SKILL_TEMPLATE",
    "SKILLS_README_PATH",
    "DEFAULT_PIPELINE_CONFIG",
    "VAULT_CONFIG_FILENAME",
    "VAULT_DIRS",
    "ensure_layout",
    "ensure_project",
    "repair_core_files",
    "vault_config_content",
    "vault_summary",
]

