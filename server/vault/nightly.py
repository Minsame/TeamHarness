"""夜间批：确定性预筛 + 模型判定，产出次日下发的清单。

三条约束都源自「本机是写时权威」这一条总原则：

1. 只产建议，不改资产。即使判定「这两条该合并」，也只生成一条带 aliases 的
   新条目交给客户端，绝不回写客户端推上来的文件。判错的最坏结果是客户端
   不采纳，而不是把用户的规则改坏。

2. 确定性先跑，模型补差。内容指纹相同直接判重、相似度低于阈值直接放过，
   只有落在中间区间的才花模型调用。个人量级下这一步能省掉大半判定开销，
   也让「没配模型」时夜间批依然能跑完——降级为全部转人工，而不是整批失败。

3. 红线写在代码里，不写在提示词里。枚举外的决策、置信度低于阈值、要动手的
   语义交叉、回测不完整、跨项目合并，一律转人工。模型连 delete 这个选项都没有，
   所以它无法通过任何提示词技巧删掉一条规则。
"""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from difflib import SequenceMatcher
from enum import Enum
from pathlib import Path
from typing import Any

import yaml

from server.distill_personal.schema_validator import chat_with_schema
from server.vault import git_ops
from server.vault.manifest import (
    MANIFEST_RELPATH,
    Manifest,
    ManifestEntry,
    compute_hash,
    scan_local,
    write_manifest,
)
from server.vault.asset_meta import merge_frontmatter
from server.vault.memory import ensure_memory_frontmatter

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 阈值与常量
# ---------------------------------------------------------------------------

# 与 distill_team/promotion/dedup.py 保持同一套数字，避免同一个「重复」概念
# 在两处出现两套标准。
CANDIDATE_SIMILARITY = 0.6

# 置信度下限：低于它一律转人工。0.75 的取法——模型对自己的判定给到这个数
# 以上，历史上误判率已经很低；低于它则明显是「在两条之间摇摆」。
CONFIDENCE_FLOOR = 0.75

PROMPT_VERSION = "nightly-v3"

# 单批送模型的上限，防止一次夜间批把预算烧穿。超出部分留在下一批。
MAX_MODEL_CALLS = 200

# 正文送给模型时的截断长度。规则单条通常远小于这个数，截断只防意外长文本。
BODY_LIMIT = 2000

# 模型允许给出的决策。刻意不含 delete——删除权不在模型手里。
DECISIONS = ("merge", "keep_both", "supersede", "reject")
VERDICTS = ("same", "cross", "different")
RETESTS = ("pass", "fail", "partial", "skipped")

# 资产 ID 前缀与位宽：规则/踩坑三位，场景四位（场景条目天然更多），个人档案 M
_ID_PREFIX = {"rule": "R", "gotcha": "G", "scenario": "S", "memory": "M"}
_ID_WIDTH = {"rule": 3, "gotcha": 3, "scenario": 4, "memory": 3}

# frontmatter 只认最前面那一块，不做全文匹配
_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---[ \t]*\r?\n?", re.S)
_HEADING_RE = re.compile(r"^#\s+(.+)$", re.M)


JUDGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": list(DECISIONS)},
        "confidence": {"type": "number"},
        "verdict": {"type": "string", "enum": list(VERDICTS)},
        "retest": {"type": "string", "enum": list(RETESTS)},
        "reason": {"type": "string"},
        "evidence": {"type": "array", "items": {"type": "string"}},
        "merged_content": {"type": "string"},
    },
    "required": ["decision", "confidence", "verdict", "retest", "reason"],
}


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------


class PrescreenVerdict(str, Enum):
    """预筛结论。exact 不花模型，candidate 交给模型。"""

    EXACT = "exact"
    CANDIDATE = "candidate"


@dataclass(frozen=True)
class AssetRecord:
    """一条待判定的资产。"""

    qualified_id: str
    asset_id: str
    kind: str
    project: str
    rel_path: str
    title: str
    body: str
    content_hash: str
    raw: str = ""


@dataclass
class CandidatePair:
    """一对可能重复的资产。"""

    left: AssetRecord
    right: AssetRecord
    similarity: float
    verdict: PrescreenVerdict

    @property
    def pair_key(self) -> str:
        return f"{self.left.qualified_id}~{self.right.qualified_id}"


