"""项目档案 job：把某项目的规则 + 踩坑 + 决策整理成 docs 草稿。

与夜间批同一取径：**服务端只产草稿，不改仓库、不 commit**。
草稿落在 `distilled/projects/<项目>/dossier/`（`distilled/` 在 .gitignore 里），
由客户端 `harness dossier --apply` 落地到 `projects/<项目>/docs/`。

为什么不直接写进 docs：服务端回写仓库会和客户端同步双写冲突（见第 9 节风险表），
而且模型起草的东西必须先让人看到、由客户端落地这一道闸。

有模型时起草三份文档；没模型或调用失败时降级为确定性版本——
确定性版本同样有用：overview 是资产索引，decisions 保留现有记录，
todo 保留未完成项并列出「还没有可回测场景的踩坑」。
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from server.vault import git_ops
from server.vault.manifest import compute_hash
from server.vault.nightly import AssetRecord, scan_assets

# 草稿文件名（与 docs/ 下保持一致）
DOSSIER_FILES: tuple[str, ...] = ("overview.md", "decisions.md", "todo.md")

# 草稿相对仓库根的位置；docs/ 是客户端落地位置
DOSSIER_DIR_TEMPLATE = "distilled/projects/{project}/dossier"
DOCS_DIR_TEMPLATE = "projects/{project}/docs"

# 客户端落地状态（记录「上次由 dossier 写进来的哈希」，用于识别用户手改）
STATE_TEMPLATE = "distilled/dossier-state/{project}.json"

PROMPT_VERSION = "dossier-v1"

# 单条资产送进模型的正文上限
BODY_LIMIT = 1200

# 一次最多送多少条资产给模型，避免超大项目烧爆窗口
MAX_ASSETS_IN_PROMPT = 80

# 备份目录模板（与 manifest.adopt 的备份根保持一致）
BACKUP_DIR_TEMPLATE = "distilled/backup/{ts}/projects/{project}/docs"


class DossierError(RuntimeError):
    """项目档案生成失败（项目不存在等），CLI 直接展示其消息。"""


def _utcnow_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _write_text(path: Path, content: str) -> None:
    """UTF-8 + LF 写文件（理由同 sync：避免 Windows 换行转换制造假 diff）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)


def _ensure_trailing_newline(text: str) -> str:
    """统一尾换行：指纹按最终写入文本算，否则客户端永远判「内容不同」。"""
    return text if text.endswith("\n") else text + "\n"


def _statement(record: AssetRecord, limit: int = 120) -> str:
    """资产正文压成一行摘要。"""
    for line in record.body.splitlines():
        stripped = " ".join(line.split())
        if stripped and not stripped.startswith("#"):
            return stripped[:limit]
    return ""


def _read_text(path: Path) -> str:
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


# ---------------------------------------------------------------------------
# 输入汇总
# ---------------------------------------------------------------------------


@dataclass
class ProjectDigest:
    """写档案需要的全部输入。"""

    project: str
    assets: list[AssetRecord] = field(default_factory=list)  # 本项目资产
    global_rules: list[AssetRecord] = field(default_factory=list)  # 顶层规则
    existing_docs: dict[str, str] = field(default_factory=dict)
    gotchas_without_scenario: list[AssetRecord] = field(default_factory=list)

    def by_kind(self, kind: str) -> list[AssetRecord]:
        return [a for a in self.assets if a.kind == kind]


def collect_digest(root: Path | str, project: str) -> ProjectDigest:
    """汇总某项目的规则、踩坑、场景与现有文档。"""
    base = Path(root)
    project_dir = base / "projects" / project
    if not project_dir.is_dir():
        existing = sorted(p.name for p in (base / "projects").iterdir() if p.is_dir()) if (base / "projects").is_dir() else []
        raise DossierError(f"项目不存在：{project}（现有项目：{'、'.join(existing) or '无'}）")

    all_assets = scan_assets(base)
    assets = [a for a in all_assets if a.project == project and a.kind in ("rule", "gotcha", "scenario")]
    global_rules = [a for a in all_assets if not a.project and a.kind == "rule"]

    scenarios_text = "\n".join(a.raw for a in assets if a.kind == "scenario")
    gotchas_without_scenario = [
        g for g in assets if g.kind == "gotcha" and g.asset_id not in scenarios_text
    ]

    docs_dir = project_dir / "docs"
    existing_docs = {name: _read_text(docs_dir / name) for name in DOSSIER_FILES}
    return ProjectDigest(
        project=project,
        assets=assets,
        global_rules=global_rules,
        existing_docs=existing_docs,
        gotchas_without_scenario=gotchas_without_scenario,
    )


