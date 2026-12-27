"""上下文装配测试：vault_context / build_injection / write_injection（离线、确定性、预算）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from server.vault import context as ctx
from server.vault.context import (
    INJECTION_CACHE_RELPATH,
    VaultNotFoundError,
    build_injection,
    resolve_vault_root,
    vault_context,
    write_injection,
)


def _seed(root: Path, rel: str, content: str) -> Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def _seed_vault(root: Path) -> None:
    _seed(root, "MEMORY.md", "# 本体背景\n\n我是 AI 工程师，主要写 Python。\n")
    _seed(
        root,
        "projects/demo/rules/R001.md",
        "---\ntitle: 发布前跑全量\n---\n发布前必须跑一遍全量回归\n",
    )
    _seed(
        root,
        "projects/demo/gotchas/G001.md",
        "---\ntitle: Vite 缓存坑\n---\nVite 依赖预构建缓存没清理导致改了代码不生效\n",
    )
    _seed(
        root,
        "projects/demo/docs/decisions.md",
        "# 决策记录\n\n- 2026-12-20 决定用 SQLite 存索引\n",
    )
    _seed(root, "projects/demo/docs/todo.md", "# 待办\n\n- [ ] 补迁移脚本\n")
    _seed(root, "harness/rules/R010.md", "---\ntitle: 顶层规则\n---\n跨项目通用规则\n")


# ---------------------------------------------------------------------------
# vault 路径解析
# ---------------------------------------------------------------------------


def test_resolve_vault_root_prefers_argument(tmp_path: Path, vault_root: Path) -> None:
    vault_root.mkdir(parents=True)

    assert resolve_vault_root(vault_root) == vault_root


def test_resolve_vault_root_missing_argument_dir_raises(tmp_path: Path) -> None:
    with pytest.raises(VaultNotFoundError):
        resolve_vault_root(tmp_path / "nope")


def test_resolve_vault_root_uses_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = tmp_path / "from-env"
    vault.mkdir()
    monkeypatch.setenv(ctx.ENV_VAULT_ROOT, str(vault))

    assert resolve_vault_root() == vault


def test_resolve_vault_root_env_missing_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ctx.ENV_VAULT_ROOT, str(tmp_path / "ghost"))

    with pytest.raises(VaultNotFoundError):
        resolve_vault_root()


def test_resolve_vault_root_without_login_raises(app_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ctx.ENV_VAULT_ROOT, raising=False)

    with pytest.raises(VaultNotFoundError):
        resolve_vault_root()


# ---------------------------------------------------------------------------
# 完整上下文
# ---------------------------------------------------------------------------


def test_vault_context_auto_selects_single_project(vault_root: Path) -> None:
    _seed_vault(vault_root)

    payload = vault_context(vault_root)

    assert payload["project"] == "demo"
    assert payload["project_source"] == "auto"
    assert payload["resume"]["decisions"][0]["text"] == "决定用 SQLite 存索引"
    assert payload["resume"]["open_todos"][0]["text"] == "补迁移脚本"
    assert payload["rule_index"]
    assert "本体背景" in payload["markdown"]
    assert "续接简报：demo" in payload["markdown"]
    assert "## 资产索引（规则与个人档案同级，按分类" in payload["markdown"]
    assert payload["index"]
    assert payload["counts"]["rules"] >= 1


def test_vault_context_requires_project_when_multiple(vault_root: Path) -> None:
    _seed_vault(vault_root)
    _seed(vault_root, "projects/other/rules/R001.md", "---\ntitle: 另一个项目\n---\n正文\n")

    payload = vault_context(vault_root)

    assert payload["project"] == ""
    assert payload["project_source"] == "none"
    # 不指定项目时仍给出全部规则索引，决策 / 待办留空
    assert payload["resume"]["decisions"] == []
    assert {r["qualified_id"] for r in payload["rule_index"]} >= {"demo/R001", "other/R001"}

    explicit = vault_context(vault_root, project="other")
    assert explicit["project"] == "other"
    assert explicit["project_source"] == "explicit"


def test_vault_context_passes_since_and_query(vault_root: Path) -> None:
    _seed_vault(vault_root)

    payload = vault_context(vault_root, since="2026-12-19", query="Vite 缓存", top_k=1)

    # 2026-12-20 落在 since=2026-12-19 之后；查询词把踩坑排到第一
    assert len(payload["resume"]["decisions"]) == 1
    assert payload["rule_index"][0]["asset_id"] == "G001"
    assert len(payload["rule_index"]) == 1


def test_vault_context_offline_never_touches_network(vault_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """上下文装配是纯文件读取：把 socket 封死也必须成功。"""
    import socket

    def _boom(*args, **kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("上下文装配不应访问网络")

    monkeypatch.setattr(socket, "socket", _boom)
    _seed_vault(vault_root)

    payload = vault_context(vault_root)

    assert payload["project"] == "demo"


# ---------------------------------------------------------------------------
# 每轮注入
# ---------------------------------------------------------------------------


def test_build_injection_is_deterministic_and_compact(vault_root: Path) -> None:
    _seed_vault(vault_root)

    first = build_injection(vault_root)
    second = build_injection(vault_root)

    assert first == second
    assert "TeamHarness 上下文" in first
    assert "我是 AI 工程师" in first
    assert "当前项目：demo" in first
    assert "决定用 SQLite 存索引" in first
    assert "- [ ] 补迁移脚本" in first
    assert "## 资产索引" in first
    assert "projects/demo/rules/R001.md" in first
    assert "- [规则] R001 发布前跑全量：发布前必须跑一遍全量回归 → projects/demo/rules/R001.md" in first
    # 注入只带索引与单行摘要，不带 frontmatter 原文块
    assert "---" not in first


def test_build_injection_respects_budget_and_notes_truncation(vault_root: Path) -> None:
    _seed_vault(vault_root)
    for i in range(2, 40):
        _seed(
            vault_root,
            f"projects/demo/rules/R{i:03d}.md",
            f"---\ntitle: 规则 {i}\n---\n规则正文 {i}\n",
        )

    full = build_injection(vault_root, budget_chars=100000)
    small = build_injection(vault_root, budget_chars=400)

    assert len(small) < len(full)
    assert len(small) <= 500
    # 预算再紧也要保住开头（本体背景）和省略说明
    assert "TeamHarness 上下文" in small
    assert "条索引因预算省略" in small


def test_write_injection_writes_cache_file(vault_root: Path) -> None:
    _seed_vault(vault_root)

    path = write_injection(vault_root)

    assert path == vault_root / INJECTION_CACHE_RELPATH
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    assert text.startswith("<!--")
    assert "当前项目：demo" in text
    # 缓存目录在 .gitignore 里，不会随仓库同步
    from server.vault.layout import DEFAULT_GITIGNORE

    assert ".harness-cache/" in DEFAULT_GITIGNORE


def test_vault_context_empty_vault_does_not_crash(tmp_path: Path) -> None:
    """空金库：不崩，计数为零，给出「暂无」占位。"""
    payload = vault_context(tmp_path)

    assert payload["project"] == ""
    assert payload["counts"]["rules"] == 0
    assert "（暂无）" in payload["markdown"]


def test_build_injection_tiny_budget_keeps_header(vault_root: Path) -> None:
    """预算被压到下限也要保住标题与本体背景开头。"""
    _seed_vault(vault_root)

    text = build_injection(vault_root, budget_chars=1)

    assert "TeamHarness 上下文" in text
    assert len(text) >= 1


def test_build_injection_explicit_project(vault_root: Path) -> None:
    """显式指定项目时注入只带该项目的上下文。"""
    _seed_vault(vault_root)
    _seed(vault_root, "projects/other/rules/R001.md", "---\ntitle: 另一个项目\n---\n正文\n")

    text = build_injection(vault_root, project="other")

    assert "当前项目：other" in text