@dataclass
class Judgement:
    """一条判定结论。

    blockers 是「为什么进人工」的原因列表，要原样落盘：人打开待确认队列时
    第一眼就该看到是置信度不够，还是跨项目、还是回测没跑完。
    """

    decision: str
    confidence: float
    verdict: str
    retest: str
    reason: str
    evidence: list[str] = field(default_factory=list)
    merged_content: str = ""
    source: str = "model"  # prescreen_exact / model / fallback
    # 判定本身没被红线拦住、但因产出不完整而停下的原因（缺正文、跨项目等）。
    # 单独放一个字段而不是硬塞进 blockers，是为了区分「模型不敢下结论」
    # 和「结论有了但落不了地」这两种完全不同的待办。
    extra_blockers: list[str] = field(default_factory=list)

    @property
    def blockers(self) -> list[str]:
        """触发人工确认的原因；空表示可以自动处理。"""
        reasons: list[str] = []
        if self.decision not in DECISIONS:
            reasons.append(f"决策 {self.decision!r} 不在允许枚举内")
        if self.confidence < CONFIDENCE_FLOOR:
            reasons.append(f"置信度 {self.confidence:.2f} 低于 {CONFIDENCE_FLOOR}")
        if self.retest == "partial":
            reasons.append("场景回测只部分覆盖，规则边界不清")
        if self.verdict == "cross" and self.decision in ("merge", "supersede"):
            reasons.append("语义交叉且要改动内容，适用范围可能已变")
        # 降级原因排在最前：它是根因，其余几条往往只是它的连带表现
        if self.source == "fallback":
            reasons.insert(0, self.reason or "判定降级，未能得出结论")
        reasons.extend(self.extra_blockers)
        return reasons

    @property
    def needs_human(self) -> bool:
        return bool(self.blockers)


@dataclass
class NightlyResult:
    """一次夜间批的结果。"""

    run_id: str
    as_of_commit: str
    status: str
    stats: dict[str, Any]
    manifest: Manifest
    pending: list[dict[str, Any]] = field(default_factory=list)

    def to_report(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "as_of_commit": self.as_of_commit,
            "status": self.status,
            "prompt_version": PROMPT_VERSION,
            "stats": self.stats,
            "entries": len(self.manifest.entries),
            "pending": len(self.pending),
            "generated_at": datetime.now().isoformat(timespec="seconds"),
        }


# ---------------------------------------------------------------------------
# 扫描与解析
# ---------------------------------------------------------------------------


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """拆出 frontmatter 与正文。

    正文要和 frontmatter 分开比较相似度：title / scope / project 这些字段
    天然相同，混在一起算会把无关的两条抬到假高的相似度，白烧模型调用。
    """
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    try:
        meta = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError:
        # frontmatter 坏了不影响判定，正文照用
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    return meta, text[match.end():]


def _title_of(meta: dict[str, Any], body: str, fallback: str) -> str:
    """取标题：frontmatter 优先，其次首个一级标题，最后退到资产 ID。"""
    title = str(meta.get("title") or "").strip()
    if title:
        return title
    match = _HEADING_RE.search(body)
    if match:
        return match.group(1).strip()
    return fallback


def scan_assets(root: Path | str) -> list[AssetRecord]:
    """扫描 vault 下的全部 R/G/S 资产（含正文）。

    复用 manifest.scan_local 的扫描范围，保证「夜间批看到什么」和
    「次日下发什么」是同一套口径，不会一边算进去一边没算。
    """
    base = Path(root)
    records: list[AssetRecord] = []
    for qualified, asset in scan_local(base).items():
        try:
            text = asset.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            # 读不了的文件跳过而不是整批失败：一条坏文件不该阻塞整晚的整理
            logger.warning("夜间批跳过不可读资产：%s", asset.rel_path)
            continue
        meta, body = parse_frontmatter(text)
        records.append(
            AssetRecord(
                qualified_id=qualified,
                asset_id=asset.asset_id,
                kind=asset.kind,
                project=asset.project,
                rel_path=asset.rel_path,
                title=_title_of(meta, body, asset.asset_id),
                body=body,
                content_hash=asset.content_hash,
                raw=text,
            )
        )
    return records


# ---------------------------------------------------------------------------
# 确定性预筛
# ---------------------------------------------------------------------------


def similarity(a: str, b: str) -> float:
    """正文相似度。

    先算 quick_ratio（只统计字符频次，线性时间，是精确值的上界），
    上界都够不到阈值就直接返回 0，避免对大量无关配对做平方级比对。
    """
    if not a or not b:
        return 0.0
    matcher = SequenceMatcher(None, a, b)
    if matcher.quick_ratio() < CANDIDATE_SIMILARITY:
        return 0.0
    return matcher.ratio()


