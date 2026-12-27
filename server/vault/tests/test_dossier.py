"""项目档案 job 测试：确定性草稿、模型起草与降级、apply 落地与托管冲突。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from server.vault.dossier import (
    DOSSIER_DIR_TEMPLATE,
    DossierError,
    apply_dossier,
    run_dossier,
)


def _seed(root: Path, rel: str, content: str) -> Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def _seed_project(root: Path, project: str = "demo") -> None:
    _seed(
        root,
        f"projects/{project}/rules/R001.md",
        "---\ntitle: 发布前跑全量\n---\n发布前必须跑一遍全量回归\n",
    )
    _seed(
        root,
        f"projects/{project}/gotchas/G001.md",
        "---\ntitle: Vite 缓存坑\n---\nVite 依赖预构建缓存没清理导致改了代码不生效\n",
    )
    # G001 没有对应场景；下方 S0001 只引用了 G002，不应算给 G001 兜底
    _seed(
        root,
        f"projects/{project}/gotchas/G002.md",
        "---\ntitle: 端口占用\n---\n本地端口被旧进程占用\n",
    )
    _seed(
        root,
        f"projects/{project}/scenarios/S0001.md",
        "# 场景一\n\n复现 G002：旧进程占端口。\n",
    )
    _seed(root, "harness/rules/R010.md", "---\ntitle: 顶层规则\n---\n跨项目通用规则\n")


class _FakeLLM:
    """返回固定 JSON 的假模型。"""

    def __init__(self, payload: dict) -> None:
        self._payload = payload
        self.calls = 0
        self.messages: list = []

    def chat(self, messages, *, schema=None, **kwargs):  # noqa: ANN001
        self.calls += 1
        self.messages = messages
        return {
            "content": json.dumps(self._payload, ensure_ascii=False),
            "usage": {"total_tokens": 10},
            "model": "fake",
        }


class _BrokenLLM:
    """调用即抛异常，验证降级。"""

    def chat(self, messages, *, schema=None, **kwargs):  # noqa: ANN001
        raise RuntimeError("网络断了")


# ---------------------------------------------------------------------------
# 确定性草稿
# ---------------------------------------------------------------------------


def test_run_dossier_writes_three_docs_and_meta(vault_root: Path) -> None:
    _seed_project(vault_root)

    result = run_dossier(vault_root, "demo", now=datetime(2026, 12, 26, 2, 0, 0))

    out_dir = vault_root / DOSSIER_DIR_TEMPLATE.format(project="demo")
    assert Path(result.out_dir) == out_dir
    assert result.mode == "deterministic"
    for name in ("overview.md", "decisions.md", "todo.md", "dossier.json"):
        assert (out_dir / name).is_file(), name

    overview = (out_dir / "overview.md").read_text(encoding="utf-8")
    assert "demo 项目档案" in overview
    assert "R001" in overview and "发布前跑全量" in overview
    assert "G001" in overview and "G002" in overview
    assert "S0001" in overview
    # 顶层规则作为「适用的全局规则」进入档案
    assert "R010" in overview and "顶层规则" in overview
    # 生成说明里带时间与模式
    assert "由 harness dossier 生成" in overview
    assert "2026-12-26T02:00:00" in overview

    meta = json.loads((out_dir / "dossier.json").read_text(encoding="utf-8"))
    assert meta["project"] == "demo"
    assert meta["mode"] == "deterministic"
    assert meta["contents"]["overview.md"] == overview
    assert result.stats["rules"] == 1
    assert result.stats["gotchas"] == 2
    assert result.stats["scenarios"] == 1
    assert result.stats["global_rules"] == 1
    # 只有 G001 没有可回测场景（G002 被 S0001 引用）
    assert result.stats["gotchas_without_scenario"] == 1


def test_todo_lists_gotchas_without_scenario(vault_root: Path) -> None:
    _seed_project(vault_root)

    run_dossier(vault_root, "demo")
    # 草稿落在 distilled，不会碰 projects/demo/docs
    assert not (vault_root / "projects/demo/docs").exists()
    todo_text = (
        vault_root / DOSSIER_DIR_TEMPLATE.format(project="demo") / "todo.md"
    ).read_text(encoding="utf-8")

    assert "- [ ] 为踩坑 G001「Vite 缓存坑」补充可回测场景" in todo_text
    assert "G002" not in todo_text


def test_decisions_preserves_existing_record(vault_root: Path) -> None:
    _seed_project(vault_root)
    existing = "# 决策记录\n\n- 2026-12-20 决定用 SQLite 存索引\n"
    _seed(vault_root, "projects/demo/docs/decisions.md", existing)

    run_dossier(vault_root, "demo")
    draft = (
        vault_root / DOSSIER_DIR_TEMPLATE.format(project="demo") / "decisions.md"
    ).read_text(encoding="utf-8")

    assert "决定用 SQLite 存索引" in draft


def test_todo_preserves_existing_items(vault_root: Path) -> None:
    _seed_project(vault_root)
    _seed(
        vault_root,
        "projects/demo/docs/todo.md",
        "# 待办\n\n- [ ] 补迁移脚本\n- [x] 建表\n",
    )

    run_dossier(vault_root, "demo")
    draft = (
        vault_root / DOSSIER_DIR_TEMPLATE.format(project="demo") / "todo.md"
    ).read_text(encoding="utf-8")

    assert "- [ ] 补迁移脚本" in draft
    assert "- [x] 建表" in draft
    assert "补充可回测场景" in draft


def test_run_dossier_missing_project_raises(vault_root: Path) -> None:
    _seed_project(vault_root)

    with pytest.raises(DossierError) as excinfo:
        run_dossier(vault_root, "ghost")

    assert "ghost" in str(excinfo.value)


def test_run_dossier_empty_project_name_raises(vault_root: Path) -> None:
    with pytest.raises(DossierError):
        run_dossier(vault_root, "  ")


def test_run_dossier_does_not_touch_assets(vault_root: Path) -> None:
    _seed_project(vault_root)
    rule_path = vault_root / "projects/demo/rules/R001.md"
    before = rule_path.read_text(encoding="utf-8")

    run_dossier(vault_root, "demo")

    # 只产草稿：资产与 docs 都不动
    assert rule_path.read_text(encoding="utf-8") == before
    assert not (vault_root / "projects/demo/docs").exists()


# ---------------------------------------------------------------------------
# 模型起草与降级
# ---------------------------------------------------------------------------


def test_run_dossier_uses_model_when_available(vault_root: Path) -> None:
    _seed_project(vault_root)
    llm = _FakeLLM(
        {
            "overview": "# demo 项目档案\n\n模型起草的概览\n",
            "decisions": "# 决策记录\n\n- 2026-12-25 模型整理的决策\n",
            "todo": "# 待办\n\n- [ ] 模型整理的待办\n",
        }
    )

    result = run_dossier(vault_root, "demo", llm=llm)

    assert result.mode == "model"
    assert llm.calls == 1
    assert "模型起草的概览" in result.files["overview.md"]
    # 模型没带生成说明时补上，且保留一级标题在最前
    assert result.files["overview.md"].startswith("# demo 项目档案")
    assert "由 harness dossier 生成（模型起草）" in result.files["overview.md"]
    assert "模型整理的决策" in result.files["decisions.md"]
    assert "模型整理的待办" in result.files["todo.md"]
    # 提示词里带了项目资产
    prompt_text = "\n".join(str(m.get("content", "")) for m in llm.messages)
    assert "demo/R001" in prompt_text


def test_run_dossier_sends_existing_docs_to_model(vault_root: Path) -> None:
    _seed_project(vault_root)
    _seed(vault_root, "projects/demo/docs/decisions.md", "# 决策记录\n\n- 2026-12-01 旧决策别丢\n")
    llm = _FakeLLM(
        {
            "overview": "# 档案\n概览\n",
            "decisions": "# 决策记录\n\n- 2026-12-01 旧决策别丢\n- 2026-12-25 新决策\n",
            "todo": "# 待办\n",
        }
    )

    result = run_dossier(vault_root, "demo", llm=llm)

    prompt_text = "\n".join(str(m.get("content", "")) for m in llm.messages)
    assert "旧决策别丢" in prompt_text
    assert "旧决策别丢" in result.files["decisions.md"]


def test_run_dossier_falls_back_when_model_fails(vault_root: Path) -> None:
    _seed_project(vault_root)

    result = run_dossier(vault_root, "demo", llm=_BrokenLLM())

    assert result.mode == "deterministic"
    assert "已降级为确定性草稿" in result.notes[0]
    assert "demo 项目档案" in result.files["overview.md"]


def test_run_dossier_falls_back_when_model_output_incomplete(vault_root: Path) -> None:
    _seed_project(vault_root)
    llm = _FakeLLM({"overview": "# 档案\n概览\n", "decisions": "", "todo": "# 待办\n"})

    result = run_dossier(vault_root, "demo", llm=llm)

    assert result.mode == "deterministic"
    assert "缺少字段" in result.notes[0]


# ---------------------------------------------------------------------------
# 落地 apply
# ---------------------------------------------------------------------------


def test_apply_writes_docs_and_is_idempotent(vault_root: Path) -> None:
    _seed_project(vault_root)
    run_dossier(vault_root, "demo")

    first = apply_dossier(vault_root, "demo")

    assert first.ok
    assert set(first.written) == {"overview.md", "decisions.md", "todo.md"}
    docs_dir = vault_root / "projects/demo/docs"
    assert (docs_dir / "overview.md").is_file()
    assert (docs_dir / "todo.md").is_file()
    assert (docs_dir / "decisions.md").is_file()
    # 状态文件记录了托管哈希
    state_path = vault_root / "distilled/dossier-state/demo.json"
    assert state_path.is_file()

    second = apply_dossier(vault_root, "demo")

    assert second.ok
    assert second.written == []
    assert set(second.skipped) == {"overview.md", "decisions.md", "todo.md"}


def test_apply_dry_run_writes_nothing(vault_root: Path) -> None:
    _seed_project(vault_root)
    run_dossier(vault_root, "demo")

    result = apply_dossier(vault_root, "demo", dry_run=True)

    assert result.written
    assert not (vault_root / "projects/demo/docs").exists()


def test_apply_updates_managed_docs_with_backup(vault_root: Path) -> None:
    _seed_project(vault_root)
    run_dossier(vault_root, "demo")
    apply_dossier(vault_root, "demo")
    todo_before = (vault_root / "projects/demo/docs/todo.md").read_text(encoding="utf-8")

    # 新增一个没有场景的踩坑 → 重新生成后 todo 草稿会多一条
    _seed(
        vault_root,
        "projects/demo/gotchas/G003.md",
        "---\ntitle: 新坑\n---\n又踩了一个坑\n",
    )
    run_dossier(vault_root, "demo")
    result = apply_dossier(vault_root, "demo")

    assert "todo.md" in result.written
    assert "todo.md" in result.backed_up
    docs_todo = (vault_root / "projects/demo/docs/todo.md").read_text(encoding="utf-8")
    assert "G003" in docs_todo
    # 覆盖前备份里是旧内容
    backup = Path(result.backup_dir) / "todo.md"
    assert backup.read_text(encoding="utf-8") == todo_before


def test_apply_keeps_user_edited_doc_as_pending(vault_root: Path) -> None:
    _seed_project(vault_root)
    run_dossier(vault_root, "demo")
    apply_dossier(vault_root, "demo")
    docs_todo = vault_root / "projects/demo/docs/todo.md"
    edited = docs_todo.read_text(encoding="utf-8") + "- [ ] 用户手加的待办\n"
    docs_todo.write_text(edited, encoding="utf-8")

    # 草稿不变时 apply 会跳过（内容一致按哈希比较其实是不同 → 走 pending 判定）
    result = apply_dossier(vault_root, "demo")

    assert "todo.md" in result.pending
    assert "todo.md" not in result.written
    assert docs_todo.read_text(encoding="utf-8") == edited

    forced = apply_dossier(vault_root, "demo", force=True)

    assert "todo.md" in forced.written
    assert "用户手加的待办" not in docs_todo.read_text(encoding="utf-8")


def test_apply_does_not_overwrite_unmanaged_existing_docs(vault_root: Path) -> None:
    _seed_project(vault_root)
    existing = "# 我自己写的档案\n\n手写内容\n"
    _seed(vault_root, "projects/demo/docs/overview.md", existing)
    run_dossier(vault_root, "demo")

    result = apply_dossier(vault_root, "demo")

    assert "overview.md" in result.pending
    assert "overview.md" not in result.written
    assert (vault_root / "projects/demo/docs/overview.md").read_text(encoding="utf-8") == existing
    # 其余两份没有本地文件，照常写入
    assert "decisions.md" in result.written
    assert "todo.md" in result.written


def test_apply_without_draft_reports_error(vault_root: Path) -> None:
    _seed_project(vault_root)

    result = apply_dossier(vault_root, "demo")

    assert not result.ok
    assert "草稿目录不存在" in result.errors[0]


def test_apply_missing_project_raises(vault_root: Path) -> None:
    with pytest.raises(DossierError):
        apply_dossier(vault_root, "ghost")


def test_apply_corrupted_state_treated_as_empty(vault_root: Path) -> None:
    """托管状态文件损坏 → 按未托管处理，手改文档进 pending，不静默覆盖。"""
    _seed_project(vault_root)
    run_dossier(vault_root, "demo")
    apply_dossier(vault_root, "demo")

    state = vault_root / "distilled" / "dossier-state" / "demo.json"
    state.write_text("{not json", encoding="utf-8")

    docs_todo = vault_root / "projects" / "demo" / "docs" / "todo.md"
    edited = docs_todo.read_text(encoding="utf-8") + "- [ ] 手加的待办\n"
    docs_todo.write_text(edited, encoding="utf-8")

    result = apply_dossier(vault_root, "demo")

    assert "todo.md" in result.pending
    assert "todo.md" not in result.written
    assert "手加的待办" in docs_todo.read_text(encoding="utf-8")