# ---------------------------------------------------------------------------
# 确定性草稿
# ---------------------------------------------------------------------------


def _meta_line(mode: str, commit: str, generated_at: str) -> str:
    commit_part = f"来源 commit `{commit[:12]}`" if commit else "无 commit 锚点"
    return f"> 由 harness dossier 生成（{mode}）；{commit_part}；生成时间 {generated_at}"


def _render_overview(digest: ProjectDigest, *, mode: str, commit: str, generated_at: str) -> str:
    project = digest.project
    rules = digest.by_kind("rule")
    gotchas = digest.by_kind("gotcha")
    scenarios = digest.by_kind("scenario")

    lines = [
        f"# {project} 项目档案",
        "",
        _meta_line(mode, commit, generated_at),
        "",
        "## 概览",
        "",
        f"- 项目规则：{len(rules)} 条 ｜ 踩坑：{len(gotchas)} 条 ｜ 场景：{len(scenarios)} 条",
        f"- 适用的全局规则：{len(digest.global_rules)} 条",
        "",
    ]

    def section(title: str, records: list[AssetRecord]) -> None:
        lines.extend([f"## {title}", ""])
        if not records:
            lines.extend(["- （暂无）", ""])
            return
        for record in records:
            statement = _statement(record)
            suffix = f"：{statement}" if statement else ""
            lines.append(f"- **{record.asset_id}** {record.title}{suffix}")
        lines.append("")

    section("规则", rules)
    section("踩坑", gotchas)
    section("场景", scenarios)
    section("适用的全局规则", digest.global_rules)
    return "\n".join(lines).rstrip() + "\n"


def _render_decisions(digest: ProjectDigest, *, mode: str, commit: str, generated_at: str) -> str:
    existing = digest.existing_docs.get("decisions.md", "")
    if existing.strip():
        # 已有决策记录是用户维护的正文：确定性模式原样保留，不做改写
        return _ensure_trailing_newline(existing)
    return (
        f"# {digest.project} 决策记录\n"
        "\n"
        f"{_meta_line(mode, commit, generated_at)}\n"
        "\n"
        "<!-- 每条决策写成 `## YYYY-MM-DD 决策标题` 或 `- YYYY-MM-DD 决策内容`，harness resume 会按日期过滤 -->\n"
        "\n"
        "- （暂无）\n"
    )


def _render_todo(digest: ProjectDigest, *, mode: str, commit: str, generated_at: str) -> str:
    existing = digest.existing_docs.get("todo.md", "")
    lines: list[str] = []
    if existing.strip():
        lines.append(existing.rstrip())
        lines.append("")
    else:
        lines.extend(
            [
                f"# {digest.project} 待办",
                "",
                _meta_line(mode, commit, generated_at),
                "",
                "<!-- 未完成用 `- [ ]`，已完成用 `- [x]` -->",
                "",
            ]
        )

    generated: list[str] = []
    for gotcha in digest.gotchas_without_scenario:
        generated.append(
            f"- [ ] 为踩坑 {gotcha.asset_id}「{gotcha.title}」补充可回测场景（scenarios）"
        )
    if generated:
        lines.extend(["## 待补齐（自动生成）", ""])
        lines.extend(generated)
        lines.append("")

    if not existing.strip() and not generated:
        lines.append("- （暂无）")
    return "\n".join(lines).rstrip() + "\n"


def deterministic_docs(
    digest: ProjectDigest, *, commit: str, generated_at: str, mode: str = "确定性"
) -> dict[str, str]:
    """无模型时的三份草稿。"""
    return {
        "overview.md": _render_overview(
            digest, mode=mode, commit=commit, generated_at=generated_at
        ),
        "decisions.md": _render_decisions(
            digest, mode=mode, commit=commit, generated_at=generated_at
        ),
        "todo.md": _render_todo(digest, mode=mode, commit=commit, generated_at=generated_at),
    }


# ---------------------------------------------------------------------------
# 模型起草
# ---------------------------------------------------------------------------