def prescreen(assets: list[AssetRecord]) -> list[CandidatePair]:
    """确定性预筛，只返回值得处理的配对。

    - 同内容指纹 → exact，直接判重，不花模型
    - 相似度低于 0.6 → 直接放过，连记录都不留（否则待确认队列会被噪音淹没）
    - 其余 → candidate，交给模型

    只在同一类型内比较：规则和场景本来就不是一回事，互相判重没有意义。
    """
    pairs: list[CandidatePair] = []
    by_kind: dict[str, list[AssetRecord]] = defaultdict(list)
    for asset in assets:
        by_kind[asset.kind].append(asset)

    for group in by_kind.values():
        by_hash: dict[str, list[AssetRecord]] = defaultdict(list)
        for asset in group:
            by_hash[asset.content_hash].append(asset)

        # 同指纹的：两两成对，全部判 exact
        for same in by_hash.values():
            if len(same) < 2:
                continue
            head = same[0]
            for other in same[1:]:
                pairs.append(
                    CandidatePair(head, other, 1.0, PrescreenVerdict.EXACT)
                )

        # 不同指纹的：每个指纹只留一条做相似度比较，
        # 否则 N 条同内容会产生 N×(N-1) 条重复配对
        distinct = [items[0] for items in by_hash.values()]
        for i in range(len(distinct)):
            for j in range(i + 1, len(distinct)):
                score = similarity(distinct[i].body, distinct[j].body)
                if score >= CANDIDATE_SIMILARITY:
                    pairs.append(
                        CandidatePair(
                            distinct[i], distinct[j], score, PrescreenVerdict.CANDIDATE
                        )
                    )
    return pairs


# ---------------------------------------------------------------------------
# 判定
# ---------------------------------------------------------------------------


_SYSTEM_PROMPT = """你是个人知识库的夜间整理助手。输入是两条同类资产（规则 / 踩坑 / 场景 / 个人档案），
判断它们是否在讲同一件事，并给出处理建议。
个人档案（harness/memory）与规则同级，包含使用者的偏好（preference）、个人信息（profile）、
近期关注（context）、常用语（term，比如术语、缩写、口头禅、行话的说法与含义）以及
描述对象（entity，比如人物、项目、概念、组织）。只合并重复或相互补充的条目，
不要擅自改写使用者的立场、偏好或常用语的含义；涉及歧义或立场冲突时如实降低 confidence。

decision 只能取以下之一：
- merge：同一条经验 / 同一条个人信息的表述，应合并为一条（右并入左）
- supersede：右是左的更新版本（同一经验，右更准或更全），左作废
- keep_both：两条各自成立，都保留
- reject：右是错的、无效的，不该入库

verdict 表示关系：
- same：说的同一件事
- cross：适用范围有交集但不包含（例如一条讲数据库，一条只讲连接池）
- different：互不相关

retest 表示把右的场景用例拿去回测左的规则，能否被覆盖：pass / fail / partial / skipped。
踩坑本身就是犯错场景的复现，所以这条不是可选项，拿不准就填 partial。

confidence 是 0 到 1 的把握程度。拿不准就如实给低值，不要为了显得确定而抬高。

当 decision 为 merge 或 supersede 时，merged_content 给出合并后的完整正文（Markdown），
保留两条里更准确、更具体的表述；不要写 frontmatter——标题、分类、标签、别名与关联
由系统保留并对左右两条取并集。其余情况留空。

只输出 JSON，不要任何解释性文字。"""


def _render_pair(pair: CandidatePair) -> str:
    """把一对资产渲染成给模型看的文本。"""

    def block(tag: str, asset: AssetRecord) -> str:
        body = asset.body.strip()
        if len(body) > BODY_LIMIT:
            body = body[:BODY_LIMIT] + "\n（正文已截断）"
        scope = asset.project or "顶层（跨项目）"
        return (
            f"【{tag}】{asset.qualified_id}\n"
            f"类型：{asset.kind}　归属：{scope}　标题：{asset.title}\n"
            f"正文：\n{body}"
        )

    return (
        block("左", pair.left)
        + "\n\n"
        + block("右", pair.right)
        + f"\n\n正文相似度：{pair.similarity:.2f}"
    )


def _fallback(reason: str) -> Judgement:
    """判定拿不到时的保守结论：不动任何东西，转人工。"""
    return Judgement(
        decision="keep_both",
        confidence=0.0,
        verdict="different",
        retest="skipped",
        reason=reason,
        source="fallback",
    )


