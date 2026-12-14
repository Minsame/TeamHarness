"""本机机关目录与账号目录命名规则。

为什么要把机关目录和 vault 仓库分开：vault 是会被 clone / push 的，
机关目录里存的是「这台机器用哪个账号、device_id 是多少、凭据放哪」，
这些东西一旦进了仓库，换机就会把上一台机器的身份带过来。

路径规则（按操作系统）：
- Windows：%APPDATA%\\harness
- macOS：~/Library/Application Support/harness
- Linux：$XDG_CONFIG_HOME/harness（缺省 ~/.config/harness）
- 任意平台可用环境变量 HARNESS_HOME 整体覆盖（测试与便携模式都靠它）
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path

# 机关目录名：与 pyproject 的项目名保持一致的短名，避免和用户目录里的其它工具撞名
APP_DIRNAME = "harness"

# 环境变量覆盖开关（测试必须用它做隔离，否则会写进真实 %APPDATA%）
ENV_APP_HOME = "HARNESS_HOME"

# 账号名允许的字符：字母、数字、下划线、连字符、点、以及中文
# 其余字符一律折叠成连字符，防止出现路径分隔符或 Shell 元字符
_SAFE_CHARS = re.compile(r"[^0-9A-Za-z\u4e00-\u9fff_.\-]+")

# 折叠后目录名的长度上限（NTFS 单段上限 255，留出哈希后缀与父路径余量）
_MAX_SLUG_LEN = 40


def app_home() -> Path:
    """返回本机机关目录（不保证存在，调用方按需 mkdir）。"""
    override = os.environ.get(ENV_APP_HOME, "").strip()
    if override:
        return Path(override).expanduser()

    if os.name == "nt":
        # APPDATA 在极少数无配置环境下为空，回落到用户目录下的固定位置
        base = os.environ.get("APPDATA", "").strip()
        if base:
            return Path(base) / APP_DIRNAME
        return Path.home() / "AppData" / "Roaming" / APP_DIRNAME

    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_DIRNAME

    base = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if base:
        return Path(base) / APP_DIRNAME
    return Path.home() / ".config" / APP_DIRNAME


def profiles_root() -> Path:
    """所有账号 profile 的父目录。"""
    return app_home() / "profiles"


def profile_dir(account: str) -> Path:
    """账号对应的 profile 目录。

    换账号 = 换这个目录，因此不同账号的 device_id、本地路径、上下文快照互不可见。
    """
    return profiles_root() / account_slug(account)


def active_pointer() -> Path:
    """记录「当前激活账号」的指针文件。

    用纯文本单行存原始账号名（而不是 slug），这样 `status` 能原样显示用户输入。
    """
    return app_home() / "active-account"


def account_slug(account: str) -> str:
    """账号名 → 目录名。

    规则：
    1. 去掉首尾空白，空名直接报错（静默生成 default 目录会让两个账号合流）。
    2. 非法字符折叠成连字符，避免 `../`、`:`、空格这类会破坏路径的输入。
    3. 若折叠改变了原名（例如 `a/b`、`Alice`），追加原始名的短哈希，
       **防止 `a/b` 与 `a-b` 折叠到同一目录**——这种合并会直接串数据。
    """
    raw = (account or "").strip()
    if not raw:
        raise ValueError("账号名不能为空")

    folded = _SAFE_CHARS.sub("-", raw).strip("-. ").lower()
    if not folded:
        # 全是被折叠的字符（如全是符号），退化为哈希，保证仍能落盘
        folded = "account"

    changed = folded != raw.lower()
    if changed:
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:6]
        folded = f"{folded}-{digest}"

    if len(folded) > _MAX_SLUG_LEN:
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:6]
        folded = f"{folded[:_MAX_SLUG_LEN - 7]}-{digest}"

    return folded


__all__ = [
    "APP_DIRNAME",
    "ENV_APP_HOME",
    "account_slug",
    "active_pointer",
    "app_home",
    "profile_dir",
    "profiles_root",
]
