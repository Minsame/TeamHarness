"""外部贡献模式、Fork/PR 与夜间请求审查测试。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from server.vault import contribution, desktop, git_ops, request_review, service
from server.vault.cli import main
from server.vault.profile import load_profile
from server.vault.tests.conftest import make_clone, seed_commit

requires_git = pytest.mark.skipif(not shutil.which("git"), reason="需要本机安装 git")


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return path


def _seed_origin(remote: Path, tmp_path: Path, files: dict[str, str]) -> Path:
    seed = make_clone(remote, tmp_path / "seed", name="seed")
    seed_commit(seed, files, message="init")
    assert git_ops.push(seed, branch="main", set_upstream=True)
    return seed


def _push_request(repo: Path, branch: str, files: dict[str, str]) -> str:
    seed_commit(repo, files)
    assert git_ops.push(repo, branch="main", target_branch=branch)
    return git_ops.head_sha(repo)


def test_contribution_helpers_and_modes() -> None:
    assert contribution.normalize_mode("") == contribution.MODE_DIRECT
    assert contribution.normalize_mode("fork_pr") == contribution.MODE_FORK
    with pytest.raises(contribution.ContributionError):
        contribution.normalize_mode("direct")
    assert contribution.request_branch("dev-a") == "requests/dev-a"
    assert contribution.request_branch("a/b") == "requests/a-b"
    assert contribution.parse_repo_url("git@gitee.com:owner/repo.git") == {
        "host": "gitee.com", "owner": "owner", "name": "repo"
    }
    assert contribution.derive_fork_url(
        "git@gitee.com:owner/repo.git", "friend"
    ) == "git@gitee.com:friend/repo.git"
    assert contribution.derive_fork_url(
        "https://github.com/owner/repo.git", "friend"
    ) == "https://github.com/friend/repo.git"
    url = contribution.manual_pr_url(
        "https://github.com/owner/repo.git", "https://github.com/friend/repo.git", "requests/dev"
    )
    assert "github.com/owner/repo/compare/main...friend:requests/dev" in url
    assert "expand=1" in url


def test_create_pull_request_without_token_and_with_mock(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "GITEE_TOKEN", "GITEE_ACCESS_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    res = contribution.create_pull_request(
        "https://github.com/owner/repo.git", "https://github.com/friend/repo.git",
        "requests/dev", contributor="friend",
    )
    assert res["created"] is False
    assert "GITHUB_TOKEN" in res["reason"]
    assert "manual_url" in res and "compare/main...friend:requests/dev" in res["manual_url"]

    captured: dict[str, object] = {}

    def fake_request(method, endpoint, *, token, payload=None, platform):  # noqa: ANN001
        captured.update(method=method, endpoint=endpoint, token=token, payload=payload, platform=platform)
        return {"number": 7, "html_url": "https://github.com/owner/repo/pull/7"}

    monkeypatch.setenv("GITHUB_TOKEN", "secret-token")
    monkeypatch.setattr(contribution, "_request_json", fake_request)
    created = contribution.create_pull_request(
        "https://github.com/owner/repo.git", "https://github.com/friend/repo.git",
        "requests/dev", contributor="friend",
    )
    assert created["created"] is True and created["number"] == 7
    body = captured["payload"]
    assert isinstance(body, dict)
    assert body["head"] == "friend:requests/dev" and body["base"] == "main"
    assert captured["token"] == "secret-token"


@requires_git
def test_service_run_sync_pushes_request_branch_not_main(
    remote_repo: Path, tmp_path: Path, app_home: Path
) -> None:
    machine_a = make_clone(remote_repo, tmp_path / "machine-a", name="dev-a")
    seed_commit(machine_a, {"harness/rules/R001.md": "---\ntitle: 初始\n---\n初始规则\n"}, message="init")
    assert git_ops.push(machine_a, set_upstream=True)
    assert main(["login", "alice", "--local-root", str(machine_a)]) == 0
    _write(machine_a / "harness" / "rules" / "R002.md", "---\ntitle: 新规则\n---\n正文\n")
    main_before = git_ops.rev_parse(remote_repo, "refs/heads/main")

    first = service.run_sync("alice")
    assert first.ok is True
    branch = first.detail["contribution"]["request_branch"]
    assert branch == contribution.request_branch(load_profile("alice").device_id)
    assert git_ops.rev_parse(remote_repo, "refs/heads/main") == main_before
    assert git_ops.rev_parse(remote_repo, f"refs/heads/{branch}") == git_ops.head_sha(machine_a)
    assert first.detail["contribution"]["mode"] == contribution.MODE_DIRECT
    pr = first.detail["contribution"]["pull_request"]
    assert pr["created"] is False and pr["manual_url"].endswith(f"#{branch}")
    assert "PR 未自动创建" in first.message

    again = service.run_sync("alice")
    assert again.ok is True and again.detail["sync"]["pushed"] is False


@requires_git
def test_fork_mode_pushes_to_fork_and_returns_manual_pr(
    remote_repo: Path, tmp_path: Path, app_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed = _seed_origin(remote_repo, tmp_path, {"README.md": "v1\n"})
    machine = make_clone(remote_repo, tmp_path / "machine", name="friend")
    assert main(["login", "friend", "--local-root", str(machine)]) == 0
    fork = tmp_path / "fork.git"
    git_ops.run_git(["init", "--bare", "-b", "main", str(fork)], check=True)
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "GITEE_TOKEN", "GITEE_ACCESS_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    _write(machine / "harness" / "rules" / "F001.md", "fork rule\n")

    result = service.run_sync(
        "friend", contribution_mode=contribution.MODE_FORK,
        fork_url=str(fork), contributor_account="friend",
    )
    assert result.ok is True
    assert result.detail["contribution"]["mode"] == contribution.MODE_FORK
    branch = result.detail["contribution"]["request_branch"]
    assert git_ops.rev_parse(fork, f"refs/heads/{branch}") == git_ops.head_sha(machine)
    assert git_ops.rev_parse(remote_repo, f"refs/heads/{branch}") == ""
    assert git_ops.rev_parse(remote_repo, "refs/heads/main") == git_ops.head_sha(seed)
    pr = result.detail["contribution"]["pull_request"]
    assert pr["created"] is False and pr["manual_url"].endswith(f"#{branch}")
    assert "PR 未自动创建" in result.message


@requires_git
def test_request_review_merges_clean_and_rejects_forbidden_and_stale(
    remote_repo: Path, tmp_path: Path
) -> None:
    _seed_origin(remote_repo, tmp_path, {"README.md": "v1\n"})
    server = make_clone(remote_repo, tmp_path / "server", name="server")
    c0 = make_clone(remote_repo, tmp_path / "c0", name="secret-dev")
    c1 = make_clone(remote_repo, tmp_path / "c1", name="clean-dev")
    c2 = make_clone(remote_repo, tmp_path / "c2", name="stale-dev")
    _push_request(c0, "requests/0-secret", {".env": "TOKEN=1\n"})
    clean_sha = _push_request(c1, "requests/a-clean", {"README.md": "clean\n"})
    _push_request(c2, "requests/b-stale", {"README.md": "stale\n"})

    report = request_review.review_requests(server, remote="origin", write_audit=True, policy="auto")
    by_branch = {o["branch"]: o for o in report["outcomes"]}
    assert by_branch["requests/0-secret"]["status"] == "rejected"
    assert "forbidden_paths" in by_branch["requests/0-secret"]["reason"]
    assert by_branch["requests/a-clean"]["status"] == "merged"
    assert by_branch["requests/b-stale"]["status"] == "rejected"
    assert "stale_conflict" in by_branch["requests/b-stale"]["reason"]
    assert (server / "README.md").read_text(encoding="utf-8") == "clean\n"
    log = git_ops.run_git(["log", "-1", "--format=%B"], cwd=server, check=True).stdout
    assert "Source-Kind: branch" in log
    assert "Source-Device: a-clean" in log
    assert "Source-Author: clean-dev <clean-dev@local>" in log
    assert f"Source-Commit: {clean_sha}" in log
    assert "Server-Modified: no" in log
    audit = json.loads((server / request_review.AUDIT_DIR / "last.json").read_text(encoding="utf-8"))
    assert audit["merged"] == 1 and audit["rejected"] == 2
    assert (server / request_review.AUDIT_DIR / "history").is_dir()

    again = request_review.review_requests(server, remote="origin", write_audit=False, policy="auto")
    by_branch2 = {o["branch"]: o for o in again["outcomes"]}
    assert by_branch2["requests/a-clean"]["status"] == "skipped"
    assert by_branch2["requests/a-clean"]["reason"] == "already_merged"
    assert again["merged"] == 0


def test_review_rejects_forbidden_paths_and_dirty_repo(tmp_path: Path) -> None:
    assert request_review.is_forbidden_path("secret/token.txt") is True
    assert request_review.is_forbidden_path("harness/.env.local") is True
    assert request_review.is_forbidden_path("certs/a.pem") is True
    assert request_review.is_forbidden_path("distilled/requests/last.json") is True
    assert request_review.is_forbidden_path("harness/rules/R001.md") is False
    plain = tmp_path / "plain"
    plain.mkdir()
    report = request_review.review_requests(plain, policy="auto")
    assert report["ok"] is False and "不是 git 仓库" in report["message"]


def test_desktop_config_contribution_roundtrip(tmp_path: Path, app_home: Path) -> None:
    cfg = desktop.DesktopConfig(
        mode=desktop.MODE_CLIENT, account="alice", vault_url="https://github.com/owner/repo.git",
        local_root=str(tmp_path / "vault"),
        contribution_mode=contribution.MODE_FORK, fork_url="https://github.com/friend/repo.git",
        contributor_account="friend",
    )
    saved = desktop.save_config(cfg)
    loaded = desktop.load_config()
    assert loaded is not None
    assert saved.contribution_mode == contribution.MODE_FORK
    assert loaded.fork_url == "https://github.com/friend/repo.git"
    assert loaded.contributor_account == "friend"
    profile = desktop.apply_profile(loaded)
    assert profile.extras["contribution_mode"] == contribution.MODE_FORK
    assert load_profile("alice").extras["fork_url"] == "https://github.com/friend/repo.git"
    with pytest.raises(desktop.DesktopError):
        desktop.save_config(desktop.DesktopConfig(
            mode=desktop.MODE_CLIENT, account="alice",
            contribution_mode=contribution.MODE_FORK,
        ))
    legacy = desktop.DesktopConfig(mode=desktop.MODE_CLIENT, account="alice")
    assert legacy.to_dict()["contribution_mode"] == contribution.MODE_DIRECT


@requires_git
def test_sync_uses_remote_main_when_local_branch_differs_and_never_force_pushes(
    remote_repo: Path, tmp_path: Path, app_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_origin(remote_repo, tmp_path, {"README.md": "v1\n"})
    machine = make_clone(remote_repo, tmp_path / "machine", name="dev-a")
    # 复现旧客户端本地分支叫 master、远端主分支叫 main 的情况
    git_ops.run_git(["branch", "-m", "main", "master"], cwd=machine, check=True)
    assert main(["login", "alice", "--local-root", str(machine)]) == 0

    # 远端 main 在客户端本地提交之后又被服务端推进
    server = make_clone(remote_repo, tmp_path / "server", name="server")
    seed_commit(server, {"README.md": "v2\n"}, message="server update")
    assert git_ops.push(server, branch="main")
    server_main = git_ops.rev_parse(remote_repo, "refs/heads/main")

    _write(machine / "harness" / "rules" / "R001.md", "---\ntitle: 新规则\n---\n正文\n")
    push_calls: list[dict[str, object]] = []
    real_push = git_ops.push

    def spy_push(*args, **kwargs):  # noqa: ANN002, ANN003
        push_calls.append(dict(kwargs))
        return real_push(*args, **kwargs)

    monkeypatch.setattr(git_ops, "push", spy_push)
    result = service.run_sync("alice")
    assert result.ok is True, result.detail
    plan = result.detail["sync"]["plan"]
    assert plan["branch"] == "main"
    assert plan["remote_sha"] == server_main
    assert git_ops.rev_parse(remote_repo, "refs/heads/main") == server_main
    branch = result.detail["contribution"]["request_branch"]
    assert git_ops.rev_parse(remote_repo, f"refs/heads/{branch}") == git_ops.head_sha(machine)
    # 远端 main 的更新已合入本机，同时本地改动保留；请求分支基于 main 推进
    assert (machine / "README.md").read_text(encoding="utf-8") == "v2\n"
    assert (machine / "harness" / "rules" / "R001.md").is_file()
    ancestors = git_ops.run_git(
        ["merge-base", "--is-ancestor", server_main, git_ops.head_sha(machine)], cwd=machine
    )
    assert ancestors.returncode == 0
    assert all(not call.get("force") for call in push_calls)


@requires_git
def test_sync_reconciles_diverged_request_branch_without_force(
    remote_repo: Path, tmp_path: Path, app_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_origin(remote_repo, tmp_path, {"AGENTS.md": "v1\n", "README.md": "base\n"})
    machine = make_clone(remote_repo, tmp_path / "machine", name="dev-a")
    assert main(["login", "alice", "--local-root", str(machine)]) == 0
    req_branch = contribution.request_branch(load_profile("alice").device_id)

    old_req = make_clone(remote_repo, tmp_path / "old-request", name="dev-a")
    seed_commit(old_req, {"AGENTS.md": "remote-only\n", "README.md": "remote-conflict\n"})
    assert git_ops.push(old_req, branch="main", target_branch=req_branch)
    main_before = git_ops.rev_parse(remote_repo, "refs/heads/main")
    _write(machine / "README.md", "local-conflict\n")
    _write(machine / "harness" / "rules" / "R001.md", "local rule\n")

    push_calls: list[dict[str, object]] = []
    real_push = git_ops.push

    def spy_push(*args, **kwargs):  # noqa: ANN002, ANN003
        push_calls.append(dict(kwargs))
        return real_push(*args, **kwargs)

    monkeypatch.setattr(git_ops, "push", spy_push)
    result = service.run_sync("alice")

    assert result.ok is True, result.detail
    assert (machine / "AGENTS.md").read_text(encoding="utf-8") == "remote-only\n"
    assert (machine / "README.md").read_text(encoding="utf-8") == "local-conflict\n"
    assert (machine / "harness" / "rules" / "R001.md").is_file()
    assert all(not call.get("force") for call in push_calls)
    assert git_ops.rev_parse(remote_repo, f"refs/heads/{req_branch}") == git_ops.head_sha(machine)
    assert git_ops.rev_parse(remote_repo, "refs/heads/main") == main_before
    conflict = Path(result.detail["sync"]["conflict_dir"])
    assert (conflict / "README.md").read_text(encoding="utf-8") == "remote-conflict\n"


@requires_git
def test_sync_fast_forwards_remote_tree_empty_commit(
    remote_repo: Path, tmp_path: Path, app_home: Path
) -> None:
    _seed_origin(remote_repo, tmp_path, {"README.md": "v1\n"})
    machine = make_clone(remote_repo, tmp_path / "machine", name="dev-a")
    assert main(["login", "alice", "--local-root", str(machine)]) == 0
    device_id = load_profile("alice").device_id
    req_branch = contribution.request_branch(device_id)
    assert git_ops.push(machine, branch="main", target_branch=req_branch)
    server = make_clone(remote_repo, tmp_path / "server", name="server")
    git_ops.run_git(["commit", "--allow-empty", "-m", "server empty merge"], cwd=server, check=True)
    assert git_ops.push(server, branch="main")
    server_main = git_ops.rev_parse(remote_repo, "refs/heads/main")

    result = service.run_sync("alice")
    assert result.ok is True, result.detail
    assert result.detail["sync"]["fast_forwarded"] is True
    assert git_ops.head_sha(machine) == server_main
    assert git_ops.rev_parse(remote_repo, "refs/heads/main") == server_main


def test_gitee_pull_request_payload_and_review_status(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GITEE_TOKEN", "GITEE_ACCESS_TOKEN"):
        monkeypatch.setenv(name, "gitee-token")
    captured: list[dict[str, object]] = []
    pr = {
        "number": 12, "state": "open", "draft": False, "mergeable": True,
        "assignees_number": 1,
        "assignees": [{"login": "alice", "accept": True}],
        "head": {"ref": "requests/dev", "sha": "abc123", "repo": {"full_name": "owner/repo"}},
    }

    def fake_request(method, endpoint, *, token, payload=None, platform):  # noqa: ANN001
        captured.append({"method": method, "endpoint": endpoint, "payload": payload})
        if endpoint.endswith("/pulls/12/merge"):
            return {"merged": True, "sha": "merge-sha"}
        if "/pulls/12" in endpoint:
            return pr
        return {"number": 9, "html_url": "https://gitee.com/owner/repo/pulls/9"}

    monkeypatch.setattr(contribution, "_request_json", fake_request)
    same = contribution.create_pull_request(
        "git@gitee.com:owner/repo.git", "git@gitee.com:owner/repo.git", "requests/dev"
    )
    assert same["created"] is True
    assert captured[-1]["payload"]["head"] == "requests/dev"
    assert "fork_owner" not in captured[-1]["payload"]
    fork = contribution.create_pull_request(
        "https://gitee.com/owner/repo.git", "https://gitee.com/friend/repo.git", "requests/dev"
    )
    assert fork["created"] is True
    assert captured[-1]["payload"]["head"] == "friend:requests/dev"

    state = contribution.pull_request_review_status(
        "https://gitee.com/owner/repo.git", 12, required_approvals=1
    )
    assert state["approved"] is True and state["approved_count"] == 1
    assert state["head_ref"] == "requests/dev" and state["head_sha"] == "abc123"
    strict = contribution.pull_request_review_status(
        "https://gitee.com/owner/repo.git", 12, required_approvals=2
    )
    assert strict["approved"] is False and strict["reason"] == "approval_pending(1/2)"
    merged = contribution.merge_pull_request(
        "https://gitee.com/owner/repo.git", 12, title="merge pr", description="desc"
    )
    assert merged["merged"] is True and merged["sha"] == "merge-sha"
    merge_call = captured[-1]
    assert merge_call["method"] == "PUT" and str(merge_call["endpoint"]).endswith("/pulls/12/merge")
    assert merge_call["payload"]["merge_method"] == "merge"


def test_gitee_testers_must_accept_before_approved(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITEE_TOKEN", "gitee-token")
    pr = {
        "number": 13, "state": "open", "draft": False, "mergeable": True,
        "assignees_number": 1, "assignees": [{"login": "alice", "accept": True}],
        "testers_number": 1, "testers": [{"login": "alice", "accept": False}],
        "head": {"ref": "requests/dev", "sha": "abc123", "repo": {"full_name": "owner/repo"}},
    }

    def fake_request(method, endpoint, *, token, payload=None, platform):  # noqa: ANN001
        return pr

    monkeypatch.setattr(contribution, "_request_json", fake_request)
    pending = contribution.pull_request_review_status(
        "https://gitee.com/owner/repo.git", 13, required_approvals=1
    )
    assert pending["approved"] is False
    assert pending["approved_count"] == 1 and pending["required"] == 1
    assert pending["tested_count"] == 0 and pending["required_testers"] == 1
    assert pending["reason"] == "testing_pending(0/1)"

    pr["testers"] = [{"login": "alice", "accept": True}]
    passed = contribution.pull_request_review_status(
        "https://gitee.com/owner/repo.git", 13, required_approvals=1
    )
    assert passed["approved"] is True and passed["reason"] == "approved"
    assert passed["tested_count"] == 1 and passed["required_testers"] == 1


def test_github_review_status_uses_latest_review_per_user(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "gh-token")
    pr = {
        "number": 7, "state": "open", "draft": False, "mergeable": True,
        "head": {"ref": "requests/dev", "sha": "sha7", "repo": {"full_name": "friend/repo"}},
    }
    reviews = [
        {"user": {"login": "alice"}, "state": "APPROVED"},
        {"user": {"login": "alice"}, "state": "CHANGES_REQUESTED"},
        {"user": {"login": "bob"}, "state": "APPROVED"},
    ]

    def fake_request(method, endpoint, *, token, payload=None, platform):  # noqa: ANN001
        if endpoint.endswith("/reviews?per_page=100"):
            return reviews
        return pr

    monkeypatch.setattr(contribution, "_request_json", fake_request)
    state = contribution.pull_request_review_status(
        "https://github.com/owner/repo.git", 7, required_approvals=1
    )
    assert state["approved"] is True and state["approved_count"] == 1
    assert {item["login"]: item["accepted"] for item in state["reviewers"]} == {
        "alice": False, "bob": True,
    }
    strict = contribution.pull_request_review_status(
        "https://github.com/owner/repo.git", 7, required_approvals=2
    )
    assert strict["approved"] is False and strict["reason"] == "approval_pending(1/2)"


def test_ensure_pull_request_reuses_open_pr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "gh-token")
    existing = {
        "number": 3, "html_url": "https://github.com/owner/repo/pull/3",
        "head": {"ref": "requests/dev", "repo": {"full_name": "friend/repo"}},
    }
    monkeypatch.setattr(contribution, "list_open_pull_requests", lambda url: [existing])
    called = {"create": False}
    monkeypatch.setattr(
        contribution, "create_pull_request",
        lambda *a, **k: called.__setitem__("create", True) or {},
    )
    res = contribution.ensure_pull_request(
        "https://github.com/owner/repo.git", "https://github.com/friend/repo.git", "requests/dev"
    )
    assert res["existing"] is True and res["number"] == 3
    assert called["create"] is False