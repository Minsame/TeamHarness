"""路径与账号目录命名规则的测试。

重点覆盖「两个不同账号不许折叠到同一个目录」这条：一旦合并，
两个账号的 device_id 与上下文会互相覆盖，且很难察觉。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from server.vault import paths


def test_app_home_honours_env_override(app_home: Path) -> None:
    """HARNESS_HOME 必须整体覆盖平台默认路径。"""
    assert paths.app_home() == app_home


def test_profile_dir_under_override(app_home: Path) -> None:
    """账号目录落在机关目录的 profiles 下。"""
    target = paths.profile_dir("alice")
    assert target.parent == app_home / "profiles"
    assert target.name.startswith("alice")


def test_slug_keeps_simple_account() -> None:
    """纯字母账号名原样作为目录名（可读性优先）。"""
    assert paths.account_slug("alice") == "alice"


def test_slug_supports_chinese() -> None:
    """中文账号名允许原样保留，NTFS / git 都能处理。"""
    assert paths.account_slug("张三") == "张三"


def test_slug_disambiguates_collisions() -> None:
    """`a/b` 与 `a-b` 折叠结果相同，必须靠哈希后缀区分开。"""
    first = paths.account_slug("a/b")
    second = paths.account_slug("a-b")
    assert first != second
    # 两个都必须落在 profiles 下且可当目录名使用
    assert "/" not in first and "\\" not in first


def test_slug_is_stable() -> None:
    """同一账号多次调用结果一致（否则每次 bootstrap 会换目录）。"""
    assert paths.account_slug("Alice") == paths.account_slug("Alice")


def test_slug_rejects_empty() -> None:
    """空账号必须报错，不能静默生成 default 目录。"""
    with pytest.raises(ValueError):
        paths.account_slug("   ")


def test_slug_truncates_long_name() -> None:
    """超长账号名要截断并保留哈希，避免路径段过长。"""
    slug = paths.account_slug("x" * 100)
    assert len(slug) <= paths._MAX_SLUG_LEN
