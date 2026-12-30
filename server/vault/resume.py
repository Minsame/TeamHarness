"""续接简报（resume）：本机离线生成「上次停在哪」。

换机 / 换账号场景真正的验收点：打开就能看到最近决策、未完成 TODO，
以及按分类成组的资产索引（个人档案与规则同级：同一个分类下并列展示，
每条标注类型、标签、别名与关联）。所有输入都来自本机 vault，不访问网络、
不调模型，断网可用，结果由本机磁盘当前状态唯一决定。

输入约定（项目文档，随仓库同步）：
- `projects/<项目>/docs/decisions.md`：决策记录。标题行或列表项里带 `YYYY-MM-DD` 即可被识别。
- `projects/<项目>/docs/todo.md`：待办。用 Markdown 复选框 `- [ ]` / `- [x]`。
- `projects/<项目>/{rules,gotchas,scenarios}/*.md`、顶层 `harness/rules/*.md`
  与个人档案 `harness/memory/*.md`：同级资产；frontmatter 都能带
  `category / tags / aliases / related`，同一个 `category` 即归入同一组。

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
from server.vault import memory
from server.vault.asset_meta import meta_fields, split_frontmatter
from server.vault.layout import IDENTITY_FILENAME
from server.vault.manifest import scan_local

# 规则类资产默认取多少条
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
OVERVIEW_RELPATH = "projects/{project}/docs/overview.md"
PROGRESS_RELPATH = "projects/{project}/docs/progress.md"
PLAN_RELPATH = "projects/{project}/docs/plan.md"

# 续接简报里项目文档摘要的截断长度（保持注入可读）
PROJECT_DOC_EXCERPT_CHARS = 1000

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


# 类型标签（统一索引里每条资产标注类型；个人档案与规则同级并列）
KIND_LABELS = {"memory": "个人档案", "rule": "规则", "gotcha": "踩坑", "scenario": "场景"}

# 统一索引的分组顺序：个人分类在前，自定义分类（规则同名的 category）居中，
# 没写分类的默认类型分组在后
_CATEGORY_GROUP_ORDER = ("偏好", "个人信息", "近期关注", "常用语", "描述对象")
_DEFAULT_GROUP_ORDER = ("规则", "踩坑", "场景", "个人档案")


@dataclass
class RuleRef:
    """统一索引里的一条资产引用（规则 / 踩坑 / 场景 / 个人档案，带摘要不含全文）。"""

    asset_id: str
    qualified_id: str
    kind: str
    project: str
    title: str
    statement: str
    rel_path: str
    score: float = 0.0
    category: str = ""
    tags: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    related: list[str] = field(default_factory=list)
    status: str = "confirmed"
    confidence: float | None = None
    scope: list[str] = field(default_factory=list)
    valid_from: str = ""
    valid_to: str = ""
    evidence: list[str] = field(default_factory=list)
    supersedes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "asset_id": self.asset_id,
            "qualified_id": self.qualified_id,
            "kind": self.kind,
            "kind_label": KIND_LABELS.get(self.kind, self.kind),
            "project": self.project,
            "title": self.title,
            "statement": self.statement,
            "rel_path": self.rel_path,
            "score": round(self.score, 4),
            "category": self.category,
            "category_label": ref_group(self),
            "tags": list(self.tags),
            "aliases": list(self.aliases),
            "related": list(self.related),
            "status": self.status,
            "status_label": memory.STATUS_LABELS.get(self.status, self.status),
            "confidence": self.confidence,
            "scope": list(self.scope),
            "valid_from": self.valid_from,
            "valid_to": self.valid_to,
            "evidence": list(self.evidence),
            "supersedes": list(self.supersedes),
        }


@dataclass
class ResumeBrief:
    """续接简报：最近决策 + 未完成 TODO + 同级资产（个人档案 / 规则 / 踩坑 / 场景）。"""

    project: str = ""
    since: str = ""
    generated_at: str = ""
    identity_excerpt: str = ""
    projects: list[str] = field(default_factory=list)
    overview: str = ""
    progress: str = ""
    plan: str = ""
    decisions: list[DecisionItem] = field(default_factory=list)
    open_todos: list[TodoItem] = field(default_factory=list)
    done_todos: int = 0
    rules: list[RuleRef] = field(default_factory=list)
    # kind=memory 的引用单独成列（用于计数与各自 top-k），展示时与规则按分类合并成一张索引
    memories: list[RuleRef] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "project": self.project,
            "since": self.since,
            "generated_at": self.generated_at,
            "identity_excerpt": self.identity_excerpt,
            "projects": self.projects,
            "overview": self.overview,
            "progress": self.progress,
            "plan": self.plan,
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
# 统一索引（规则与个人档案同级、按分类分组）
# ---------------------------------------------------------------------------


def category_label_of(category: str) -> str:
    """分类原文 → 分组名：个人档案分类转中文标签，规则自定义的分类原样返回。"""
    raw = (category or "").strip()
    if not raw:
        return ""
    return memory.CATEGORY_LABELS.get(raw.lower(), raw)


def ref_group(ref: RuleRef) -> str:
    """一条资产所属的分组名：有分类用分类，没写分类退回类型名。"""
    return category_label_of(ref.category) or KIND_LABELS.get(ref.kind, ref.kind)


def _group_sort_key(name: str) -> tuple[int, int, str]:
    if name in _CATEGORY_GROUP_ORDER:
        return (0, _CATEGORY_GROUP_ORDER.index(name), "")
    if name in _DEFAULT_GROUP_ORDER:
        return (2, _DEFAULT_GROUP_ORDER.index(name), "")
    return (1, 0, name)


def group_refs(refs: list[RuleRef]) -> list[tuple[str, list[RuleRef]]]:
    """把个人档案与规则一起按分类分组。

    同一分类下个人档案排在规则前面，其余按类型与 ID 稳定排序；
    这样 AI 按分类既能找到规则，也能在规则旁边看到对应的个人信息。
    """
    buckets: dict[str, list[RuleRef]] = {}
    for ref in refs:
        buckets.setdefault(ref_group(ref), []).append(ref)
    groups: list[tuple[str, list[RuleRef]]] = []
    for name in sorted(buckets, key=_group_sort_key):
        items = sorted(
            buckets[name],
            key=lambda item: (_KIND_ORDER.get(item.kind, 9), item.asset_id),
        )
        groups.append((name, items))
    return groups


def ordered_refs(refs: list[RuleRef]) -> list[RuleRef]:
    """按统一索引的分组顺序铺平（每轮注入时一行一条）。"""
    return [ref for _name, items in group_refs(refs) for ref in items]


def render_index_line(item: dict[str, Any], *, show_group: bool = True) -> str:
    """统一索引的一行：类型（·分类）、ID、标题、摘要、标签 / 别名 / 关联、路径。"""
    kind = str(item.get("kind") or "")
    kind_label = KIND_LABELS.get(kind, kind)
    group = str(item.get("category_label") or "") or kind_label
    tag = f"{group}·{kind_label}" if show_group and group != kind_label else kind_label
    asset_id = str(item.get("asset_id") or "")
    title = str(item.get("title") or asset_id)
    statement = str(item.get("statement") or "")
    line = f"- [{tag}] {asset_id} {title}"
    if statement and statement != title:
        line += f"：{statement}"
    extras: list[str] = []
    status = str(item.get("status") or "confirmed")
    confidence = item.get("confidence")
    if status != "confirmed" or confidence is not None:
        status_text = memory.STATUS_LABELS.get(status, status)
        if confidence is not None:
            try:
                status_text += f" {float(confidence):.2f}"
            except (TypeError, ValueError):
                pass
        extras.append("状态：" + status_text)
    if item.get("scope"):
        extras.append("范围：" + "、".join(str(scope) for scope in item["scope"]))
    if item.get("valid_to"):
        extras.append("有效期至：" + str(item["valid_to"]))
    if item.get("tags"):
        extras.append("标签：" + "、".join(str(tag_item) for tag_item in item["tags"]))
    if item.get("aliases"):
        extras.append("别名：" + "、".join(str(alias) for alias in item["aliases"]))
    if item.get("related"):
        extras.append("关联：" + "、".join(str(rel) for rel in item["related"]))
    if extras:
        line += f"（{'；'.join(extras)}）"
    if item.get("rel_path"):
        line += f" → {item['rel_path']}"
    return line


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


def _doc_excerpt(text: str) -> str:
    """项目文档去 H1 与引用说明后截断成可注入摘要。"""
    lines = [
        line for line in (text or "").splitlines()
        if not line.strip().startswith("# ") and not line.strip().startswith(">")
    ]
    body = "\n".join(lines).strip()
    if len(body) > PROJECT_DOC_EXCERPT_CHARS:
        body = body[:PROJECT_DOC_EXCERPT_CHARS].rstrip() + "\n（已截断）"
    return body


def _first_line(body: str, limit: int = _STATEMENT_MAX_CHARS) -> str:
    """正文第一行非空内容，压成一行。"""
    for line in (body or "").splitlines():
        stripped = " ".join(line.split())
        if stripped and not stripped.startswith("#"):
            return stripped[:limit]
    return ""


@dataclass
class _Candidate:
    """排序中的一条候选（带统一元数据，供打分与索引输出复用）。"""

    key: str
    asset: Any
    title: str
    statement: str
    body: str
    category: str
    tags: list[str]
    aliases: list[str]
    related: list[str]
    status: str = "confirmed"
    confidence: float | None = None
    scope: list[str] = field(default_factory=list)
    valid_from: str = ""
    valid_to: str = ""
    evidence: list[str] = field(default_factory=list)
    supersedes: list[str] = field(default_factory=list)


def _is_current_asset(fields: dict[str, Any], today: str) -> bool:
    """未失效且已生效的资产才进入当前注入索引；旧条目仍保留在文件里可查时间线。"""
    if fields.get("status") == "deprecated":
        return False
    valid_to = str(fields.get("valid_to") or "")
    if valid_to and valid_to < today:
        return False
    valid_from = str(fields.get("valid_from") or "")
    if valid_from and valid_from > today:
        return False
    return True


def _rank_rules(
    root: Path,
    *,
    project: str,
    query: str,
    top_k: int,
    kinds: tuple[str, ...] | None = None,
) -> list[RuleRef]:
    """把相关资产排序成 top-k。

    有查询词时用 BM25 打分（标题、别名、标签与正文一起参与匹配）；
    打分相同或没给查询词时按「本项目优先 → 个人档案先于规则、规则先于踩坑、
    踩坑先于场景 → ID」稳定排序。kinds 非空时只在该资产类型内排序
    （个人档案与规则各自独立取 top-k，互不挤占名额）。
    """
    assets = scan_local(root)
    today = date.today().isoformat()
    candidates: list[_Candidate] = []
    device_checked = False
    device_id = ""
    for key, asset in assets.items():
        if kinds is not None and asset.kind not in kinds:
            continue
        if project and asset.project not in (project, ""):
            continue
        text = _read_text(asset.path)
        fields = meta_fields(text)
        if not _is_current_asset(fields, today):
            continue
        raw_meta, body = split_frontmatter(text)
        if fields["status"] == "candidate":
            origin = str(raw_meta.get("origin_device") or "").strip()
            if origin:
                if not device_checked:
                    from server.vault import rule_events

                    device_id = rule_events.read_device_id_for_vault(root)
                    device_checked = True
                if not rule_events.candidate_visible_locally(
                    "candidate", origin, device_id=device_id
                ):
                    continue
        title = fields["title"] or asset.asset_id
        candidates.append(
            _Candidate(
                key=key,
                asset=asset,
                title=title,
                statement=_first_line(body),
                body=body,
                category=fields["category"],
                tags=fields["tags"],
                aliases=fields["aliases"],
                related=fields["related"],
                status=fields["status"] or "confirmed",
                confidence=fields["confidence"],
                scope=fields["scope"],
                valid_from=fields["valid_from"],
                valid_to=fields["valid_to"],
                evidence=fields["evidence"],
                supersedes=fields["supersedes"],
            )
        )

    scored: dict[str, float] = {}
    if query and candidates:
        index = BM25Index()
        for candidate in candidates:
            search_text = "\n".join(
                [
                    candidate.title,
                    " ".join(candidate.aliases),
                    " ".join(candidate.tags),
                    candidate.body[:800],
                ]
            )
            index.add(candidate.key, search_text)
        scored = dict(index.score(query))

    def sort_key(candidate: _Candidate) -> tuple:
        return (
            -scored.get(candidate.key, 0.0),
            0 if (project and candidate.asset.project == project) else 1,
            _KIND_ORDER.get(candidate.asset.kind, 9),
            candidate.asset.asset_id,
        )

    candidates.sort(key=sort_key)
    refs: list[RuleRef] = []
    for candidate in candidates[: max(top_k, 0)]:
        asset = candidate.asset
        refs.append(
            RuleRef(
                asset_id=asset.asset_id,
                qualified_id=candidate.key,
                kind=asset.kind,
                project=asset.project,
                title=candidate.title,
                statement=candidate.statement,
                rel_path=asset.rel_path,
                score=scored.get(candidate.key, 0.0),
                category=candidate.category,
                tags=candidate.tags,
                aliases=candidate.aliases,
                related=candidate.related,
                status=candidate.status,
                confidence=candidate.confidence,
                scope=candidate.scope,
                valid_from=candidate.valid_from,
                valid_to=candidate.valid_to,
                evidence=candidate.evidence,
                supersedes=candidate.supersedes,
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
        project: 项目名；为空表示不限定项目（决策/待办留空，只给全局资产索引）。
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
        brief.overview = _doc_excerpt(_read_text(base / OVERVIEW_RELPATH.format(project=project)))
        brief.progress = _doc_excerpt(_read_text(base / PROGRESS_RELPATH.format(project=project)))
        brief.plan = _doc_excerpt(_read_text(base / PLAN_RELPATH.format(project=project)))
        source_rel = DECISIONS_RELPATH.format(project=project)
        brief.decisions = parse_decisions(decisions_text, source=source_rel, since=since_date)
        brief.open_todos, brief.done_todos = parse_todos(
            todo_text, source=TODO_RELPATH.format(project=project), since=since_date
        )
        if not decisions_text.strip():
            brief.notes.append(f"还没有决策记录：{source_rel}")
    else:
        if projects:
            brief.notes.append("未指定项目：只给出全局资产索引（规则与个人档案同级）；用 --project 可看项目续接简报")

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


def render_resume(
    brief: ResumeBrief,
    *,
    heading_level: int = 2,
    show_assets: bool = True,
) -> str:
    """把续接简报渲染成 Markdown（供 CLI / 快照 / 注入复用）。

    默认输出「资产」段：个人档案与规则同级，按分类分组合并成一张索引；
    context 已单独输出统一索引时会传 show_assets=False，避免资产重复两遍。
    """
    hashes = "#" * max(1, min(heading_level, 6))
    sub = "#" * max(1, min(heading_level + 1, 6))
    sub2 = "#" * max(1, min(heading_level + 2, 6))
    lines: list[str] = []
    if brief.project:
        lines.append(f"{hashes} 续接简报：{brief.project}")
    else:
        lines.append(f"{hashes} 续接简报")
    lines.append("")

    if brief.overview or brief.progress or brief.plan:
        for title, content in (("项目简介", brief.overview), ("当前进度", brief.progress), ("项目计划", brief.plan)):
            lines.append(f"{sub} {title}")
            lines.append(content if content else "- （暂无）")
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

    if show_assets:
        lines.append(f"{sub} 资产（规则与个人档案同级，按分类）")
        refs = list(brief.memories) + list(brief.rules)
        groups = group_refs(refs)
        if groups:
            for name, items in groups:
                lines.append(f"{sub2} {name}")
                for ref in items:
                    lines.append(render_index_line(ref.to_dict(), show_group=False))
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
    "OVERVIEW_RELPATH",
    "PLAN_RELPATH",
    "PROGRESS_RELPATH",
    "PROJECT_DOC_EXCERPT_CHARS",
    "DEFAULT_MEMORY_TOP_K",
    "DEFAULT_TOP_K",
    "IDENTITY_EXCERPT_CHARS",
    "KIND_LABELS",
    "TODO_RELPATH",
    "DecisionItem",
    "ResumeBrief",
    "RuleRef",
    "TodoItem",
    "build_resume",
    "category_label_of",
    "group_refs",
    "identity_excerpt",
    "ordered_refs",
    "parse_decisions",
    "parse_since",
    "parse_todos",
    "ref_group",
    "render_index_line",
    "render_resume",
]