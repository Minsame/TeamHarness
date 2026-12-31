"""服务端夜间请求审查：把外部 requests 分支/开放 PR 合并进 main 或驳回。

服务端是唯一合并方：只接受以 main 为基线、不改敏感路径、不与 main 新改动
重叠的请求；每次审查（包括拒绝与跳过）都写入 distilled/requests/ 审计文件。
合并提交带 Source-* 尾注记录来源；服务端不改写请求内容。
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from server.vault import changes, contribution, git_ops

AUDIT_DIR = Path("distilled") / "requests"
POLICY_AUTO = "auto"
POLICY_MANUAL = "manual"
REVIEW_POLICIES = (POLICY_AUTO, POLICY_MANUAL)
FORBIDDEN_PARTS = {"secret", "secrets", "credentials", "credential", "id_rsa", "id_ed25519"}
FORBIDDEN_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore")


@dataclass
class RequestCandidate:
    """一个待审请求：来自远端请求分支或开放 PR。"""

    kind: str
    branch: str
    sha: str = ""
    ref: str = ""
    source: dict[str, Any] = field(default_factory=dict)


@dataclass
class ReviewOutcome:
    """单个请求的审查结论。"""

    kind: str
    branch: str
    sha: str
    source: dict[str, Any]
    status: str  # merged / rejected / skipped
    reason: str = ""
    merge_commit: str = ""
    base_sha: str = ""
    changed_paths: list[str] = field(default_factory=list)
    review: dict[str, Any] = field(default_factory=dict)


def is_forbidden_path(path: str) -> bool:
    """判断请求是否触碰不允许由外部贡献的路径。"""
    rel = path.replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    rel = rel.lstrip("/")
    parts = [p.lower() for p in rel.split("/") if p]
    if not parts:
        return True
    if "distilled" in parts:
        return True
    name = parts[-1]
    if name in FORBIDDEN_PARTS or name.startswith(".env"):
        return True
    if any(part in FORBIDDEN_PARTS for part in parts):
        return True
    return name.endswith(FORBIDDEN_SUFFIXES)


def _git(root: Path, *args: str) -> str:
    done = git_ops.run_git(list(args), cwd=root)
    return done.stdout.strip() if done.returncode == 0 else ""


def _git_ok(root: Path, *args: str) -> bool:
    return git_ops.run_git(list(args), cwd=root).returncode == 0


def _changed_paths(root: Path, base: str, sha: str) -> list[str]:
    out = _git(root, "diff", "--name-only", base, sha)
    return [line.strip() for line in out.splitlines() if line.strip()]


def _author(root: Path, sha: str) -> str:
    return _git(root, "log", "-1", "--format=%an <%ae>", sha)


def _branch_candidates(root: Path, remote: str) -> list[RequestCandidate]:
    out = _git(root, "for-each-ref", "--format=%(refname)|%(objectname)",
               f"refs/remotes/{remote}/requests/")
    prefix = f"refs/remotes/{remote}/"
    candidates: list[RequestCandidate] = []
    for line in out.splitlines():
        if "|" not in line:
            continue
        ref, sha = line.split("|", 1)
        branch = ref[len(prefix):] if ref.startswith(prefix) else ref
        device = branch[len(contribution.REQUEST_PREFIX):] if branch.startswith(contribution.REQUEST_PREFIX) else ""
        candidates.append(RequestCandidate(
            kind="branch", branch=branch, sha=sha.strip(), ref=ref,
            source={"remote": remote, "device_id": device, "request_branch": branch},
        ))
    return candidates


def _head_ref_and_owner(pr: dict[str, Any]) -> tuple[str, str, str]:
    head = pr.get("head")
    sha = ""
    if isinstance(head, dict):
        ref = str(head.get("ref") or "")
        sha = str(head.get("sha") or "")
        repo = head.get("repo") if isinstance(head.get("repo"), dict) else {}
        owner = str(repo.get("full_name") or "").split("/")[0]
        if not owner:
            label = str(head.get("label") or "")
            owner = label.split(":")[0] if ":" in label else ""
    else:
        ref = str(head or "")
        owner = ""
    if not ref:
        ref = str(pr.get("source_branch") or "")
    if not owner:
        owner = str(pr.get("user", {}).get("login", "")) if isinstance(pr.get("user"), dict) else ""
    return ref, owner, sha


def _pr_candidates(root: Path, upstream_url: str, remote: str) -> tuple[list[RequestCandidate], str]:
    try:
        prs = contribution.list_open_pull_requests(upstream_url)
    except contribution.ContributionError as exc:
        return [], str(exc)
    candidates: list[RequestCandidate] = []
    for pr in prs:
        if not isinstance(pr, dict):
            continue
        number = pr.get("number") or pr.get("id") or ""
        if not number:
            continue
        ref, owner, sha = _head_ref_and_owner(pr)
        fetch_ok = _git_ok(root, "fetch", remote, f"refs/pull/{number}/head:refs/request-review/pr-{number}")
        ref_name = f"refs/request-review/pr-{number}"
        if not fetch_ok and sha:
            fetch_ok = _git_ok(root, "fetch", remote, sha)
            ref_name = sha
        fetched_sha = _git(root, "rev-parse", f"{ref_name}^{{commit}}") if fetch_ok else ""
        if not fetched_sha and ref:
            fetched_sha = _git(root, "rev-parse", f"refs/remotes/{remote}/{ref}^{{commit}}")
        sha = fetched_sha or sha
        user = pr.get("user") if isinstance(pr.get("user"), dict) else {}
        candidates.append(RequestCandidate(
            kind="pr", branch=ref or f"pr-{number}", sha=sha, ref=ref_name,
            source={
                "pr_number": number,
                "url": pr.get("html_url") or pr.get("url") or "",
                "title": pr.get("title") or "",
                "author": user.get("login") or "",
                "fork_owner": owner,
                "head_ref": ref,
                "fetched": bool(fetched_sha),
            },
        ))
    return candidates, ""


def _merge_message(candidate: RequestCandidate, sha: str, author: str) -> str:
    src = candidate.source
    lines = [
        f"merge vault request: {candidate.branch}",
        "",
        f"Source-Kind: {candidate.kind}",
        f"Source-Device: {src.get('device_id') or src.get('author') or 'unknown'}",
        f"Source-Author: {author or 'unknown'}",
        f"Source-Request: {candidate.branch}",
        f"Source-Commit: {sha}",
        "Server-Modified: no",
    ]
    if candidate.kind == "pr":
        lines[4] = f"Source-Request: PR #{src.get('pr_number')} ({src.get('url') or ''})"
    return "\n".join(lines)


def _validate_candidate(
    root: Path, candidate: RequestCandidate, main_sha: str
) -> tuple[ReviewOutcome, bool]:
    """校验候选提交的通用规则（祖先/禁改路径/与 main 改动重叠）。"""
    outcome = ReviewOutcome(
        kind=candidate.kind, branch=candidate.branch, sha=candidate.sha,
        source=dict(candidate.source), status="rejected",
    )
    sha = candidate.sha
    if not sha:
        outcome.reason = "missing_commit"
        return outcome, False
    if _git_ok(root, "merge-base", "--is-ancestor", sha, main_sha):
        outcome.status = "skipped"
        outcome.reason = "already_merged"
        return outcome, False
    base = _git(root, "merge-base", main_sha, sha)
    if not base:
        outcome.reason = "unrelated_history"
        return outcome, False
    outcome.base_sha = base
    changed = _changed_paths(root, base, sha)
    outcome.changed_paths = changed
    forbidden = [p for p in changed if is_forbidden_path(p)]
    if forbidden:
        outcome.reason = "forbidden_paths: " + ", ".join(forbidden[:5])
        return outcome, False
    main_changed = set(_changed_paths(root, base, main_sha))
    overlap = sorted(main_changed.intersection(changed))
    if overlap:
        outcome.reason = "stale_conflict: " + ", ".join(overlap[:5])
        return outcome, False
    missing_records = changes.missing_in_commit(root, base, sha, changed)
    if missing_records:
        outcome.reason = "missing_change_record: " + ", ".join(missing_records[:5])
        return outcome, False
    return outcome, True


def _review_one(root: Path, candidate: RequestCandidate, main_sha: str) -> ReviewOutcome:
    outcome, ready = _validate_candidate(root, candidate, main_sha)
    if not ready:
        return outcome
    sha = candidate.sha
    author = _author(root, sha)
    message = _merge_message(candidate, sha, author)
    if not _git_ok(root, "merge", "--no-ff", "--no-edit", "-m", message, sha):
        _git_ok(root, "merge", "--abort")
        outcome.reason = "merge_failed"
        return outcome
    outcome.status = "merged"
    outcome.merge_commit = _git(root, "rev-parse", "HEAD")
    return outcome


def review_policy(root: Path | str) -> str:
    """读取金库审查策略：默认 manual（严格 PR，不自动合并裸请求分支）。"""
    path = Path(root) / ".teamharness" / "vault.yaml"
    if not path.is_file():
        return POLICY_MANUAL
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return POLICY_MANUAL
    sync_section = data.get("sync") if isinstance(data, dict) else None
    value = str((sync_section or {}).get("review_policy") or POLICY_MANUAL).strip()
    return value if value in REVIEW_POLICIES else POLICY_MANUAL


def review_required_approvals(root: Path | str) -> int:
    """读取严格 PR 模式的最少审批人数，缺省/非法时按 1。"""
    path = Path(root) / ".teamharness" / "vault.yaml"
    if not path.is_file():
        return 1
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return 1
    sync_section = data.get("sync") if isinstance(data, dict) else None
    raw = (sync_section or {}).get("required_approvals", 1)
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 1


def _local_follow_platform_merge(root: Path, remote: str) -> tuple[bool, str, str]:
    """平台合并 PR 后把本机 main 快进到远端最新提交。"""
    errors: list[str] = []
    if not git_ops.fetch(root, remote=remote, error_out=errors):
        return False, "", errors[-1] if errors else "fetch 失败"
    remote_sha = _git(root, "rev-parse", f"refs/remotes/{remote}/{contribution.REVIEW_BRANCH}")
    if not remote_sha:
        return False, "", f"远端缺少 {contribution.REVIEW_BRANCH}"
    if git_ops.is_dirty(root):
        return False, remote_sha, "工作区不干净，未本地快进"
    if not git_ops.reset_hard_to(root, remote_sha):
        return False, remote_sha, "本地快进 reset 失败"
    return True, remote_sha, ""


def _strict_pr_outcome(
    root: Path, candidate: RequestCandidate, upstream_url: str,
    required_approvals: int, remote: str,
) -> ReviewOutcome:
    """manual/严格 PR：只有平台审批通过的开 PR 才经平台 API 合并。"""
    outcome = ReviewOutcome(
        kind=candidate.kind, branch=candidate.branch, sha=candidate.sha,
        source=dict(candidate.source), status="skipped", reason="manual_review_required",
    )
    if candidate.kind != "pr":
        return outcome
    number = candidate.source.get("pr_number")
    if not number:
        outcome.reason = "manual_review_required: missing_pr_number"
        return outcome
    try:
        review = contribution.pull_request_review_status(
            upstream_url, number, required_approvals=required_approvals
        )
    except contribution.ContributionError as exc:
        outcome.reason = f"review_api_unavailable: {exc}"
        return outcome
    outcome.review = review
    if not review.get("approved"):
        outcome.reason = f"approval_pending: {review.get('reason', 'not_approved')}"
        return outcome
    main_sha = _git(root, "rev-parse", "HEAD")
    validated, ready = _validate_candidate(root, candidate, main_sha)
    validated.review = review
    if not ready:
        return validated
    title = f"merge vault request: {candidate.branch}"
    desc = (
        f"来源 PR #{number}\n来源分支：{candidate.branch}\n"
        f"审批通过：{review.get('approved_count')}/{review.get('required')}\nServer-Modified: no"
    )
    try:
        merged = contribution.merge_pull_request(
            upstream_url, number, title=title, description=desc
        )
    except contribution.ContributionError as exc:
        outcome.status = "rejected"
        outcome.reason = f"platform_merge_failed: {exc}"
        return outcome
    if not merged.get("merged", True):
        outcome.status = "rejected"
        outcome.reason = "platform_merge_not_completed"
        return outcome
    ok, remote_sha, sync_err = _local_follow_platform_merge(root, remote)
    outcome.status = "merged"
    outcome.merge_commit = str(merged.get("sha") or remote_sha or "")
    outcome.reason = "approved_pr_merged" if ok else f"approved_pr_merged; local_sync_failed: {sync_err}"
    outcome.changed_paths = validated.changed_paths
    outcome.base_sha = validated.base_sha
    return outcome


def _write_client_receipts(root: Path, report: dict[str, Any]) -> None:
    """把审查结论按来源设备写到服务端本地回执目录，便于人工与后续拉取。"""
    receipts = Path(root) / AUDIT_DIR / "client"
    receipts.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for item in report.get("outcomes") or []:
        source = item.get("source") or {}
        device = str(source.get("device_id") or source.get("author") or "unknown")
        safe = re.sub(r"[^A-Za-z0-9._-]+", "-", device) or "unknown"
        lines = [
            f"# 请求审查回执（{safe}）",
            "",
            f"- 时间：{stamp}",
            f"- 策略：{report.get('policy', '')}",
            f"- 分支：{item.get('branch', '')}",
            f"- 状态：{item.get('status', '')}",
            f"- 原因：{item.get('reason', '') or '（无）'}",
            f"- 合并提交：{item.get('merge_commit', '') or '（无）'}",
        ]
        (receipts / f"{safe}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_audit(root: Path, report: dict[str, Any]) -> None:
    from server.vault.sync import _ensure_local_exclude

    _ensure_local_exclude(root)
    target_dir = root / AUDIT_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    (target_dir / "last.json").write_text(payload, encoding="utf-8")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    history = target_dir / "history"
    history.mkdir(exist_ok=True)
    (history / f"{stamp}.json").write_text(payload, encoding="utf-8")


def review_requests(
    root: Path | str,
    *,
    remote: str = "origin",
    upstream_url: str = "",
    write_audit: bool = True,
    policy: str = "",
    required_approvals: int = 0,
) -> dict[str, Any]:
    """审查并合并全部外部请求，返回可写入 service detail 的报告。

    policy=manual（默认）：裸请求分支不合并；开放 PR 读取平台审批状态，
    审批通过且路径/冲突校验通过后调用平台 PR 合并 API；
    policy=auto：基座阶段显式开启的自动规则合并（本地 merge）。
    """
    base = Path(root)
    active_policy = policy.strip() if policy.strip() in REVIEW_POLICIES else review_policy(base)
    active_required = required_approvals if required_approvals > 0 else review_required_approvals(base)
    report: dict[str, Any] = {
        "ok": False, "merged": 0, "rejected": 0, "skipped": 0, "policy": active_policy,
        "required_approvals": active_required, "outcomes": [], "pr_api_error": "", "message": "",
    }
    if not git_ops.is_repo(base):
        report["message"] = "不是 git 仓库"
        return report
    from server.vault.sync import _ensure_local_exclude

    _ensure_local_exclude(base)
    if git_ops.is_dirty(base):
        report["message"] = "工作区不干净，已跳过请求审查"
        return report
    if git_ops.has_remote(base, remote=remote):
        errors: list[str] = []
        git_ops.fetch(base, remote=remote, error_out=errors)
    url = upstream_url or git_ops.remote_url(base, remote=remote)
    branch_cands = _branch_candidates(base, remote)
    pr_cands, pr_err = _pr_candidates(base, url, remote)
    if active_policy == POLICY_MANUAL and contribution.platform_of(url) in ("github", "gitee"):
        if not contribution.get_platform_token(url):
            names = "/".join(contribution.token_env_names(url))
            pr_err = pr_err or f"missing_platform_token: 未配置 {names}，无法读取平台 PR 审批状态"
    report["pr_api_error"] = pr_err
    outcomes: list[ReviewOutcome] = []
    seen: set[str] = set()
    for cand in [*branch_cands, *pr_cands]:
        if cand.sha and cand.sha in seen:
            outcomes.append(ReviewOutcome(
                kind=cand.kind, branch=cand.branch, sha=cand.sha, source=dict(cand.source),
                status="skipped", reason="duplicate_candidate",
            ))
            continue
        if active_policy == POLICY_MANUAL:
            outcome = _strict_pr_outcome(base, cand, url, active_required, remote)
        else:
            main_sha = _git(base, "rev-parse", "HEAD")
            outcome = _review_one(base, cand, main_sha)
        if outcome.status == "merged":
            seen.add(cand.sha)
        outcomes.append(outcome)
    report["outcomes"] = [asdict(item) for item in outcomes]
    report["merged"] = sum(1 for o in outcomes if o.status == "merged")
    report["rejected"] = sum(1 for o in outcomes if o.status == "rejected")
    report["skipped"] = sum(1 for o in outcomes if o.status == "skipped")
    report["ok"] = report["rejected"] == 0
    report["message"] = (
        f"请求审查完成：合并 {report['merged']}，拒绝 {report['rejected']}，跳过 {report['skipped']}"
    )
    if write_audit:
        report["audit_path"] = str(base / AUDIT_DIR / "last.json")
        _write_audit(base, report)
        _write_client_receipts(base, report)
    return report


__all__ = [
    "AUDIT_DIR",
    "POLICY_AUTO",
    "POLICY_MANUAL",
    "REVIEW_POLICIES",
    "review_policy",
    "review_required_approvals",
    "FORBIDDEN_PARTS",
    "FORBIDDEN_SUFFIXES",
    "RequestCandidate",
    "ReviewOutcome",
    "is_forbidden_path",
    "review_requests",
]