def _judge_exact(pair: CandidatePair) -> Judgement:
    """指纹相同的配对不需要模型。

    同项目内内容完全一致 = 纯重复，合并是安全的。
    跨项目内容一致则不能合：两个项目各自需要这条规则，合并会破坏项目档案，
    升维到顶层是另一件事，得人来定。
    """
    if pair.left.project == pair.right.project:
        return Judgement(
            decision="merge",
            confidence=1.0,
            verdict="same",
            retest="pass",
            reason="内容指纹完全相同，同项目内纯重复",
            source="prescreen_exact",
        )
    return Judgement(
        decision="keep_both",
        confidence=1.0,
        verdict="cross",
        retest="skipped",
        reason="内容相同但分属不同项目，各自保留；是否升维到顶层需人工判断",
        source="prescreen_exact",
    )


def _judge_by_model(
    pair: CandidatePair, llm: Any, prompt_version: str
) -> Judgement:
    """调模型做一次结构化判定。

    任何失败都退化成「保留双份 + 转人工」，不让一条失败的判定毁掉整批。
    """
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": _render_pair(pair)},
    ]
    try:
        result = chat_with_schema(llm, messages=messages, schema=JUDGE_SCHEMA)
    except Exception as exc:  # noqa: BLE001 - 网络/鉴权异常都该降级而不是炸批
        logger.warning("夜间判定调用失败（%s）：%s", pair.pair_key, exc)
        return _fallback(f"模型调用异常：{exc}")

    if not result.success:
        return _fallback(f"模型输出不符合 schema：{result.last_error}")

    data = result.data or {}
    try:
        confidence = float(data.get("confidence", 0) or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    return Judgement(
        decision=str(data.get("decision", "")).strip(),
        confidence=confidence,
        verdict=str(data.get("verdict", "different")).strip(),
        retest=str(data.get("retest", "skipped")).strip(),
        reason=str(data.get("reason", "")).strip(),
        evidence=[str(item) for item in (data.get("evidence") or [])],
        merged_content=str(data.get("merged_content") or ""),
        source="model",
    )


def judge_pair(
    pair: CandidatePair, *, llm: Any | None = None, prompt_version: str = PROMPT_VERSION
) -> Judgement:
    """判定一对资产。无模型时降级为转人工，而不是瞎猜。"""
    if pair.verdict == PrescreenVerdict.EXACT:
        return _judge_exact(pair)
    if llm is None:
        return _fallback("未配置模型，仅完成确定性预筛")
    return _judge_by_model(pair, llm, prompt_version)


# ---------------------------------------------------------------------------
# 产出：清单条目与待确认项
# ---------------------------------------------------------------------------


def _next_id(
    assets: list[AssetRecord], used: set[str], kind: str, project: str
) -> str:
    """在同项目同类型内分配下一个 ID。

    编号只在项目内唯一，所以必须连 project 一起比；跨项目取全局最大值会让
    一个项目的新规则跳到另一个项目已用过的号段上。
    """
    prefix = _ID_PREFIX.get(kind, "R")
    width = _ID_WIDTH.get(kind, 3)
    pattern = re.compile(rf"^{prefix}(\d+)$")
    numbers: list[int] = []
    for asset in assets:
        if asset.kind != kind or asset.project != project:
            continue
        match = pattern.match(asset.asset_id)
        if match:
            numbers.append(int(match.group(1)))
    for used_id in used:
        if not used_id.startswith(f"{project}/") and project:
            continue
        short = used_id.split("/")[-1]
        match = pattern.match(short)
        if match:
            numbers.append(int(match.group(1)))
    next_number = (max(numbers) + 1) if numbers else 1
    return f"{prefix}{next_number:0{width}d}"


def _build_entry(
    pair: CandidatePair,
    judgement: Judgement,
    assets: list[AssetRecord],
    used: set[str],
) -> tuple[ManifestEntry | None, str]:
    """把一条判定转成清单条目。

    第二个返回值是「为什么没产出条目」。这个原因必须回传给调用方：
    模型说该合并、结果什么都没产出，却不告诉人卡在哪，是最难排查的一种待办。

    只有「同项目 + 判定合并 + 有合并正文」才产出条目；其余一律不产。
    """
    if judgement.decision != "merge":
        return None, ""
    if pair.left.project != pair.right.project:
        return None, "跨项目合并需人工确认口径，升维还是各留一份由人定"
    content = judgement.merged_content.strip()
    if not content and judgement.source == "prescreen_exact":
        # 指纹相同意味着正文逐字一致，任取一条就是合并结果，不需要模型补写
        content = pair.left.raw.strip()
    if not content:
        # 模型说该合并却没给正文，不能拿左的原文凑数——
        # 那会丢掉右的增量，等于用「看起来成功」掩盖了信息损失
        return None, "模型判定应合并但未给出合并正文，需人工补写"

    new_id = _next_id(assets, used, pair.left.kind, pair.left.project)
    used.add(f"{pair.left.project}/{new_id}" if pair.left.project else new_id)
    # 指纹必须按「最终写进文件的文本」算。若对着去尾换行的字符串算哈希，
    # 客户端 adopt 时会拿文件全文（含尾换行）重算，两者永远不等，
    # 每次合入都会被判成「本地与清单版本不同」而卡在待确认。
    final_content = content if content.endswith("\n") else content + "\n"
    if pair.left.kind == "memory":
        # 模型只给正文；合并后仍要留住标题/分类/标签，左右两侧的别名与关联取并集
        final_content = ensure_memory_frontmatter(
            final_content,
            source_raw=pair.left.raw,
            extra_raw=pair.right.raw,
            fallback_title=pair.left.title,
        )
    else:
        # 规则 / 踩坑 / 场景同样保留原有 frontmatter 并对标签、别名、关联取并集；
        # 左右都没写 frontmatter 时原样返回正文，不凭空造一个空元数据块
        final_content = merge_frontmatter(
            final_content,
            source_raw=pair.left.raw,
            extra_raw=pair.right.raw,
        )
    return (
        ManifestEntry(
            asset_id=new_id,
            kind=pair.left.kind,
            content=final_content,
            content_hash=compute_hash(final_content),
            project=pair.left.project,
            scope="project" if pair.left.project else "global",
            title=pair.left.title,
            aliases=[pair.left.asset_id, pair.right.asset_id],
            supersedes=[pair.left.asset_id, pair.right.asset_id],
        ),
        "",
    )


def _pending_item(pair: CandidatePair, judgement: Judgement) -> dict[str, Any]:
    """一条待确认项：判定内容 + 为什么需要人看，原样落盘。"""
    return {
        "pair": pair.pair_key,
        "left": pair.left.qualified_id,
        "right": pair.right.qualified_id,
        "kind": pair.left.kind,
        "project": pair.left.project,
        "similarity": round(pair.similarity, 4),
        "decision": judgement.decision,
        "confidence": round(judgement.confidence, 4),
        "verdict": judgement.verdict,
        "retest": judgement.retest,
        "reason": judgement.reason,
        "evidence": judgement.evidence,
        "source": judgement.source,
        "blockers": judgement.blockers,
        "merged_content": judgement.merged_content,
    }


# ---------------------------------------------------------------------------
# 批次编排
# ---------------------------------------------------------------------------


def _run_id(as_of_commit: str, when: datetime) -> str:
    """批次号：commit 前缀 + 日期。

    同一天对同一个 commit 重跑会落到同一个批次号，从而命中幂等分支，
    不会一天产出两份互相矛盾的清单。

    没有 commit 锚点（首次初始化、非 git 目录）时退到时间戳：否则同一天的
    多次运行会撞进同一个号，第二次被当成「已跑过」直接复用第一份结果。
    """
    stamp = when.strftime("%Y%m%d")
    if not as_of_commit:
        return f"{stamp}-nogit-{when.strftime('%H%M%S')}"
    return f"{stamp}-{as_of_commit[:12]}"


def _read_run(run_path: Path) -> dict[str, Any] | None:
    if not run_path.is_file():
        return None
    try:
        return json.loads(run_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def _write_run(run_path: Path, report: dict[str, Any], pending: list[dict]) -> None:
    """写审计材料。它在 distilled/ 下，被 .gitignore 排除，不会随仓库传播。"""
    run_path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(report)
    payload["pending_items"] = pending
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    with open(run_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text + "\n")


def run_batch(
    root: Path | str,
    *,
    llm: Any | None = None,
    now: datetime | None = None,
    force: bool = False,
    max_model_calls: int = MAX_MODEL_CALLS,
    write: bool = True,
) -> NightlyResult:
    """跑一次夜间批。

    Args:
        root: vault 仓库根目录。
        llm: 任意实现 chat(messages, schema=...) 的对象；None 表示没有模型，
             此时只有确定性预筛生效，其余全部转人工。
        now: 注入当前时间，便于测试。
        force: 忽略已成功的同号批次，强制重跑。
        max_model_calls: 单批模型调用上限。
        write: 是否落盘（测试里关掉可以只看内存结果）。
    """
    base = Path(root)
    when = now or datetime.now()
    as_of_commit = ""
    try:
        as_of_commit = git_ops.head_sha(base) or ""
    except git_ops.GitCommandError:
        # 非 git 目录（测试或首次初始化）不算错误，批次照跑，只是少了 commit 锚点
        as_of_commit = ""

    run_id = _run_id(as_of_commit, when)
    run_path = base / "distilled" / run_id / "run.json"

    # 幂等：同一 commit 的成功批次直接复用，避免重复烧模型调用
    if not force and write:
        existing = _read_run(run_path)
        if existing and existing.get("status") == "success":
            return NightlyResult(
                run_id=str(existing.get("run_id", run_id)),
                as_of_commit=str(existing.get("as_of_commit", as_of_commit)),
                status="reused",
                stats=dict(existing.get("stats") or {}),
                manifest=Manifest(batch_id=run_id),
                pending=list(existing.get("pending_items") or []),
            )

    stats: dict[str, Any] = {
        "assets_scanned": 0,
        "pairs_found": 0,
        "exact_pairs": 0,
        "candidate_pairs": 0,
        "model_calls": 0,
        "auto_merged": 0,
        "kept_both": 0,
        "pending": 0,
        "llm_available": llm is not None,
    }

    assets = scan_assets(base)
    stats["assets_scanned"] = len(assets)

    pairs = prescreen(assets)
    stats["pairs_found"] = len(pairs)
    stats["exact_pairs"] = sum(1 for p in pairs if p.verdict == PrescreenVerdict.EXACT)
    stats["candidate_pairs"] = sum(
        1 for p in pairs if p.verdict == PrescreenVerdict.CANDIDATE
    )

    entries: list[ManifestEntry] = []
    pending: list[dict[str, Any]] = []
    used_ids: set[str] = set()

    for pair in pairs:
        # 超出调用上限的配对直接转人工：宁可多问人一次，也不撑着烧预算
        if (
            llm is not None
            and pair.verdict == PrescreenVerdict.CANDIDATE
            and stats["model_calls"] >= max_model_calls
        ):
            judgement = _fallback(
                f"本批模型调用已达上限 {max_model_calls}，留待下一批"
            )
        else:
            if llm is not None and pair.verdict == PrescreenVerdict.CANDIDATE:
                stats["model_calls"] += 1
            judgement = judge_pair(pair, llm=llm)

        if judgement.decision == "keep_both" and not judgement.needs_human:
            # 判定各自成立且无异议：什么都不用做，也不该占待确认队列
            stats["kept_both"] += 1
            continue

        entry, stop_reason = _build_entry(pair, judgement, assets, used_ids)
        if entry is not None and not judgement.needs_human:
            entries.append(entry)
            stats["auto_merged"] += 1
            continue

        # 判定本身过了红线却没能落地（缺正文、跨项目）：把原因补进待确认项，
        # 否则队列里会出现一条「看不出为什么要人管」的记录
        if entry is None and stop_reason and not judgement.needs_human:
            judgement.extra_blockers.append(stop_reason)

        pending.append(_pending_item(pair, judgement))

    stats["pending"] = len(pending)

    manifest = Manifest(
        batch_id=run_id,
        source_commit=as_of_commit,
        prompt_version=PROMPT_VERSION,
        entries=entries,
        pending=pending,
    )
    result = NightlyResult(
        run_id=run_id,
        as_of_commit=as_of_commit,
        status="success",
        stats=stats,
        manifest=manifest,
        pending=pending,
    )

    if write:
        write_manifest(manifest, base / MANIFEST_RELPATH)
        _write_run(run_path, result.to_report(), pending)
    return result


__all__ = [
    "CANDIDATE_SIMILARITY",
    "CONFIDENCE_FLOOR",
    "DECISIONS",
    "JUDGE_SCHEMA",
    "MAX_MODEL_CALLS",
    "PROMPT_VERSION",
    "AssetRecord",
    "CandidatePair",
    "Judgement",
    "NightlyResult",
    "PrescreenVerdict",
    "judge_pair",
    "parse_frontmatter",
    "prescreen",
    "run_batch",
    "scan_assets",
    "similarity",
]