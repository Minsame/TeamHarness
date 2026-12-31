"""vault 模块测试的公共夹具。

所有用例都必须把机关目录指到临时路径（HARNESS_HOME），否则会写真实 %APPDATA%，
在开发机上跑一次测试就污染用户配置——这类事故修起来比写功能贵得多。
"""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolate_software_memories(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """所有用例默认把工具记忆目录重定向到 tmp，避免物化写进真实 ~/.codex、~/.trae-cn。"""
    from server.coding_adapters.fingerprints import SOFTWARE_FINGERPRINTS

    for name, fingerprint in SOFTWARE_FINGERPRINTS.items():
        if isinstance(fingerprint, dict) and fingerprint.get("memory"):
            monkeypatch.setitem(fingerprint, "memory", str(tmp_path / f"{name}-memory"))


@pytest.fixture()
def app_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """把机关目录隔离到 tmp，并返回该路径。"""
    home = tmp_path / "apphome"
    monkeypatch.setenv("HARNESS_HOME", str(home))
    monkeypatch.setenv("HARNESS_GLOBAL_SKILL_DIRS", str(tmp_path / "global-skills"))
    return home


@pytest.fixture()
def vault_root(tmp_path: Path) -> Path:
    """一个干净的 vault 落盘目录（不预先创建）。"""
    return tmp_path / "vault"


@pytest.fixture()
def fake_memory_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """把 trae 的记忆目录指到 tmp，避免物化写进真实 ~/.trae-cn。

    SOFTWARE_FINGERPRINTS 是模块级可变字典，用 monkeypatch.setitem 修改，
    用例结束自动还原，不会影响其它测试。
    """
    from server.coding_adapters.fingerprints import SOFTWARE_FINGERPRINTS

    mem = tmp_path / "trae-memory"
    monkeypatch.setitem(SOFTWARE_FINGERPRINTS["trae"], "memory", str(mem))
    return mem


@pytest.fixture()
def git_available() -> None:
    """没装 git 的机器上跳过同步类用例，而不是让它们报错。"""
    from server.vault.git_ops import has_git

    if not has_git():
        pytest.skip("本机未安装 git，跳过同步相关用例")


@pytest.fixture()
def remote_repo(tmp_path: Path, git_available: None) -> Path:
    """本地裸仓库，充当 origin。

    用文件路径而不是 HTTP 地址：同步逻辑与传输协议无关，裸仓库足以覆盖
    fetch/push/三点比较的全部路径，且不依赖网络。
    """
    from server.vault.git_ops import run_git

    bare = tmp_path / "origin.git"
    bare.mkdir(parents=True, exist_ok=True)
    # --bare 才能作为推送目标；不在其中再 init 工作仓库，避免嵌套 .git
    run_git(["init", "--bare", "-b", "main", str(bare)], check=True)
    return bare


def make_clone(remote: Path, dest: Path, *, name: str = "harness") -> Path:
    """从 bare 仓库克隆一份工作副本，并配好提交身份。

    单机测试里要模拟「两台机器」，每台都需要独立的身份与配置，
    否则 commit 会因缺少 user.email 直接失败。
    """
    from server.vault.git_ops import clone_repo, ensure_identity, run_git

    clone_repo(str(remote), dest)
    ensure_identity(dest)
    run_git(["config", "user.name", name], cwd=dest)
    run_git(["config", "user.email", f"{name}@local"], cwd=dest)
    return dest


def seed_commit(repo: Path, files: dict[str, str], *, message: str = "seed") -> str:
    """写入若干文件并提交，返回新的 HEAD。"""
    from server.vault.git_ops import commit_all, head_sha

    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
    commit_all(repo, message)
    return head_sha(repo)