_SYSTEM_PROMPT = """你是个人知识库的项目档案整理助手。输入是某个项目的规则、踩坑、场景、
现有文档与适用的全局规则；你要产出三份 Markdown 草稿：

- overview：项目档案。包含项目概览、约定的要点（引用资产 ID，不要编造输入里没有的资产）、
  规则 / 踩坑 / 场景索引。
- decisions：决策记录。在现有决策记录基础上增量整理，不得删掉现有条目；
  每条决策单独一行，格式为 `- YYYY-MM-DD 决策内容`，日期确实无法确定时写成 `- 决策内容`。
- todo：待办。保留现有全部未完成待办（`- [ ] 内容` 与 `- [x] 已完成`），
  可补充从踩坑 / 场景推导出的待办，同样用 `- [ ] 内容`。

要求：
1. 只依据输入材料，不编造未出现的事实、文件名或结论。
2. 现有文档里的条目（尤其决策与未完成待办）不能丢失。
3. 每份都是完整的 Markdown 文档（含一级标题），只输出 JSON，不要解释性文字。"""

_DOSSIER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["overview", "decisions", "todo"],
    "properties": {
        "overview": {"type": "string"},
        "decisions": {"type": "string"},
        "todo": {"type": "string"},
    },
}


def _render_input(digest: ProjectDigest) -> str:
    """把输入材料渲染成给模型看的文本。"""

    def asset_block(record: AssetRecord) -> str:
        body = record.body.strip()
        if len(body) > BODY_LIMIT:
            body = body[:BODY_LIMIT] + "\n（正文已截断）"
        return (
            f"### {record.qualified_id}（{record.kind}）{record.title}\n{body}\n"
        )

    parts: list[str] = [f"# 项目：{digest.project}", ""]
    assets = digest.assets[:MAX_ASSETS_IN_PROMPT]
    if assets:
        parts.append("## 项目资产")
        parts.extend(asset_block(a) for a in assets)
    else:
        parts.append("## 项目资产\n（暂无）")
    if digest.global_rules:
        parts.append("## 适用的全局规则")
        parts.extend(asset_block(a) for a in digest.global_rules[:MAX_ASSETS_IN_PROMPT])
    parts.append("## 现有文档")
    for name in DOSSIER_FILES:
        content = digest.existing_docs.get(name, "")
        parts.append(f"### docs/{name}")
        parts.append(content.strip() if content.strip() else "（尚无）")
    return "\n\n".join(parts)


def _draft_with_model(
    digest: ProjectDigest, llm: Any, *, commit: str, generated_at: str
) -> tuple[dict[str, str] | None, str]:
    """让模型起草三份文档；失败返回 (None, 原因)。"""
    from server.distill_personal.schema_validator import chat_with_schema

    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": _render_input(digest)},
    ]
    try:
        result = chat_with_schema(llm, messages=messages, schema=_DOSSIER_SCHEMA)
    except Exception as exc:  # noqa: BLE001 - 模型异常要降级为确定性版本，不炸整条命令
        return None, f"模型调用异常：{exc}"
    if not result.success:
        return None, f"模型输出不符合 schema：{result.last_error}"

    data = result.data or {}
    docs: dict[str, str] = {}
    missing: list[str] = []
    for name, key in (("overview.md", "overview"), ("decisions.md", "decisions"), ("todo.md", "todo")):
        text = str(data.get(key) or "").strip()
        if not text:
            missing.append(name)
            continue
        docs[name] = _ensure_trailing_newline(text)
    if missing:
        return None, f"模型输出缺少字段：{'、'.join(missing)}"
    # 模型版本也要带上生成说明，方便人知道这份草稿是模型写的
    docs["overview.md"] = _inject_meta(
        docs["overview.md"], digest, mode="模型起草", commit=commit, generated_at=generated_at
    )
    return docs, ""


def _inject_meta(text: str, digest: ProjectDigest, *, mode: str, commit: str, generated_at: str) -> str:
    """把生成来源说明放到一级标题下面；模型自带或抄来的旧说明先剔掉。"""
    meta = _meta_line(mode, commit, generated_at)
    lines = [line for line in text.splitlines() if "由 harness dossier 生成" not in line]
    has_heading = bool(lines and lines[0].startswith("# "))
    if has_heading:
        lines[1:1] = [meta, ""]
    else:
        lines[0:0] = [meta, ""]
    return _ensure_trailing_newline("\n".join(lines))


