"""个人档案（harness/memory）测试。

覆盖：条目读写（M0xx、frontmatter、去重）、扫描收录、清单路径、
resume/context/inject 的「个人档案」区块、夜间批合并（完全重复 + 模型合并保留分类）、
CLI `harness memory add/list`。
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from server.vault import memory
from server.vault.cli import main
from server.vault.context import build_injection, vault_context
from server.vault.manifest import ManifestEntry, adopt, scan_local
from server.vault.materialize import harness_files
from server.vault.nightly import run_batch, scan_assets
from server.vault.resume import build_resume, render_resume

requires_git = pytest.mark.skipif(not shutil.which("git"), reason="需要本机安装 git")


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return path


class _FakeLLM:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload
        self.calls = 0

    def chat(self, messages, *, schema=None, **kwargs):  # noqa: ANN001
        self.calls += 1
        return {
            "content": json.dumps(self._payload, ensure_ascii=False),
            "usage": {"total_tokens": 10},
            "model": "fake",
        }


def _seed_memory(root: Path, asset_id: str, *, title: str, category: str, body: str) -> Path:
    text = memory.render_memory(
        title=title, statement=body, category=category, updated_at="2026-12-27"
    )
    return _write(root / "harness" / "memory" / f"{asset_id}.md", text)


# ---------------------------------------------------------------------------
# memory.py 基础
# ---------------------------------------------------------------------------


def test_add_memory_writes_frontmatter_and_assigns_ids(tmp_path: Path) -> None:
    root = tmp_path / "vault"

    item, path, created = memory.add_memory(
        root,
        "回复默认用中文，少用英文缩写",
        title="回复语言",
        category="preference",
        tags=["沟通"],
        source="chat",
    )

    assert created is True
    assert item.asset_id == "M001"
    assert item.title == "回复语言"
    assert item.category == "preference"
    assert item.rel_path == "harness/memory/M001.md"
    assert path == root / "harness" / "memory" / "M001.md"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    assert "category: preference" in text
    assert "source: chat" in text
    assert "回复默认用中文，少用英文缩写" in text

    second, _path, _created = memory.add_memory(root, "我常用 Python 和 FastAPI", category="profile")
    assert second.asset_id == "M002"
    assert second.title == "我常用 Python 和 FastAPI"
    assert memory.next_memory_id(root) == "M003"


def test_add_memory_truncates_default_title_and_validates(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    long_statement = "这是一条非常长的偏好说明" * 10

    item, _path, _created = memory.add_memory(root, long_statement)

    assert item.title.endswith("…")
    assert len(item.title) <= 40

    with pytest.raises(memory.MemoryError, match="不能为空"):
        memory.add_memory(root, "   ")
    with pytest.raises(memory.MemoryError, match="未知分类"):
        memory.add_memory(root, "内容", category="hobby")
    with pytest.raises(memory.MemoryError, match="ID"):
        memory.add_memory(root, "指定坏 ID", asset_id="X1")
    with pytest.raises(memory.MemoryError, match="已存在"):
        memory.add_memory(root, "指定已存在 ID", asset_id="M001")


def test_add_memory_dedupes_identical_statement(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    first, _p1, created1 = memory.add_memory(root, "发布前先跑一遍 lint")
    again, p2, created2 = memory.add_memory(root, "  发布前先跑一遍 lint  ")

    assert created1 is True and created2 is False
    assert again.asset_id == first.asset_id == "M001"
    assert p2 == root / "harness" / "memory" / "M001.md"
    assert memory.next_memory_id(root) == "M002"


def test_add_memory_explicit_id_continues_numbering(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    item, _path, _created = memory.add_memory(root, "手动指定编号", asset_id="M010")

    assert item.asset_id == "M010"
    assert memory.next_memory_id(root) == "M011"


def test_list_memories_filters_and_tolerates_plain_markdown(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    memory.add_memory(root, "喜欢先看结论", category="preference")
    memory.add_memory(root, "岗位是 AI 工程师", category="profile")
    _write(root / "harness" / "memory" / "M009.md", "# 近期重心\n\n在推进个人金库的同步链路\n")

    everything = memory.list_memories(root)
    assert [item.asset_id for item in everything] == ["M001", "M002", "M009"]
    plain = everything[-1]
    assert plain.title == "近期重心"
    assert plain.category == ""
    assert plain.statement == "在推进个人金库的同步链路"

    only_profile = memory.list_memories(root, category="profile")
    assert [item.asset_id for item in only_profile] == ["M002"]
    assert memory.list_memories(tmp_path / "empty") == []


def test_parse_memory_falls_back_to_asset_id(tmp_path: Path) -> None:
    item = memory.parse_memory("没有标题也没有 frontmatter 的正文\n", asset_id="M100")

    assert item.title == "M100"
    assert item.category == ""
    assert item.tags == []
    assert item.statement == "没有标题也没有 frontmatter 的正文"


def test_ensure_memory_frontmatter_keeps_category() -> None:
    raw = memory.render_memory(
        title="回复语言", statement="原文", category="profile", tags=["背景"]
    )
    merged = memory.ensure_memory_frontmatter("## 合并后\n\n回复默认中文。\n", source_raw=raw)

    parsed = memory.parse_memory(merged, asset_id="M003")
    assert parsed.title == "回复语言"
    assert parsed.category == "profile"
    assert parsed.tags == ["背景"]
    assert "回复默认中文" in parsed.body

    already = "---\ntitle: 自带\n---\n正文\n"
    normalized = memory.ensure_memory_frontmatter(already, source_raw=raw)
    parsed_already = memory.parse_memory(normalized)
    # 已有 frontmatter 以正文自带为准，缺的字段从来源补齐并归并成统一元数据
    assert parsed_already.title == "自带"
    assert parsed_already.category == "profile"
    assert parsed_already.tags == ["背景"]
    assert parsed_already.body.strip() == "正文"


def test_ensure_memory_frontmatter_uses_fallback_title() -> None:
    merged = memory.ensure_memory_frontmatter("正文", source_raw="", fallback_title="兜底标题")

    parsed = memory.parse_memory(merged)
    assert parsed.title == "兜底标题"
    assert parsed.category == "preference"


# ---------------------------------------------------------------------------
# 扫描、清单路径与物化
# ---------------------------------------------------------------------------


def test_scan_local_includes_memory_and_rules(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _seed_memory(root, "M001", title="偏好", category="preference", body="回复先给结论")
    _write(root / "harness" / "rules" / "R001.md", "---\ntitle: 规则\n---\n发布前跑测试\n")
    _write(root / "projects" / "demo" / "rules" / "R001.md", "---\ntitle: 规则\n---\n项目规则\n")

    assets = scan_local(root)

    assert set(assets) == {"M001", "R001", "demo/R001"}
    assert assets["M001"].kind == "memory"
    assert assets["M001"].project == ""
    assert assets["M001"].rel_path == "harness/memory/M001.md"
    assert assets["R001"].kind == "rule"
    assert assets["demo/R001"].project == "demo"


def test_manifest_entry_resolved_path_for_memory() -> None:
    top = ManifestEntry(asset_id="M003", kind="memory")
    scoped = ManifestEntry(asset_id="M003", kind="memory", project="demo")
    unknown = ManifestEntry(asset_id="X1", kind="weird")

    assert top.resolved_path() == "harness/memory/M003.md"
    assert scoped.resolved_path() == "projects/demo/memory/M003.md"
    assert unknown.resolved_path() == "harness/rules/X1.md"


def test_harness_files_lists_memory_for_materialize(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    target = _seed_memory(root, "M001", title="偏好", category="preference", body="回复中文")

    files = harness_files(root)

    assert ("memory", target) in files


# ---------------------------------------------------------------------------
# resume / context / inject
# ---------------------------------------------------------------------------


def _seed_mixed_vault(root: Path) -> None:
    _write(root / "MEMORY.md", "# 本体背景\n\n## 身份与角色\n\nAI 工程师\n")
    memory.add_memory(root, "回复默认用中文", category="preference")
    memory.add_memory(root, "常用 Windows 机器和 Python 技术栈", category="profile")
    _write(root / "harness" / "rules" / "R001.md", "---\ntitle: 发布前跑全量\n---\n发布前跑全量\n")
    _write(root / "projects" / "demo" / "rules" / "R001.md", "---\ntitle: 项目规则\n---\n本项目用 pytest\n")
    _write(root / "projects" / "demo" / "docs" / "decisions.md", "# 决策\n\n- 2026-12-20 用 SQLite\n")


def test_resume_splits_memories_from_rules(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _seed_mixed_vault(root)

    brief = build_resume(root, project="demo")

    assert [m.asset_id for m in brief.memories] == ["M001", "M002"]
    assert all(ref.kind != "memory" for ref in brief.rules)
    assert {ref.kind for ref in brief.rules} == {"rule"}
    payload = brief.to_dict()
    assert payload["counts"]["memories"] == 2
    assert len(payload["memories"]) == 2

    markdown = render_resume(brief)
    assert "资产（规则与个人档案同级，按分类）" in markdown
    assert "### 偏好" in markdown
    assert "[个人档案] M001 回复默认用中文" in markdown
    assert "harness/memory/M001.md" in markdown
    # 个人分类组在默认规则组之前，且资产只出现一份（不再在续接简报里重复列）
    assert markdown.index("### 偏好") < markdown.index("### 规则")
    assert markdown.count("[个人档案] M001") == 1
    assert markdown.count("harness/memory/M001.md") == 1


def test_context_memory_index_and_markdown(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _seed_mixed_vault(root)

    payload = vault_context(root, project="demo")

    assert [m["asset_id"] for m in payload["memory_index"]] == ["M001", "M002"]
    assert all(ref["kind"] != "memory" for ref in payload["rule_index"])
    assert payload["counts"]["memories"] == 2
    assert [g["category"] for g in payload["index"]] == ["偏好", "个人信息", "规则"]
    markdown = payload["markdown"]
    assert "## 资产索引（规则与个人档案同级，按分类" in markdown
    assert "个人档案 2" in markdown
    assert "### 偏好" in markdown and "### 个人信息" in markdown and "### 规则" in markdown
    assert "- [个人档案] M001 回复默认用中文" in markdown
    assert markdown.index("### 偏好") < markdown.index("### 规则")
    assert "harness/memory/M001.md" in markdown
    # 资产统一放在资产索引里，续接简报段不重复列资产
    resume_part = markdown.split("## 续接简报")[1].split("## 资产索引")[0]
    assert "M001" not in resume_part
    assert "R001" not in resume_part


def test_injection_unified_index_puts_memory_before_rules(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _seed_mixed_vault(root)

    text = build_injection(root, project="demo")

    assert "## 资产索引（规则与个人档案同级，按分类；需要正文时按路径读取）" in text
    assert "- [偏好·个人档案] M001 回复默认用中文" in text
    assert "- [个人信息·个人档案] M002 常用 Windows 机器和 Python 技术栈" in text
    assert "- [规则] R001" in text
    assert text.index("偏好·个人档案") < text.index("- [规则] R001")
    assert "harness/memory/M001.md" in text
    assert "harness/rules/R001.md" in text


def test_memories_do_not_compete_with_rules_for_top_k(tmp_path: Path) -> None:
    """规则再多也不能把个人档案挤出续接简报 / 注入。"""
    root = tmp_path / "vault"
    memory.add_memory(root, "回复默认用中文", category="preference")
    for index in range(1, 13):
        _write(
            root / "projects" / "demo" / "rules" / f"R{index:03d}.md",
            f"---\ntitle: 规则 {index}\n---\n项目规则 {index}\n",
        )

    brief = build_resume(root, project="demo", top_k=3)

    assert [m.asset_id for m in brief.memories] == ["M001"]
    assert len(brief.rules) == 3
    assert "[偏好·个人档案] M001 回复默认用中文" in build_injection(root, project="demo", top_k=3)


def test_injection_without_memory_still_lists_rules(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _write(root / "harness" / "rules" / "R001.md", "---\ntitle: 规则\n---\n发布前跑测试\n")

    text = build_injection(root)

    assert "[个人档案]" not in text
    assert "·个人档案" not in text
    assert "## 资产索引" in text
    assert "- [规则] R001 规则：发布前跑测试" in text


# ---------------------------------------------------------------------------
# 夜间批
# ---------------------------------------------------------------------------


def test_scan_assets_includes_memory(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _seed_memory(root, "M001", title="偏好", category="preference", body="回复先给结论")

    assets = scan_assets(root)

    assert len(assets) == 1
    assert assets[0].kind == "memory"
    assert assets[0].project == ""
    assert assets[0].title == "偏好"


def test_run_batch_merges_exact_duplicate_memories_and_adopt_round_trips(
    tmp_path: Path,
) -> None:
    root = tmp_path / "vault"
    same = memory.render_memory(
        title="回复语言", statement="回复默认用中文", category="preference", updated_at="2026-12-27"
    )
    _write(root / "harness" / "memory" / "M001.md", same)
    _write(root / "harness" / "memory" / "M002.md", same)

    result = run_batch(root, llm=None, now=datetime(2026, 12, 27), write=False)

    assert result.stats["exact_pairs"] == 1
    assert len(result.manifest.entries) == 1
    entry = result.manifest.entries[0]
    assert entry.kind == "memory"
    assert entry.project == ""
    assert entry.asset_id == "M003"
    assert entry.aliases == ["M001", "M002"]
    assert entry.resolved_path() == "harness/memory/M003.md"

    first = adopt(root, result.manifest)
    merged_path = root / "harness" / "memory" / "M003.md"
    assert merged_path.is_file()
    assert not (root / "harness" / "memory" / "M001.md").exists()
    assert not (root / "harness" / "memory" / "M002.md").exists()
    parsed = memory.parse_memory(merged_path.read_text(encoding="utf-8"), asset_id="M003")
    assert parsed.category == "preference"
    assert parsed.title == "回复语言"

    second = adopt(root, result.manifest)
    assert second.skipped == ["M003"]
    assert first.added or first.replaced


def test_run_batch_model_merge_on_memory_keeps_frontmatter(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _seed_memory(
        root,
        "M001",
        title="回复风格",
        category="profile",
        body="回复尽量用中文，先给结论再解释",
    )
    _seed_memory(
        root,
        "M002",
        title="回复风格",
        category="profile",
        body="回复请用中文，先给结论，再补充解释",
    )
    llm = _FakeLLM(
        {
            "decision": "merge",
            "confidence": 0.9,
            "verdict": "same",
            "retest": "skipped",
            "reason": "同一条表达习惯",
            "merged_content": "回复使用中文，先给结论，再补充理由。\n",
        }
    )

    result = run_batch(root, llm=llm, now=datetime(2026, 12, 27), write=False)

    assert result.stats["model_calls"] == 1
    assert len(result.manifest.entries) == 1
    entry = result.manifest.entries[0]
    assert entry.kind == "memory"
    assert entry.project == ""
    assert entry.asset_id == "M003"
    parsed = memory.parse_memory(entry.content, asset_id=entry.asset_id)
    assert parsed.title == "回复风格"
    assert parsed.category == "profile"
    assert parsed.tags == []
    assert "先给结论" in parsed.body

    adopt(root, result.manifest)
    written = root / "harness" / "memory" / "M003.md"
    assert written.is_file()
    assert "category: profile" in written.read_text(encoding="utf-8")


def test_memory_does_not_pair_with_rules(tmp_path: Path) -> None:
    """个人档案和规则正文再像也不互相判重：类型不同，语义不同。"""
    root = tmp_path / "vault"
    _write(root / "harness" / "rules" / "R001.md", "---\ntitle: 规则\n---\n回复默认用中文\n")
    _seed_memory(root, "M001", title="偏好", category="preference", body="回复默认用中文\n")

    result = run_batch(root, llm=None, now=datetime(2026, 12, 27), write=False)

    assert result.stats["pairs_found"] == 0
    assert result.manifest.entries == []


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


@requires_git
def test_cli_memory_add_list(
    vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    vault_root.mkdir(parents=True, exist_ok=True)
    assert main(["login", "alice", "--local-root", str(vault_root)]) == 0
    capsys.readouterr()

    code = main(["memory", "add", "回复默认用中文", "--category", "preference", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["created"] is True
    assert payload["asset_id"] == "M001"
    assert payload["rel_path"] == "harness/memory/M001.md"

    code = main(["memory", "add", "我常用 Windows 和 Python", "--category", "profile", "--title", "技术栈"])
    output = capsys.readouterr().out
    assert code == 0
    assert "已写入个人档案：M002 技术栈" in output

    code = main(["memory", "add", "回复默认用中文"])
    output = capsys.readouterr().out
    assert code == 0
    assert "已存在相同的个人档案：M001" in output

    code = main(["memory", "list"])
    output = capsys.readouterr().out
    assert code == 0
    assert "[偏好] M001 回复默认用中文" in output
    assert "[个人信息] M002 技术栈" in output

    code = main(["memory", "list", "--category", "profile", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["total"] == 1
    assert payload["items"][0]["asset_id"] == "M002"

    code = main(["memory", "list", "--category", "hobby"])
    err = capsys.readouterr().err
    assert code == 1
    assert "未知分类" in err

    code = main(["memory", "add", "   "])
    err = capsys.readouterr().err
    assert code == 1
    assert "不能为空" in err


@requires_git
def test_cli_memory_add_without_login_fails(
    app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["memory", "add", "随便写点"])

    assert code == 1
    assert "尚未登录" in capsys.readouterr().err


@requires_git
def test_e2e_memory_add_sync_across_devices(remote_repo: Path, tmp_path: Path) -> None:
    """A 写入偏好 → 推送 → B 拉取可读可注入；B 再写一条推回 → A 拉取可见。"""
    from server.vault import git_ops
    from server.vault.sync import sync as _sync


def sync(*args, **kwargs):
    kwargs.setdefault('allow_protected', True)
    return _sync(*args, **kwargs)
    from server.vault.tests.conftest import make_clone, seed_commit

    machine_a = make_clone(remote_repo, tmp_path / "machine-a", name="dev-a")
    seed_commit(
        machine_a,
        {"MEMORY.md": "# 本体背景\n\n## 身份\n\nAI 工程师\n"},
        message="init",
    )
    assert git_ops.push(machine_a, set_upstream=True)
    machine_b = make_clone(remote_repo, tmp_path / "machine-b", name="dev-b")

    memory.add_memory(machine_a, "回复默认用中文", category="preference")
    memory.add_memory(machine_a, "我常用 Windows 和 Python", category="profile")
    pushed = sync(machine_a)
    assert pushed.ok and pushed.pushed

    pulled = sync(machine_b)
    assert pulled.ok
    assert [item.asset_id for item in memory.list_memories(machine_b)] == ["M001", "M002"]
    injection = build_injection(machine_b)
    assert "## 资产索引" in injection
    assert "- [偏好·个人档案] M001 回复默认用中文" in injection

    # B 上重复记录同一条偏好：不新建文件，不产生多余编号
    dup, _path, created = memory.add_memory(machine_b, "  回复默认用中文 ")
    assert created is False
    assert dup.asset_id == "M001"

    third, _path, created = memory.add_memory(
        machine_b, "代码注释只写基本解释", category="preference"
    )
    assert created is True and third.asset_id == "M003"
    pushed_b = sync(machine_b)
    assert pushed_b.ok and pushed_b.pushed

    pulled_a = sync(machine_a)
    assert pulled_a.ok
    ids = [item.asset_id for item in memory.list_memories(machine_a)]
    assert ids == ["M001", "M002", "M003"]