"""外部贡献模式：请求分支推送、Fork/PR 链接与平台 API。

客户端永远不直接推 main：direct_request 把本地提交推到上游的
`requests/<device_id>` 分支；fork_pr 推到贡献者自己的 Fork 仓库同名分支，
再按平台配置自动建 PR 或给出手动创建链接。令牌只从环境变量读取，不落盘。
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from server.vault import git_ops

MODE_DIRECT = "direct_request"
MODE_FORK = "fork_pr"
MODES = (MODE_DIRECT, MODE_FORK)
MODE_LABELS = {
    MODE_DIRECT: "直接推送请求分支（requests/<设备>）",
    MODE_FORK: "Fork 仓库并提交 PR",
}
REQUEST_PREFIX = "requests/"
REVIEW_BRANCH = "main"


class ContributionError(RuntimeError):
    """贡献配置或平台 API 失败（可读原因，含操作上下文）。"""


def normalize_mode(value: str | None, *, default: str = MODE_DIRECT) -> str:
    """把配置值归一成合法模式；空值用默认。"""
    mode = (value or "").strip()
    if not mode:
        return default
    if mode not in MODES:
        raise ContributionError(
            f"不支持的贡献方式 {mode!r}，可选：{', '.join(MODES)}"
        )
    return mode


def request_branch(device_id: str) -> str:
    """本设备的外部请求分支名。"""
    clean = re.sub(r"[^A-Za-z0-9._-]+", "-", (device_id or "unknown").strip())
    return f"{REQUEST_PREFIX}{clean or 'unknown'}"


def parse_repo_url(url: str) -> dict[str, str]:
    """解析 https / ssh 仓库地址为 host、owner、name。"""
    raw = (url or "").strip().rstrip("/")
    if raw.endswith(".git"):
        raw = raw[:-4]
    m = re.match(r"^(?:https?://|ssh://git@)([^/]+)/(.+)/([^/]+)$", raw)
    if not m:
        m = re.match(r"^git@([^:]+):(.+)/([^/]+)$", raw)
    if not m:
        raise ContributionError(f"无法解析仓库地址：{url!r}（支持 https 或 git@ 形式）")
    host, owner, name = m.group(1), m.group(2), m.group(3)
    return {"host": host.lower(), "owner": owner, "name": name}


def platform_of(url: str) -> str:
    """返回 github / gitee / generic。"""
    try:
        host = parse_repo_url(url)["host"]
    except ContributionError:
        return "generic"
    if "github" in host:
        return "github"
    if "gitee" in host:
        return "gitee"
    return "generic"


def derive_fork_url(upstream_url: str, account: str) -> str:
    """按上游地址与贡献者账号推导 Fork 仓库地址。"""
    info = parse_repo_url(upstream_url)
    user = (account or "").strip().strip("/")
    if not user:
        raise ContributionError("Fork 模式需要填写贡献者账号或直接填写 Fork 仓库地址")
    if upstream_url.strip().lower().startswith("git@"):
        return f"git@{info['host']}:{user}/{info['name']}.git"
    return f"https://{info['host']}/{user}/{info['name']}.git"


def public_url(url: str) -> str:
    """去掉 .git 的网页地址。"""
    raw = (url or "").strip().rstrip("/")
    if raw.startswith("git@") and ":" in raw:
        head, rest = raw.split(":", 1)
        raw = "https://" + head[4:] + "/" + rest
    return raw[:-4] if raw.endswith(".git") else raw


def manual_pr_url(upstream_url: str, fork_url: str, branch: str, *, base: str = REVIEW_BRANCH) -> str:
    """生成手动创建 PR/MR 的 compare 链接。"""
    up = public_url(upstream_url)
    try:
        fork = parse_repo_url(fork_url)
    except ContributionError:
        return f"{up}#{branch}"
    if platform_of(upstream_url) == "gitee":
        return f"{up}/compare/{base}...{fork['owner']}:{branch}"
    return f"{up}/compare/{base}...{fork['owner']}:{branch}?expand=1"


def token_env_names(url: str) -> tuple[str, ...]:
    """平台令牌环境变量名。"""
    platform = platform_of(url)
    if platform == "github":
        return ("GITHUB_TOKEN", "GH_TOKEN")
    if platform == "gitee":
        return ("GITEE_TOKEN", "GITEE_ACCESS_TOKEN")
    return ("VAULT_FORGE_TOKEN",)


def _api_base(url: str) -> tuple[str, dict[str, str]]:
    info = parse_repo_url(url)
    if platform_of(url) == "github":
        return "https://api.github.com", info
    if platform_of(url) == "gitee":
        return "https://gitee.com/api/v5", info
    raise ContributionError(f"平台不支持自动 PR API：{info['host']}（可手动创建 PR）")


def get_platform_token(url: str) -> str:
    """从环境变量读取令牌；没有则返回空串。"""
    for name in token_env_names(url):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def _request_json(method: str, endpoint: str, *, token: str, payload: dict | None = None,
                  platform: str) -> Any:
    headers = {"Accept": "application/json", "User-Agent": "TeamHarness-Vault"}
    data = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if payload is not None:
        body = dict(payload)
        if platform == "gitee":
            body.setdefault("access_token", token)
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(endpoint, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise ContributionError(f"{method} {endpoint} 失败（HTTP {exc.code}）：{detail}") from None
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ContributionError(f"{method} {endpoint} 网络失败：{exc}") from None
    return json.loads(raw) if raw else {}


def _pr_url_for_existing(upstream_url: str, fork_url: str, branch: str,
                         contributor: str, head_owner: str) -> str:
    platform = platform_of(upstream_url)
    up = public_url(upstream_url)
    if platform == "github":
        return f"{up}/compare/{REVIEW_BRANCH}...{head_owner or contributor}:{branch}?expand=1"
    return manual_pr_url(upstream_url, fork_url, branch)


def create_pull_request(
    upstream_url: str,
    fork_url: str,
    branch: str,
    *,
    contributor: str = "",
    title: str = "",
    body: str = "",
) -> dict[str, Any]:
    """为 Fork 分支创建 PR；无令牌或失败时返回手动链接与原因（不抛异常）。"""
    manual = manual_pr_url(upstream_url, fork_url, branch)
    platform = platform_of(upstream_url)
    token = get_platform_token(upstream_url)
    if not token:
        return {
            "created": False,
            "manual_url": manual,
            "reason": f"未配置平台令牌（{'/'.join(token_env_names(upstream_url))}），请手动创建 PR",
        }
    try:
        base, info = _api_base(upstream_url)
        fork_owner = parse_repo_url(fork_url)["owner"]
        head = f"{fork_owner}:{branch}" if platform == "github" else branch
        endpoint = f"{base}/repos/{info['owner']}/{info['name']}/pulls"
        payload = {
            "title": title or f"vault: 来自 {contributor or fork_owner} 的同步请求 ({branch})",
            "head": head,
            "base": REVIEW_BRANCH,
            "body": body or f"来源设备分支：{branch}\n贡献者：{contributor or fork_owner}",
        }
        if platform == "gitee":
            payload["head"] = branch
            payload["fork_owner"] = fork_owner
        created = _request_json("POST", endpoint, token=token, payload=payload, platform=platform)
        return {
            "created": True,
            "number": created.get("number", ""),
            "url": created.get("html_url") or created.get("url") or manual,
            "manual_url": manual,
        }
    except (ContributionError, ValueError) as exc:
        return {"created": False, "manual_url": manual, "reason": str(exc)}


def list_open_pull_requests(upstream_url: str) -> list[dict[str, Any]]:
    """列出开放 PR（需要平台令牌；无令牌返回空列表并在结果外说明）。"""
    token = get_platform_token(upstream_url)
    if not token:
        return []
    platform = platform_of(upstream_url)
    base, info = _api_base(upstream_url)
    endpoint = f"{base}/repos/{info['owner']}/{info['name']}/pulls"
    if platform == "github":
        endpoint += "?state=open&per_page=100"
    else:
        endpoint += f"?state=open&per_page=100&access_token={token}"
    data = _request_json("GET", endpoint, token=token, platform=platform)
    if not isinstance(data, list):
        raise ContributionError("PR 列表响应不是数组")
    return data


def ensure_fork_remote(root: Path | str, fork_url: str, *, remote: str = "fork") -> bool:
    """把 Fork 地址配置为仓库远端（幂等）。"""
    return git_ops.set_remote(root, remote, fork_url)


def resolve_push_target(
    root: Path | str,
    profile: Any,
    *,
    remote: str = "origin",
    contribution_mode: str = "",
    fork_url: str = "",
    contributor_account: str = "",
    push_remote: str = "",
    push_branch: str = "",
) -> dict[str, Any]:
    """按 profile / 显式参数计算推送目标；Fork 模式会先把 fork 远端配好。"""
    extras = getattr(profile, "extras", {}) or {}
    mode = normalize_mode(str(contribution_mode or extras.get("contribution_mode") or ""))
    upstream = str(getattr(profile, "vault_url", "") or "") or git_ops.remote_url(root, remote=remote)
    req_branch = request_branch(str(getattr(profile, "device_id", "") or ""))
    target_remote = push_remote or remote
    target_branch = push_branch or req_branch
    contributor = contributor_account or str(extras.get("contributor_account") or "")
    fork_resolved = ""
    if mode == MODE_FORK and not push_remote:
        fork_resolved = fork_url or str(extras.get("fork_url") or "") or derive_fork_url(upstream, contributor)
        if not ensure_fork_remote(root, fork_resolved, remote="fork"):
            raise ContributionError(f"配置 Fork 远端失败：{fork_resolved}")
        target_remote = "fork"
    return {
        "mode": mode,
        "device_id": str(getattr(profile, "device_id", "") or ""),
        "upstream_url": upstream,
        "request_branch": target_branch,
        "push_remote": target_remote,
        "fork_url": fork_resolved,
        "contributor": contributor,
    }


__all__ = [
    "ContributionError",
    "resolve_push_target",
    "MODE_DIRECT",
    "MODE_FORK",
    "MODES",
    "MODE_LABELS",
    "REQUEST_PREFIX",
    "create_pull_request",
    "derive_fork_url",
    "ensure_fork_remote",
    "get_platform_token",
    "list_open_pull_requests",
    "manual_pr_url",
    "normalize_mode",
    "parse_repo_url",
    "platform_of",
    "public_url",
    "request_branch",
    "token_env_names",
]