# ---------------------------------------------------------------------------
# 生成与落地
# ---------------------------------------------------------------------------


@dataclass
class DossierResult:
    """一次项目档案生成的汇总。"""

    project: str
    mode: str = "deterministic"  # deterministic / model
    status: str = "success"
    generated_at: str = ""
    source_commit: str = ""
    prompt_version: str = PROMPT_VERSION
    out_dir: str = ""
    files: dict[str, str] = field(default_factory=dict)
    stats: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def to_report(self) -> dict[str, Any]:
        """结构化输出（不含正文全文，只带路径 / 指纹 / 字数）。"""
        base = Path(self.out_dir) if self.out_dir else None
        return {
            "project": self.project,
            "mode": self.mode,
            "status": self.status,
            "generated_at": self.generated_at,
            "source_commit": self.source_commit,
            "prompt_version": self.prompt_version,
            "out_dir": self.out_dir,
            "stats": self.stats,
            "notes": self.notes,
            "files": {
                name: {
                    "path": str(base / name) if base else name,
                    "content_hash": compute_hash(content),
                    "chars": len(content),
                }
                for name, content in self.files.items()
            },
        }


def run_dossier(
    root: Path | str,
    project: str,
    *,
    llm: Any | None = None,
    now: datetime | None = None,
    write: bool = True,
) -> DossierResult:
    """生成某项目的档案草稿（服务端 / 本机均可跑，不 commit）。

    Args:
        root: vault 仓库根目录。
        project: 项目名（projects/ 下必须存在）。
        llm: 实现 chat(messages, schema=...) 的对象；None 走确定性草稿。
        now: 注入当前时间，便于测试。
        write: 是否落盘到 distilled/projects/<项目>/dossier/。
    """
    project = (project or "").strip()
    if not project:
        raise DossierError("必须指定项目名")

    base = Path(root)
    digest = collect_digest(base, project)
    when = now or datetime.now()
    generated_at = when.isoformat(timespec="seconds")
    try:
        commit = git_ops.head_sha(base) or ""
    except git_ops.GitCommandError:
        commit = ""

    mode = "deterministic"
    notes: list[str] = []
    if llm is not None:
        docs, reason = _draft_with_model(digest, llm, commit=commit, generated_at=generated_at)
        if docs is not None:
            mode = "model"
        else:
            notes.append(f"模型起草失败，已降级为确定性草稿：{reason}")
    if mode == "deterministic":
        docs = deterministic_docs(digest, commit=commit, generated_at=generated_at)

    stats = {
        "assets_total": len(digest.assets),
        "rules": len(digest.by_kind("rule")),
        "gotchas": len(digest.by_kind("gotcha")),
        "scenarios": len(digest.by_kind("scenario")),
        "global_rules": len(digest.global_rules),
        "gotchas_without_scenario": len(digest.gotchas_without_scenario),
        "model_called": llm is not None,
    }

    out_dir = base / DOSSIER_DIR_TEMPLATE.format(project=project)
    result = DossierResult(
        project=project,
        mode=mode,
        generated_at=generated_at,
        source_commit=commit,
        out_dir=str(out_dir),
        files=docs,
        stats=stats,
        notes=notes,
    )

    if write:
        for name, content in docs.items():
            _write_text(out_dir / name, content)
        meta = {
            "project": project,
            "dossier_version": 1,
            "mode": mode,
            "generated_at": generated_at,
            "source_commit": commit,
            "prompt_version": PROMPT_VERSION,
            "stats": stats,
            "notes": notes,
            "files": {
                name: {"content_hash": compute_hash(content), "chars": len(content)}
                for name, content in docs.items()
            },
            # 完整正文也落进 JSON，方便客户端只取一个文件也能落地
            "contents": docs,
        }
        _write_text(out_dir / "dossier.json", json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
    return result


@dataclass
class ApplyResult:
    """把草稿落地到 docs/ 的结果。"""

    project: str = ""
    dossier_dir: str = ""
    dry_run: bool = False
    written: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    backed_up: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    backup_dir: str = ""

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "project": self.project,
            "dossier_dir": self.dossier_dir,
            "dry_run": self.dry_run,
            "written": self.written,
            "skipped": self.skipped,
            "pending": self.pending,
            "backed_up": self.backed_up,
            "errors": self.errors,
            "backup_dir": self.backup_dir,
        }


