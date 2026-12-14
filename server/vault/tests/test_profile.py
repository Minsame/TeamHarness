"""profile 读写与 device_id 稳定性的测试。

关键不变量：同一账号重复 bootstrap **不得**更换 device_id。
换了之后，会话分片会按新设备名重新开头，历史会话会被当成另一台机器。
"""

from __future__ import annotations

from pathlib import Path

from server.vault.profile import (
    PROFILE_FILENAME,
    ensure_profile,
    get_active_account,
    list_profiles,
    load_profile,
    new_device_id,
    profile_path,
    set_active_account,
)


def test_new_device_id_length() -> None:
    """device_id 长度固定，便于文件名可预测。"""
    value = new_device_id()
    assert len(value) == 10
    assert value.isalnum()


def test_ensure_profile_creates_file(app_home: Path) -> None:
    """首次 ensure 应落盘 profile.yaml 且带上 account / device_id。"""
    profile = ensure_profile("alice")
    path = profile_path("alice")
    assert path == app_home / "profiles" / path.parent.name / PROFILE_FILENAME
    assert path.is_file()
    assert profile.account == "alice"
    assert profile.device_id


def test_ensure_profile_keeps_device_id(app_home: Path) -> None:
    """重复调用必须复用同一个 device_id。"""
    first = ensure_profile("alice")
    second = ensure_profile("alice")
    assert first.device_id == second.device_id


def test_ensure_profile_explicit_device_id(app_home: Path) -> None:
    """迁移场景允许显式指定 device_id。"""
    profile = ensure_profile("alice", device_id="deadbeef01")
    assert profile.device_id == "deadbeef01"


def test_ensure_profile_records_vault_url(app_home: Path) -> None:
    """远端地址与本地路径要写进 profile，供后续 sync 直接复用。"""
    profile = ensure_profile(
        "alice",
        vault_url="git@example.com:alice/vault.git",
        local_root="/tmp/vault",
    )
    reloaded = load_profile("alice")
    assert reloaded is not None
    assert reloaded.vault_url == "git@example.com:alice/vault.git"
    assert reloaded.local_root == "/tmp/vault"
    assert reloaded.device_id == profile.device_id


def test_empty_vault_url_does_not_clear(app_home: Path) -> None:
    """空参数不应覆盖已有值（bootstrap 不带 URL 是常态）。"""
    ensure_profile("alice", vault_url="git@example.com:a/b.git")
    ensure_profile("alice")
    reloaded = load_profile("alice")
    assert reloaded is not None
    assert reloaded.vault_url == "git@example.com:a/b.git"


def test_active_account_roundtrip(app_home: Path) -> None:
    """激活指针存原始账号名，读回来要原样（不是 slug）。"""
    ensure_profile("张三")
    set_active_account("张三")
    assert get_active_account() == "张三"


def test_active_account_missing(app_home: Path) -> None:
    """没有指针时返回 None，不抛异常。"""
    assert get_active_account() is None


def test_list_profiles_sorted(app_home: Path) -> None:
    """列出多个账号时按账号名排序，保证 CLI 输出稳定。"""
    ensure_profile("bob")
    ensure_profile("alice")
    accounts = [p.account for p in list_profiles()]
    assert accounts == ["alice", "bob"]


def test_list_profiles_empty(app_home: Path) -> None:
    """机关目录还不存在时返回空列表。"""
    assert list_profiles() == []


def test_load_profile_missing(app_home: Path) -> None:
    """没有 profile 时返回 None。"""
    assert load_profile("nobody") is None
