"""夜间批测试：预筛、判定红线、批次编排与幂等。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from server.vault.nightly import (
    CANDIDATE_SIMILARITY,
    CONFIDENCE_FLOOR,
    AssetRecord,
    CandidatePair,
    Judgement,
    PrescreenVerdict,
    judge_pair,
    parse_frontmatter,
    prescreen,
    run_batch,
    scan_assets,
    similarity,
)
from server.vault.manifest import adopt, compute_hash


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _seed(root: Path, rel: str, text: str) -> Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return target


def _asset(
    *,
    qualified_id: str = "demo/R001",
    asset_id: str = "R001",
    kind: str = "rule",
    project: str = "demo",
    body: str = "正文",
    content_hash: str = "h1",
    title: str = "标题",
) -> AssetRecord:
    """直接构造资产记录，避开磁盘。"""
    return AssetRecord(
        qualified_id=qualified_id,
        asset_id=asset_id,
        kind=kind,
        project=project,
        rel_path=f"projects/{project}/{kind}s/{asset_id}.md",
        title=title,
        body=body,
        content_hash=content_hash,
        raw=f"---\ntitle: {title}\n---\n{body}",
    )


class _FakeLLM:
    """按预设返回 JSON 的假模型，用于验证判定链路而不触网。"""

    def __init__(self, payload: dict | list[dict]) -> None:
        self._payload = payload
        self.calls = 0

    def chat(self, messages, *, schema=None, **kwargs):  # noqa: ANN001
        payload = self._payload
        if isinstance(payload, list):
            index = min(self.calls, len(payload) - 1)
            payload = payload[index]
        self.calls += 1
        return {
            "content": json.dumps(payload, ensure_ascii=False),
            "usage": {"total_tokens": 10},
            "model": "fake",
        }


class _BrokenLLM:
    """调用即抛异常，验证降级路径。"""

    def chat(self, messages, *, schema=None, **kwargs):  # noqa: ANN001
        raise RuntimeError("网络断了")


# ---------------------------------------------------------------------------
# 解析与扫描
# ---------------------------------------------------------------------------


def test_parse_frontmatter_splits_meta_and_body() -> None:
    """frontmatter 与正文必须分开，否则相同字段会把相似度抬高。"""
    meta, body = parse_frontmatter("---\ntitle: 测试\nscope: project\n---\n正文内容\n")

    assert meta["title"] == "测试"
    assert body.strip() == "正文内容"


def test_parse_frontmatter_without_block_returns_text() -> None:
    """没有 frontmatter 时正文就是原文，不吞内容。"""
    meta, body = parse_frontmatter("# 直接是标题\n内容\n")

    assert meta == {}
    assert body.startswith("# 直接是标题")


def test_scan_assets_reads_three_layers(vault_root: Path) -> None:
    """三类资产都要扫到，并带上归属与类型。"""
    _seed(vault_root, "harness/rules/R010.md", "---\ntitle: 顶层规则\n---\n顶层正文\n")
    _seed(vault_root, "projects/demo/gotchas/G001.md", "---\ntitle: 踩坑\n---\n坑正文\n")
    _seed(vault_root, "projects/demo/scenarios/S0001.md", "# 场景一\n场景正文\n")

    assets = {asset.qualified_id: asset for asset in scan_assets(vault_root)}

    assert set(assets) == {"R010", "demo/G001", "demo/S0001"}
    assert assets["R010"].project == ""
    assert assets["R010"].title == "顶层规则"
    assert assets["demo/G001"].kind == "gotcha"
    # 场景没有 frontmatter title，退到首个一级标题
    assert assets["demo/S0001"].title == "场景一"
    # 正文里不该残留 frontmatter，否则相似度会被 title/scope 污染
    assert "title:" not in assets["demo/G001"].body


# ---------------------------------------------------------------------------
# 预筛
# ---------------------------------------------------------------------------


def test_similarity_short_circuits_on_unrelated_text() -> None:
    """完全无关的长文本要直接给出 0，不做精确比对。"""
    left = "数据库连接池要用 pgbouncer 并且在事务结束后立刻归还连接" * 3
    right = "前端组件库统一用 design token 驱动主题，禁止硬编码色值" * 3

    assert similarity(left, right) < CANDIDATE_SIMILARITY


def test_similarity_matches_near_identical_text() -> None:
    """措辞略有差异的同一条经验要能落到候选区间。"""
    left = "发布前必须跑一遍全量回归，不能只跑改动模块的用例"
    right = "发布前必须跑一遍全量回归，不要只跑改动模块的用例"

    assert similarity(left, right) >= CANDIDATE_SIMILARITY


def test_prescreen_marks_identical_hash_as_exact() -> None:
    """指纹相同直接判 exact，不花模型。"""
    left = _asset(qualified_id="demo/R001", asset_id="R001", content_hash="same")
    right = _asset(qualified_id="demo/R002", asset_id="R002", content_hash="same")

    pairs = prescreen([left, right])

    assert len(pairs) == 1
    assert pairs[0].verdict == PrescreenVerdict.EXACT
    assert pairs[0].similarity == 1.0


def test_prescreen_skips_unrelated_pairs() -> None:
    """相似度上不去的一对根本不该出现在结果里。"""
    left = _asset(qualified_id="demo/R001", body="连接池配置与超时重试", content_hash="a")
    right = _asset(qualified_id="demo/R002", body="图标命名规范与导出尺寸", content_hash="b")

    assert prescreen([left, right]) == []


def test_prescreen_does_not_cross_kinds() -> None:
    """规则和场景不互比：类型不同，判重没有意义。"""
    left = _asset(qualified_id="demo/R001", kind="rule", content_hash="a")
    right = _asset(
        qualified_id="demo/S0001",
        asset_id="S0001",
        kind="scenario",
        content_hash="a",
    )

    assert prescreen([left, right]) == []


# ---------------------------------------------------------------------------
# 判定与红线
# ---------------------------------------------------------------------------


def test_exact_same_project_merges_without_model() -> None:
    """同项目内指纹相同 = 纯重复，可直接合并且不需人确认。"""
    left = _asset(qualified_id="demo/R001", asset_id="R001", content_hash="same")
    right = _asset(qualified_id="demo/R002", asset_id="R002", content_hash="same")
    pair = CandidatePair(left, right, 1.0, PrescreenVerdict.EXACT)

    judgement = judge_pair(pair, llm=None)

    assert judgement.decision == "merge"
    assert judgement.needs_human is False


def test_exact_cross_project_keeps_both() -> None:
    """跨项目内容相同不能合并：两个项目各自需要它，合并会破坏项目档案。"""
    left = _asset(qualified_id="alpha/R001", project="alpha", content_hash="same")
    right = _asset(qualified_id="beta/R001", project="beta", content_hash="same")
    pair = CandidatePair(left, right, 1.0, PrescreenVerdict.EXACT)

    judgement = judge_pair(pair, llm=None)

    assert judgement.decision == "keep_both"
    assert judgement.verdict == "cross"
    # keep_both 是保守动作，不改任何东西，因此不必打扰人
    assert judgement.needs_human is False


def test_no_llm_falls_back_to_human() -> None:
    """没有模型时不能瞎猜，一律转人工。"""
    left = _asset(qualified_id="demo/R001", content_hash="a")
    right = _asset(qualified_id="demo/R002", content_hash="b", body="相近但不完全一致")
    pair = CandidatePair(left, right, 0.8, PrescreenVerdict.CANDIDATE)

    judgement = judge_pair(pair, llm=None)

    assert judgement.source == "fallback"
    assert judgement.needs_human is True


def test_llm_exception_degrades_instead_of_raising() -> None:
    """模型挂了不能把整批炸掉，应降级为转人工。"""
    left = _asset(qualified_id="demo/R001", content_hash="a")
    right = _asset(qualified_id="demo/R002", content_hash="b", body="相近")
    pair = CandidatePair(left, right, 0.8, PrescreenVerdict.CANDIDATE)

    judgement = judge_pair(pair, llm=_BrokenLLM())

    assert judgement.source == "fallback"
    assert judgement.needs_human is True


def test_low_confidence_goes_to_human() -> None:
    """置信度低于下限必须转人工，这是第一条硬红线。"""
    judgement = Judgement(
        decision="merge",
        confidence=CONFIDENCE_FLOOR - 0.01,
        verdict="same",
        retest="pass",
        reason="看起来像",
    )

    assert judgement.needs_human is True
    assert any("置信度" in item for item in judgement.blockers)


def test_cross_verdict_with_merge_goes_to_human() -> None:
    """语义交叉又要动手改内容时，适用范围可能变了，必须人看。"""
    judgement = Judgement(
        decision="merge",
        confidence=0.99,
        verdict="cross",
        retest="pass",
        reason="有交集",
    )

    assert judgement.needs_human is True
    assert any("语义交叉" in item for item in judgement.blockers)


def test_cross_verdict_with_keep_both_does_not_need_human() -> None:
    """交叉但选择都保留，动作是保守的，不必打扰人。"""
    judgement = Judgement(
        decision="keep_both",
        confidence=0.99,
        verdict="cross",
        retest="pass",
        reason="各有用处",
    )

    assert judgement.needs_human is False


def test_partial_retest_goes_to_human() -> None:
    """回测只部分覆盖说明规则边界不清。"""
    judgement = Judgement(
        decision="merge",
        confidence=0.99,
        verdict="same",
        retest="partial",
        reason="勉强覆盖",
    )

    assert judgement.needs_human is True
    assert any("回测" in item for item in judgement.blockers)


def test_unknown_decision_goes_to_human() -> None:
    """枚举外的决策（包括任何形式的 delete）一律不认。"""
    judgement = Judgement(
        decision="delete",
        confidence=1.0,
        verdict="same",
        retest="pass",
        reason="想删掉",
    )

    assert judgement.needs_human is True


# ---------------------------------------------------------------------------
# 批次编排
# ---------------------------------------------------------------------------


def test_run_batch_without_llm_produces_pending(vault_root: Path) -> None:
    """没模型时也能跑完，差异全部进待确认队列。"""
    _seed(
        vault_root,
        "projects/demo/rules/R001.md",
        "---\ntitle: 连接池\n---\n数据库连接池必须在事务结束后立即归还连接\n",
    )
    _seed(
        vault_root,
        "projects/demo/rules/R002.md",
        "---\ntitle: 连接池2\n---\n数据库连接池必须在事务结束后立即归还连接，不能拖到请求结束\n",
    )

    result = run_batch(vault_root, llm=None, now=datetime(2026, 1, 1), write=True)

    assert result.status == "success"
    assert result.stats["assets_scanned"] == 2
    assert result.stats["pairs_found"] == 1
    assert result.stats["model_calls"] == 0
    assert len(result.pending) == 1
    assert result.pending[0]["source"] == "fallback"
    # 待确认项要落进清单，客户端才能看到
    assert len(result.manifest.pending) == 1
    assert (vault_root / "distilled" / "manifest.json").is_file()


def test_run_batch_merges_identical_rules(vault_root: Path) -> None:
    """同项目内完全重复的两条，要产出一条带 aliases 的合并条目。"""
    same = "---\ntitle: 发布前跑全量\n---\n发布前必须跑一遍全量回归\n"
    _seed(vault_root, "projects/demo/rules/R001.md", same)
    _seed(vault_root, "projects/demo/rules/R002.md", same)

    result = run_batch(vault_root, llm=None, now=datetime(2026, 1, 1), write=False)

    assert result.stats["auto_merged"] == 1
    assert len(result.manifest.entries) == 1
    entry = result.manifest.entries[0]
    # 新 ID 要接在已有最大号之后，不能撞上 R001/R002
    assert entry.asset_id == "R003"
    assert entry.aliases == ["R001", "R002"]
    assert entry.project == "demo"
    assert entry.content.strip().endswith("发布前必须跑一遍全量回归")


def test_run_batch_uses_model_merged_content(vault_root: Path) -> None:
    """模型给出高置信合并并附正文时，正文以模型产出为准。"""
    _seed(
        vault_root,
        "projects/demo/rules/R001.md",
        "---\ntitle: 连接池\n---\n数据库连接池必须在事务结束后立即归还连接\n",
    )
    _seed(
        vault_root,
        "projects/demo/rules/R002.md",
        "---\ntitle: 连接池\n---\n数据库连接池要在事务结束后立刻归还，不能拖到请求结束\n",
    )
    llm = _FakeLLM(
        {
            "decision": "merge",
            "confidence": 0.92,
            "verdict": "same",
            "retest": "pass",
            "reason": "同一条经验的不同表述",
            "evidence": ["R001 说立即归还", "R002 补充了不能拖到请求结束"],
            "merged_content": "# 连接池归还时机\n\n事务结束后立即归还连接，不得延迟到请求结束。\n",
        }
    )

    result = run_batch(vault_root, llm=llm, now=datetime(2026, 1, 1), write=False)

    assert result.stats["model_calls"] == 1
    assert result.stats["auto_merged"] == 1
    entry = result.manifest.entries[0]
    assert entry.content.startswith("---\n")
    assert "title: 连接池归还时机" in entry.content
    assert "# 连接池归还时机" in entry.content
    assert "事务结束后立即归还连接" in entry.content
    assert llm.calls == 1


def test_run_batch_low_confidence_model_goes_pending(vault_root: Path) -> None:
    """模型自己都不确定时，即便说要合也并不生效。"""
    _seed(
        vault_root,
        "projects/demo/rules/R001.md",
        "---\ntitle: 连接池\n---\n数据库连接池必须在事务结束后立即归还连接\n",
    )
    _seed(
        vault_root,
        "projects/demo/rules/R002.md",
        "---\ntitle: 连接池\n---\n数据库连接池要在事务结束后立刻归还，不能拖到请求结束\n",
    )
    llm = _FakeLLM(
        {
            "decision": "merge",
            "confidence": 0.5,
            "verdict": "same",
            "retest": "partial",
            "reason": "可能是同一条",
            "merged_content": "# 合并\n\n正文\n",
        }
    )

    result = run_batch(vault_root, llm=llm, now=datetime(2026, 1, 1), write=False)

    assert result.manifest.entries == []
    assert len(result.pending) == 1
    blockers = result.pending[0]["blockers"]
    assert any("置信度" in item for item in blockers)


def test_run_batch_is_idempotent_per_commit(vault_root: Path) -> None:
    """同一天同一状态重跑要复用上一批，不重复产清单。"""
    same = "---\ntitle: 规则\n---\n内容\n"
    _seed(vault_root, "projects/demo/rules/R001.md", same)
    _seed(vault_root, "projects/demo/rules/R002.md", same)

    first = run_batch(vault_root, llm=None, now=datetime(2026, 1, 1), write=True)
    second = run_batch(vault_root, llm=None, now=datetime(2026, 1, 1), write=True)

    assert first.status == "success"
    assert second.status == "reused"
    assert second.run_id == first.run_id


def test_run_batch_force_reruns(vault_root: Path) -> None:
    """强制重跑要跳过幂等分支。"""
    same = "---\ntitle: 规则\n---\n内容\n"
    _seed(vault_root, "projects/demo/rules/R001.md", same)
    _seed(vault_root, "projects/demo/rules/R002.md", same)

    run_batch(vault_root, llm=None, now=datetime(2026, 1, 1), write=True)
    forced = run_batch(
        vault_root, llm=None, now=datetime(2026, 1, 1), write=True, force=True
    )

    assert forced.status == "success"


def test_run_batch_respects_model_call_cap(vault_root: Path) -> None:
    """超上限的判定转人工，不能继续烧调用。"""
    for index in range(1, 4):
        _seed(
            vault_root,
            f"projects/demo/rules/R00{index}.md",
            f"---\ntitle: 规则{index}\n---\n数据库连接池必须在事务结束后立即归还连接，第{index}版\n",
        )
    llm = _FakeLLM(
        {
            "decision": "keep_both",
            "confidence": 0.95,
            "verdict": "different",
            "retest": "skipped",
            "reason": "各自成立",
        }
    )

    result = run_batch(
        vault_root, llm=llm, now=datetime(2026, 1, 1), write=False, max_model_calls=1
    )

    assert result.stats["model_calls"] == 1
    assert llm.calls == 1
    # 剩下的配对要进待确认，不能悄悄丢掉
    assert result.pending


def test_run_batch_keeps_identical_rules_across_projects(vault_root: Path) -> None:
    """两个项目内容完全一致：各自保留，不合并、不打扰人。"""
    body = "---\ntitle: 规则\n---\n数据库连接池必须在事务结束后立即归还连接\n"
    _seed(vault_root, "projects/alpha/rules/R001.md", body)
    _seed(vault_root, "projects/beta/rules/R001.md", body)

    result = run_batch(vault_root, llm=None, now=datetime(2026, 1, 1), write=False)

    # 两条内容相同，走 exact 分支判 keep_both（跨项目），既不合并也不算待确认
    assert result.manifest.entries == []
    assert result.stats["kept_both"] == 1


def test_run_batch_cross_project_merge_is_blocked(vault_root: Path) -> None:
    """跨项目合并即便模型很确信，也要人定口径，且必须写明卡在哪。"""
    _seed(
        vault_root,
        "projects/alpha/rules/R001.md",
        "---\ntitle: 连接池\n---\n数据库连接池必须在事务结束后立即归还连接\n",
    )
    _seed(
        vault_root,
        "projects/beta/rules/R001.md",
        "---\ntitle: 连接池\n---\n数据库连接池要在事务结束后立刻归还，不能拖到请求结束\n",
    )
    llm = _FakeLLM(
        {
            "decision": "merge",
            "confidence": 0.98,
            "verdict": "same",
            "retest": "pass",
            "reason": "同一条经验",
            "merged_content": "# 合并版\n\n事务结束后立即归还连接。\n",
        }
    )

    result = run_batch(vault_root, llm=llm, now=datetime(2026, 1, 1), write=False)

    assert result.manifest.entries == []
    assert len(result.pending) == 1
    assert any("跨项目" in item for item in result.pending[0]["blockers"])


def test_run_batch_merge_without_content_goes_pending(vault_root: Path) -> None:
    """模型说该合并却没给正文：不能拿原文凑数，必须转人工并说明原因。"""
    _seed(
        vault_root,
        "projects/demo/rules/R001.md",
        "---\ntitle: 连接池\n---\n数据库连接池必须在事务结束后立即归还连接\n",
    )
    _seed(
        vault_root,
        "projects/demo/rules/R002.md",
        "---\ntitle: 连接池\n---\n数据库连接池要在事务结束后立刻归还，不能拖到请求结束\n",
    )
    llm = _FakeLLM(
        {
            "decision": "merge",
            "confidence": 0.95,
            "verdict": "same",
            "retest": "pass",
            "reason": "同一条经验",
        }
    )

    result = run_batch(vault_root, llm=llm, now=datetime(2026, 1, 1), write=False)

    assert result.manifest.entries == []
    assert len(result.pending) == 1
    assert any("合并正文" in item for item in result.pending[0]["blockers"])


def test_run_batch_writes_run_json(vault_root: Path) -> None:
    """审计材料要落盘，事后能查这一批看了什么、判了什么。"""
    same = "---\ntitle: 规则\n---\n内容\n"
    _seed(vault_root, "projects/demo/rules/R001.md", same)
    _seed(vault_root, "projects/demo/rules/R002.md", same)

    result = run_batch(vault_root, llm=None, now=datetime(2026, 1, 1), write=True)

    run_path = vault_root / "distilled" / result.run_id / "run.json"
    assert run_path.is_file()
    payload = json.loads(run_path.read_text(encoding="utf-8"))
    assert payload["run_id"] == result.run_id
    assert payload["stats"]["assets_scanned"] == 2


def test_merged_entry_hash_matches_written_content(vault_root: Path) -> None:
    """清单里的指纹必须与正文一致。

    早先对着去尾换行的字符串算哈希、却把带换行的正文写进文件，
    客户端 adopt 重算后永远不相等，每次合入都被判成「版本不同」。
    """
    same = "---\ntitle: 规则\n---\n发布前跑全量回归\n"
    _seed(vault_root, "projects/demo/rules/R001.md", same)
    _seed(vault_root, "projects/demo/rules/R002.md", same)

    result = run_batch(vault_root, llm=None, now=datetime(2026, 1, 1), write=False)
    entry = result.manifest.entries[0]

    assert entry.content_hash == compute_hash(entry.content)


def test_nightly_output_round_trips_through_adopt(vault_root: Path) -> None:
    """夜间批产出 → 客户端合入 → 再合入应识别为已完成。

    这是整个闭环最容易断的一环：产物落盘后再读回来，指纹和路径都必须对得上。
    """
    same = "---\ntitle: 规则\n---\n发布前跑全量回归\n"
    _seed(vault_root, "projects/demo/rules/R001.md", same)
    _seed(vault_root, "projects/demo/rules/R002.md", same)

    result = run_batch(vault_root, llm=None, now=datetime(2026, 1, 1), write=False)
    first = adopt(vault_root, result.manifest)

    assert first.added or first.replaced
    merged_path = vault_root / "projects" / "demo" / "rules" / "R003.md"
    assert merged_path.is_file()
    # 被吞掉的两条旧文件要清掉，否则注入时同一条规则出现两次
    assert not (vault_root / "projects" / "demo" / "rules" / "R001.md").exists()

    second = adopt(vault_root, result.manifest)
    assert second.skipped == ["R003"]
    assert second.pending == []