def _load_state(path: Path) -> dict[str, str]:
    """读托管状态：{文件名: 上次写入内容的哈希}。损坏时按空处理。"""
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    files = raw.get("files") if isinstance(raw, dict) else None
    if not isinstance(files, dict):
        return {}
    state: dict[str, str] = {}
    for name, value in files.items():
        if isinstance(value, dict) and value.get("content_hash"):
            state[name] = str(value["content_hash"])
        elif isinstance(value, str):
            state[name] = value
    return state


def _save_state(path: Path, project: str, state: dict[str, str], ts: str) -> None:
    payload = {"project": project, "updated_at": ts, "files": {k: {"content_hash": v} for k, v in state.items()}}
    _write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def apply_dossier(
    root: Path | str,
    project: str,
    *,
    dossier_dir: Path | str | None = None,
    dry_run: bool = False,
    force: bool = False,
    backup: bool = True,
) -> ApplyResult:
    """把档案草稿落地到 `projects/<项目>/docs/`。

    覆盖规则（与物化的托管清单同一思路，不静默盖掉用户手改）：
    - docs 里没有该文件 → 直接写入
    - 内容与草稿一致 → 跳过
    - 文件是上一次 dossier 写进去的、之后没被改过 → 备份后覆盖
    - 文件不是 dossier 写的，或写入之后被用户改过 → 进 pending，不动（--force 才覆盖）
    """
    project = (project or "").strip()
    if not project:
        raise DossierError("必须指定项目名")
    base = Path(root)
    docs_dir = base / DOCS_DIR_TEMPLATE.format(project=project)
    if not docs_dir.parent.is_dir():
        raise DossierError(f"项目不存在：{project}")
    src_dir = Path(dossier_dir) if dossier_dir else base / DOSSIER_DIR_TEMPLATE.format(project=project)
    result = ApplyResult(project=project, dossier_dir=str(src_dir), dry_run=dry_run)
    if not src_dir.is_dir():
        result.errors.append(f"草稿目录不存在：{src_dir}（请先运行 harness dossier {project}）")
        return result

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    state_path = base / STATE_TEMPLATE.format(project=project)
    state = _load_state(state_path)
    backup_dir = base / BACKUP_DIR_TEMPLATE.format(ts=ts, project=project)
    result.backup_dir = str(backup_dir) if backup else ""

    for name in DOSSIER_FILES:
        src = src_dir / name
        if not src.is_file():
            continue
        incoming = src.read_text(encoding="utf-8")
        if not incoming.strip():
            continue
        incoming_hash = compute_hash(incoming)
        target = docs_dir / name
        current = _read_text(target) if target.is_file() else None

        if current is None:
            action = "write"
        elif compute_hash(current) == incoming_hash:
            action = "skip"
        else:
            managed_hash = state.get(name, "")
            if force:
                action = "write"
            elif managed_hash and managed_hash == compute_hash(current):
                # 上次 dossier 写入后用户没动过 → 可安全更新
                action = "write"
            else:
                action = "pending"
                result.pending.append(name)
                continue

        if action == "skip":
            result.skipped.append(name)
            continue

        if dry_run:
            result.written.append(name)
            continue

        if target.is_file() and backup:
            backup_target = backup_dir / name
            backup_target.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(target, backup_target)
                result.backed_up.append(name)
            except OSError:
                # 备份失败不阻断写入，但要在结果里留痕
                pass
        try:
            _write_text(target, incoming)
        except OSError as exc:
            result.errors.append(f"{name}：写入失败：{exc}")
            continue
        result.written.append(name)
        state[name] = incoming_hash

    if not dry_run and result.written:
        _save_state(state_path, project, state, datetime.now().isoformat(timespec="seconds"))
    return result


__all__ = [
    "BACKUP_DIR_TEMPLATE",
    "DOSSIER_DIR_TEMPLATE",
    "DOSSIER_FILES",
    "DOCS_DIR_TEMPLATE",
    "PROMPT_VERSION",
    "STATE_TEMPLATE",
    "ApplyResult",
    "DossierError",
    "DossierResult",
    "ProjectDigest",
    "apply_dossier",
    "collect_digest",
    "deterministic_docs",
    "run_dossier",
]