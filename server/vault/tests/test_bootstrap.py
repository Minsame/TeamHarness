"""bootstrap 端到端测试（本地初始化与克隆两条路径）。

验收口径与技术方案一致：一条命令之后，
- 仓库骨架在
- 上下文快照在（换机后 agent 开场能直接读）
- 目录非空且不是仓库时必须拒绝，且一个字节都不能删
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from server.vault import git_ops
from server.vault.bootstrap import CONTEXT_FILENAME, bootstrap, default_local_root
from server.vault.paths import profile_dir
from server.vault.profile import load_profile

requires_git = pytest.mark.skipif(not shutil.which("git"), reason="需要本机安装 git")


@requires_git
def test_bootstrap_local_init(vault_root: Path, app_home: Path) -> None:
    """无远端时本地初始化：建仓库、建骨架、写快照。"""
    result = bootstrap("alice", local_root=vault_root, softwares=[])

    assert result.ok, [s.detail for s in result.steps]
    assert git_ops.is_repo(vault_root)
    assert (vault_root / "MEMORY.md").is_file()
    assert (vault_root / ".teamharness" / "vault.yaml").is_file()

    context = profile_dir("alice") / CONTEXT_FILENAME
    assert context.is_file()
    text = context.read_text(encoding="utf-8")
    assert "alice" in text
    assert "本体背景" in text


@requires_git
def test_bootstrap_records_profile(vault_root: Path, app_home: Path) -> None:
    """bootstrap 之后 profile 要记住 vault 路径，供 status / sync 复用。"""
    result = bootstrap("alice", local_root=vault_root, softwares=[])
    profile = load_profile("alice")

    assert result.ok
    assert profile is not None
    assert Path(profile.local_root) == vault_root


@requires_git
def test_bootstrap_refuses_non_empty_non_repo(tmp_path: Path, app_home: Path) -> None:
    """目标目录已有内容且不是仓库时拒绝执行，且不删除用户文件。"""
    target = tmp_path / "occupied"
    target.mkdir()
    precious = target / "important.txt"
    precious.write_text("别删我", encoding="utf-8")

    result = bootstrap("alice", local_root=target, softwares=[])

    assert result.ok is False
    failed = result.failed_step()
    assert failed is not None and failed.name == "workspace"
    assert precious.read_text(encoding="utf-8") == "别删我"


@requires_git
def test_bootstrap_reuses_existing_repo(vault_root: Path, app_home: Path) -> None:
    """第二次 bootstrap 复用已有仓库，不重新初始化。"""
    bootstrap("alice", local_root=vault_root, softwares=[])
    second = bootstrap("alice", local_root=vault_root, softwares=[])

    assert second.ok
    assert "复用已有仓库" in second.steps[1].detail


@requires_git
def test_bootstrap_clones_from_local_remote(tmp_path: Path, app_home: Path) -> None:
    """有远端地址时走克隆：模拟换机后的第一条命令。"""
    source = tmp_path / "source-vault"
    git_ops.init_repo(source)
    git_ops.ensure_identity(source)
    (source / "MEMORY.md").write_text("# 已有背景\n", encoding="utf-8")
    git_ops.run_git(["add", "-A"], cwd=source, check=True)
    git_ops.run_git(["commit", "-m", "init"], cwd=source, check=True)

    dest = tmp_path / "new-machine"
    result = bootstrap(
        "bob",
        vault_url=source.as_uri(),
        local_root=dest,
        softwares=[],
    )

    assert result.ok, [s.detail for s in result.steps]
    assert (dest / "MEMORY.md").read_text(encoding="utf-8").strip() == "# 已有背景"
    # 骨架补齐但已有正文不被模板覆盖
    assert "# 已有背景" in (dest / "MEMORY.md").read_text(encoding="utf-8")


@requires_git
def test_bootstrap_dry_run_writes_nothing(vault_root: Path, app_home: Path) -> None:
    """预演不建目录、不建仓库、不写快照。"""
    result = bootstrap("alice", local_root=vault_root, softwares=[], dry_run=True)

    assert result.ok
    assert not vault_root.exists()
    assert not profile_dir("alice").exists()


def test_default_local_root_is_user_visible(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """默认落盘位置在用户主目录下、按账号分目录（不是藏进机关目录）。"""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    root = default_local_root("alice")
    assert root.parent == tmp_path / "harness-vaults"


def test_empty_account_fails() -> None:
    """空账号直接失败，不产生半套配置。"""
    result = bootstrap("   ")
    assert result.ok is False
    assert result.steps[0].name == "profile"
