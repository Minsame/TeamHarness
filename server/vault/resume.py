"""续接简报（resume）：本机离线生成「上次停在哪」。

换机 / 换账号场景真正的验收点：打开就能看到最近决策、未完成 TODO、相关规则，
不用让人复述。所有输入都来自本机 vault，不访问网络、不调模型，
断网可用，结果由本机磁盘当前状态唯一决定。

输入约定（项目文档，随仓库同步）：
- `projects/<项目>/docs/decisions.md`：决策记录。标题行或列表项里带 `YYYY-MM-DD` 即可被识别。
- `projects/<项目>/docs/todo.md`：待办。用 Markdown 复选框 `- [ ]` / `- [x]`。
- `projects/<项目>/{rules,gotchas,scenarios}/*.md` 与顶层 `harness/rules/*.md`：规则资产。

`since` 只过滤**带日期**的条目：没有日期的条目无法判断新旧，一律保留；
这也是「宁可多给，不要静默吞掉一条决策」的取向。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from server.recall.bm25 import BM25Index
from server.vault.layout import IDENTITY_FILENAME
from server.vault.manifest import scan_local
from server.vault.nightly import parse_frontmatter

# 相关规则默认取多少条
DEFAULT_TOP_K = 8

# 个人档案单独计数，不占规则 top-k 名额（规则再多也不能把偏好挤没）
DEFAULT_MEMORY_TOP_K = 20

# 简报里本体背景的截断长度（常驻上下文要短）
IDENTITY_EXCERPT_CHARS = 1200

# 规则摘要的单行长度
_STATEMENT_MAX_CHARS = 120

# 项目文档相对路径模板
DECISIONS_RELPATH = "projects/{project}/docs/decisions.md"
TODO_RELPATH = "projects/{project}/docs/todo.md"

_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_CHECKBOX_RE = re.compile(r"^\s*[-*+]\s+\[([ xX])\]\s+(.*\S)\s*$")
_BULLET_RE = re.compile(r"^\s*[-*+]\s+(.*\S)\s*$")

# 形如「2026-12-20」「[2026-12-20]」「2026-12-20:」的开头，用于剥离日期前缀
_LEADING_DATE_RE = re.compile(
    r"^\s*(?:\[|\()?(\d{4}-\d{2}-\d{2})(?:\]|\))?\s*[-–—:：|]?\s*"
)

# 这些标题只是分区名，不代表一条决策
_GENERIC_HEADINGS = {
    "决策记录",
    "决策",
    "decisions",
    "decision log",
    "记录",
    "待办",
    "todo",
    "todos",
    "已完成",
    "done",
}

# 占位行（模板里的「暂无」）不算条目；必须整行就是占位词，避免误伤「无日期待办」这类正文
_PLACEHOLDER_RE = re.compile(
    r"^(?:[（(]\s*)?(?:暂无|无|todo|tbd|待补充)(?:\s*[）)])?$", re.I
)

_KIND_ORDER = {"memory": -1, "rule": 0, "gotcha": 1, "scenario": 2}


def parse_since(value: str, *, now: datetime | None = None) -> date | None:
    """解析 `--since`：`7d` / `2w` / `YYYY-MM-DD`；空串返回 None。

    无法解析时抛 ValueError，由调用方给出明确报错而不是悄悄忽略过滤条件。
    """
    raw = (value or "").strip().lower()
    if not raw:
        return None
    today = (now or datetime.now()).date()
    match = re.fullmatch(r"(\d+)\s*([dw])", raw)
    if match:
        number = int(match.group(1))
        unit = match.group(2)
        days = number * 7 if unit == "w" else number
        return today - timedelta(days=days)
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"无法解析 since={value!r}：支持 7d / 2w / YYYY-MM-DD") from exc


def _extract_date(text: str) -> str:
    """取文本里第一个日期（YYYY-MM-DD），没有返回空串。"""
    match = _DATE_RE.search(text or "")
    return match.group(1) if match else ""


def _strip_leading_date(text: str) -> tuple[str, str]:
    """剥离开头日期，返回 (日期, 剩余文本)。"""
    match = _LEADING_DATE_RE.match(text)
    if not match:
        return "", text.strip()
    return match.group(1), text[match.end():].strip()


def _pretty_date(iso: str) -> str:
    """把 `YYYY-MM-DD` 去掉多余前导零，便于比较（保留原样亦可比较）。"""
    try:
        return date.fromisoformat(iso).isoformat()
    except ValueError:
        return iso


def _passes_since(item_date: str, since: date | None) -> bool:
    """日期过滤：无日期条目一律保留；有日期时早于 since 的排除。"""
    if since is None:
        return True
    if not item_date:
        return True
    try:
        return date.fromisoformat(item_date) >= since
    except ValueError:
        return True


@dataclass
class DecisionItem:
    """一条决策。"""

    date: str
    text: str
    source: str = ""


@dataclass
class TodoItem:
    """一条未完成待办。"""

    text: str
    date: str = ""
    source: str = ""


@dataclass
class RuleRef:
    """简报里的一条规则引用（带标题与单行摘要，不含全文）。"""

    asset_id: str
    qualified_id: str
    kind: str
    project: str
    title: str
    statement: str
    rel_path: str
    score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "asset_id": self.asset_id,
            "qualified_id": self.qualified_id,
            "kind": self.kind,
            "project": self.project,
            "title": self.title,
            "statement": self.statement,
            "rel_path": self.rel_path,
            "score": round(self.score, 4),
        }


@dataclass
class ResumeBrief:
    """续接简报：最近决策 + 未完成 TODO + 相关规则 top-k。"""

    project: str = ""
    since: str = ""
    generated_at: str = ""
    identity_excerpt: str = ""
    projects: list[str] = field(default_factory=list)
    decisions: list[DecisionItem] = field(default_factory=list)
    open_todos: list[TodoItem] = field(default_factory=list)
    done_todos: int = 0
    rules: list[RuleRef] = field(default_factory=list)
    # 个人档案（kind=memory）单独成列，不和规则混在一起展示
    memories: list[RuleRef] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "project": self.project,
            "since": self.since,
            "generated_at": self.generated_at,
            "identity_excerpt": self.identity_excerpt,
            "projects": self.projects,
            "decisions": [
                {"date": d.date, "text": d.text, "source": d.source} for d in self.decisions
            ],
            "open_todos": [
                {"text": t.text, "date": t.date, "source": t.source} for t in self.open_todos
            ],
            "done_todos": self.done_todos,
            "rules": [r.to_dict() for r in self.rules],
            "memories": [m.to_dict() for m in self.memories],
            "notes": self.notes,
            "counts": {
                "decisions": len(self.decisions),
                "open_todos": len(self.open_todos),
                "rules": len(self.rules),
                "memories": len(self.memories),
            },
        }


# ---------------------------------------------------------------------------
# 文档解析
# ---------------------------------------------------------------------------


def parse_decisions(
    text: str, *, source: str = "", since: date | None = None
) -> list[DecisionItem]:
    """从决策文档里解析条目。

    同时支持两种写法：
    - 标题式：`## 2026-12-20 决定改用 SQLite 存索引`
    - 列表式：`- 2026-12-20 决定...` 或 `- [2026-12-20] 决定...`
    正文段落不解析（那是解释，不是条目）。
    """
    items: list[DecisionItem] = []
    seen: set[tuple[str, str]] = set()
    for raw_line in (text or "").splitlines():
        line = raw_line.rstrip()
        if not line.strip():
            continue
        candidate = ""
        is_heading = False
        heading = _HEADING_RE.match(line.strip())
        bullet = _BULLET_RE.match(line)
        if heading:
            level = len(heading.group(1))
            title = heading.group(2).strip()
            # 一级标题是文档名，不算决策；分区名也不算
            if level == 1 or title.lower() in _GENERIC_HEADINGS:
                continue
            candidate = title
            is_heading = True
        elif bullet:
            candidate = bullet.group(1).strip()
        else:
            continue
        if _PLACEHOLDER_RE.match(candidate):
            continue
        item_date, rest = _strip_leading_date(candidate)
        if not item_date:
            # 标题里没有日期，但正文里有日期的看标题即可；原文里出现日期也认
            item_date = _extract_date(candidate)
        if is_heading and not item_date:
            # 无日期的标题是分区（如「背景」），不是决策条目
            continue
        text_part = rest or candidate
        if not text_part.strip():
            continue
        if not _passes_since(item_date, since):
            continue
        key = (item_date, text_part)
        if key in seen:
            continue
        seen.add(key)
        items.append(DecisionItem(date=item_date, text=text_part, source=source))
    # 有日期的按日期倒序在前，无日期的按出现顺序跟在后面
    dated = sorted((item for item in items if item.date), key=lambda i: i.date, reverse=True)
    undated = [item for item in items if not item.date]
    return dated + undated


def parse_todos(
    text: str, *, source: str = "", since: date | None = None
) -> tuple[list[TodoItem], int]:
    """解析待办文档，返回 (未完成列表, 已完成数量)。

    只认 Markdown 复选框；普通列表项是说明文字，不当待办。
    """
    open_items: list[TodoItem] = []
    done = 0
    seen: set[str] = set()
    for raw_line in (text or "").splitlines():
        match = _CHECKBOX_RE.match(raw_line)
        if not match:
            continue
        mark, body = match.group(1), match.group(2).strip()
        if mark.lower() == "x":
            done += 1
            continue
        item_date, rest = _strip_leading_date(body)
        if not item_date:
            item_date = _extract_date(body)
        text_part = rest or body
        if not text_part or _PLACEHOLDER_RE.match(text_part):
            continue
        if not _passes_since(item_date, since):
            continue
        if text_part in seen:
            continue
        seen.add(text_part)
        open_items.append(TodoItem(text=text_part, date=item_date, source=source))
    # 待办保持文档顺序：清单的先后本身就是优先级，不按日期重排
    return open_items, done


def _read_text(path: Path) -> str:
    """读文本；不存在或不可读返回空串（简报是只读摘要，不因缺文件失败）。"""
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def identity_excerpt(root: Path | str, *, max_chars: int = IDENTITY_EXCERPT_CHARS) -> str:
    """本体背景摘要：去掉 H1 与模板引用块，截断到 max_chars。"""
    text = _read_text(Path(root) / IDENTITY_FILENAME).strip()
    if not text:
        return ""
    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            continue
        if stripped.startswith(">"):
            continue
        lines.append(line)
    body = "\n".join(lines).strip()
    if len(body) > max_chars:
        body = body[:max_chars].rstrip() + "\n（已截断，完整内容见仓库 MEMORY.md）"
    return body


def _first_line(body: str, limit: int = _STATEMENT_MAX_CHARS) -> str:
    """正文第一行非空内容，压成一行。"""
    for line in (body or "").splitlines():
        stripped = " ".join(line.split())
        if stripped and not stripped.startswith("#"):
            return stripped[:limit]
    return ""


def _rank_rules(
    root: Path,
    *,
    project: str,
    query: str,
    top_k: int,
    kinds: tuple[str, ...] | None = None,
) -> list[RuleRef]:
    """把相关资产排序成 top-k。

    有查询词时用 BM25 打分；打分相同或没给查询词时按
    「本项目优先 → 规则先于踩坑、踩坑先于场景 → ID」稳定排序。
    kinds 非空时只在该资产类型内排序（个人档案与规则各自独立取 top-k）。
    """
    assets = scan_local(root)
    candidates: list[tuple[str, Any, str, str, str]] = []
    for key, asset in assets.items():
        if kinds is not None and asset.kind not in kinds:
            continue
        if project and asset.project not in (project, ""):
            continue
        text = _read_text(asset.path)
        meta, body = parse_frontmatter(text)
        title = str(meta.get("title") or "").strip()
        if not title:
            heading = re.search(r"^#\s+(.+)$", body, re.M)
            title = heading.group(1).strip() if heading else asset.asset_id
        candidates.append((key, asset, title, _first_line(body), body))

    scored: dict[str, float] = {}
    if query and candidates:
        index = BM25Index()
        for key, _asset, title, _statement, body in candidates:
            index.add(key, f"{title}\n{body[:800]}")
        scored = dict(index.score(query))

    def sort_key(entry: tuple[str, Any, str, str, str]) -> tuple:
        key, asset, _title, _statement, _body = entry
        return (
            -scored.get(key, 0.0),
            0 if (project and asset.project == project) else 1,
            _KIND_ORDER.get(asset.kind, 9),
            asset.asset_id,
        )

    candidates.sort(key=sort_key)
    refs: list[RuleRef] = []
    for key, asset, title, statement, _body in candidates[: max(top_k, 0)]:
        refs.append(
            RuleRef(
                asset_id=asset.asset_id,
                qualified_id=key,
                kind=asset.kind,
                project=asset.project,
                title=title,
                statement=statement,
                rel_path=asset.rel_path,
                score=scored.get(key, 0.0),
            )
        )
    return refs


def _project_dirs(root: Path) -> list[str]:
    """列出 vault 里的项目目录名。"""
    projects_dir = root / "projects"
    if not projects_dir.is_dir():
        return []
    return sorted(p.name for p in projects_dir.iterdir() if p.is_dir())


def build_resume(
    root: Path | str,
    *,
    project: str = "",
    since: str = "",
    query: str = "",
    top_k: int = DEFAULT_TOP_K,
    now: datetime | None = None,
) -> ResumeBrief:
    """生成某项目的续接简报（纯本地读取，无网络、无模型）。

    Args:
        root: vault 仓库根目录。
        project: 项目名；为空表示不限定项目（决策/待办留空，只给全局规则索引）。
        since: 时间过滤，`7d` / `2w` / `YYYY-MM-DD`，空串不过滤。
        query: 相关规则的查询词；为空时不做相关性打分，按
               「本项目优先 → 规则、踩坑、场景 → ID」稳定排序。
        top_k: 返回多少条相关规则。
        now: 注入当前时间，便于测试。

    Raises:
        ValueError: project 非空但 vault 里不存在该项目，或 since 无法解析。
    """
    base = Path(root)
    when = now or datetime.now()
    since_date = parse_since(since, now=when)
    projects = _project_dirs(base)
    brief = ResumeBrief(
        project=project,
        since=since or "",
        generated_at=when.isoformat(timespec="seconds"),
        identity_excerpt=identity_excerpt(base),
        projects=projects,
    )

    if project:
        if project not in projects:
            raise ValueError(f"项目不存在：{project}（现有项目：{'、'.join(projects) or '无'}）")
        decisions_text = _read_text(base / DECISIONS_RELPATH.format(project=project))
        todo_text = _read_text(base / TODO_RELPATH.format(project=project))
        source_rel = DECISIONS_RELPATH.format(project=project)
        brief.decisions = parse_decisions(decisions_text, source=source_rel, since=since_date)
        brief.open_todos, brief.done_todos = parse_todos(
            todo_text, source=TODO_RELPATH.format(project=project), since=since_date
        )
        if not decisions_text.strip():
            brief.notes.append(f"还没有决策记录：{source_rel}")
    else:
        if projects:
            brief.notes.append("未指定项目：只给出全局规则索引；用 --project 可看项目续接简报")

    # 个人档案与规则分开排序、各自限额：规则一多不能把偏好/个人信息挤掉
    brief.memories = _rank_rules(
        base,
        project=project,
        query=query,
        top_k=DEFAULT_MEMORY_TOP_K,
        kinds=("memory",),
    )
    brief.rules = _rank_rules(
        base,
        project=project,
        query=query,
        top_k=top_k,
        kinds=("rule", "gotcha", "scenario"),
    )
    return brief


# ---------------------------------------------------------------------------
# 渲染
# ---------------------------------------------------------------------------


def render_resume(brief: ResumeBrief, *, heading_level: int = 2) -> str:
    """把续接简报渲染成 Markdown（供 CLI / 快照 / 注入复用）。"""
    hashes = "#" * max(1, min(heading_level, 6))
    sub = "#" * max(1, min(heading_level + 1, 6))
    lines: list[str] = []
    if brief.project:
        lines.append(f"{hashes} 续接简报：{brief.project}")
    else:
        lines.append(f"{hashes} 续接简报")
    lines.append("")

    lines.append(f"{sub} 最近决策")
    if brief.decisions:
        for item in brief.decisions:
            prefix = f"{item.date} " if item.date else ""
            lines.append(f"- {prefix}{item.text}")
    else:
        lines.append("- （暂无）")
    lines.append("")

    lines.append(f"{sub} 未完成 TODO")
    if brief.open_todos:
        for todo in brief.open_todos:
            prefix = f"{todo.date} " if todo.date else ""
            lines.append(f"- [ ] {prefix}{todo.text}")
        if brief.done_todos:
            lines.append(f"- （已完成 {brief.done_todos} 项）")
    else:
        lines.append("- （暂无）")
    lines.append("")

    if brief.memories:
        lines.append(f"{sub} 个人档案")
        for ref in brief.memories:
            statement = f"：{ref.statement}" if ref.statement and ref.statement != ref.title else ""
            lines.append(f"- {ref.asset_id} {ref.title}{statement}（{ref.rel_path}）")
        lines.append("")

    lines.append(f"{sub} 相关规则")
    if brief.rules:
        for ref in brief.rules:
            statement = f"：{ref.statement}" if ref.statement else ""
            lines.append(
                f"- [{ref.kind}] {ref.asset_id} {ref.title}{statement}（{ref.rel_path}）"
            )
    else:
        lines.append("- （暂无）")
    lines.append("")

    if brief.notes:
        for note in brief.notes:
            lines.append(f"> {note}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


__all__ = [
    "DECISIONS_RELPATH",
    "DEFAULT_MEMORY_TOP_K",
    "DEFAULT_TOP_K",
    "IDENTITY_EXCERPT_CHARS",
    "TODO_RELPATH",
    "DecisionItem",
    "ResumeBrief",
    "RuleRef",
    "TodoItem",
    "build_resume",
    "identity_excerpt",
    "parse_decisions",
    "parse_since",
    "parse_todos",
    "render_resume",
]