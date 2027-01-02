"""本轮补齐链路的回归用例：入口 Skill、项目接入、续接/上下文、技能漂移、MCP、图谱与审核策略。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from server.vault import entry_skill, mcp_setup, memory_graph, projects, request_review, skills
from server.vault.context import vault_context
from server.vault.layout import ensure_layout
from server.vault.resume import build_resume, render_resume
from server.vault.sync import sync


def _git(path: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=str(path), capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _init_repo(path: Path, files: dict[str, str]) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(path, "init")
    _git(path, "config", "user.email", "dev@example.com")
    _git(path, "config", "user.name", "dev")
    _git(path, "add", "-A")
    _git(path, "commit", "-m", "init")
    return path


def test_entry_skill_has_live_path_and_refreshes(tmp_path: Path) -> None:
    vault_a = tmp_path / "vault-a"
    vault_b = tmp_path / "vault-b"
    vault_a.mkdir()
    vault_b.mkdir()
    target = tmp_path / "global-skills"
    first = entry_skill.write_entry_skill(vault_a, targets=[target])
    assert first["written"] == 1
    skill_file = target / "teamharness-entry" / "SKILL.md"
    text = skill_file.read_text(encoding="utf-8")
    assert str(vault_a.resolve()) in text
    assert "AGENTS.md" in text
    assert "不存项目规则" in text
    assert "禁止自行执行" in text or "不得自行执行" in text
    assert "harness sync" in text and "main" in text
    assert "harness mcp setup" in text
    assert "vault-recording/SKILL.md" in text and "vault-curation/SKILL.md" in text
    again = entry_skill.write_entry_skill(vault_a, targets=[target])
    assert again["written"] == 0
    refreshed = entry_skill.write_entry_skill(vault_b, targets=[target])
    assert refreshed["written"] == 1
    text_b = skill_file.read_text(encoding="utf-8")
    assert str(vault_b.resolve()) in text_b and str(vault_a.resolve()) not in text_b


def test_entry_skill_env_override_isolates_global_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    isolated = tmp_path / "isolated-global-skills"
    monkeypatch.setenv(entry_skill.ENV_SKILL_DIRS, str(isolated))

    assert entry_skill.candidate_skill_dirs() == [isolated]


def test_join_repo_binds_docs_and_agents_marker(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    ensure_layout(vault, account="alice")
    repo = _init_repo(
        tmp_path / "demo-repo",
        {
            "README.md": "# Demo\n\n演示项目简介。\n",
            "ROADMAP.md": "- 里程碑 A\n- 里程碑 B\n",
            "AGENTS.md": "# 业务仓库规则\n\n原有内容必须保留。\n",
        },
    )
    result = projects.join_repo(vault, str(repo))
    assert result["project"] == "demo-repo"
    project_dir = vault / "projects" / "demo-repo"
    config_text = (project_dir / "project.yaml").read_text(encoding="utf-8")
    assert "repo:" in config_text and str(repo.resolve()) in config_text
    assert "演示项目简介" in (project_dir / "docs" / "overview.md").read_text(encoding="utf-8")
    assert "里程碑 A" in (project_dir / "docs" / "plan.md").read_text(encoding="utf-8")
    assert "init" in (project_dir / "docs" / "progress.md").read_text(encoding="utf-8")
    agents = (repo / "AGENTS.md").read_text(encoding="utf-8")
    assert "原有内容必须保留" in agents
    assert agents.count(projects.AGENTS_MARKER_START) == 1
    again = projects.join_repo(vault, str(repo))
    assert again["agents_action"] == "skipped"
    assert projects.find_project_by_repo(vault, str(repo / "src" / "nested")) == "demo-repo"


def test_resume_and_context_select_project_by_cwd(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    ensure_layout(vault, account="alice")
    repo_a = _init_repo(tmp_path / "repo-a", {"README.md": "# A\n\n项目 A 简介\n"})
    repo_b = _init_repo(tmp_path / "repo-b", {"README.md": "# B\n\n项目 B 简介\n"})
    projects.join_repo(vault, str(repo_a), project="alpha")
    projects.join_repo(vault, str(repo_b), project="beta")
    brief = build_resume(vault, project="alpha")
    assert "项目 A 简介" in brief.overview
    assert "项目 A 简介" in render_resume(brief)
    payload = vault_context(vault, cwd=str(repo_b / "sub"))
    assert payload["project"] == "beta"
    assert payload["project_source"] == "cwd"


def test_skill_install_manifest_and_drift(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    ensure_layout(vault, account="alice")
    target = tmp_path / "skills"
    installed = skills.install_skill(vault, "vault-recording", target)
    assert installed["sha256"]
    status = skills.skill_status(vault, target)
    states = {item["name"]: item["state"] for item in status["skills"]}
    assert states["vault-recording"] == "ok"
    assert states["vault-curation"] == "missing"
    installed_file = target / "vault-recording" / "SKILL.md"
    installed_file.write_text("被用户手改\n", encoding="utf-8")
    status2 = skills.skill_status(vault, target)
    states2 = {item["name"]: item["state"] for item in status2["skills"]}
    assert states2["vault-recording"] == "drift"


def test_mcp_render_and_setup_merges_existing(tmp_path: Path, monkeypatch) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    config = tmp_path / "mcp.json"
    config.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
    monkeypatch.setitem(
        mcp_setup.SOFTWARE_FINGERPRINTS["trae"],
        "mcp_config",
        {"config_path": str(config), "format": "json_mcp_servers", "server_key": "teamharness"},
    )
    rendered = mcp_setup.render_mcp_config(vault)
    assert rendered["mcpServers"]["teamharness"]["env"]["HARNESS_VAULT_ROOT"] == str(vault.resolve())
    result = mcp_setup.setup_mcp(vault, "trae")
    assert result["ok"] is True
    merged = json.loads(config.read_text(encoding="utf-8"))
    assert "other" in merged["mcpServers"] and "teamharness" in merged["mcpServers"]
    status = mcp_setup.mcp_status(vault)
    trae = next(item for item in status["softwares"] if item["software"] == "trae")
    assert trae["state"] == "ok"


def test_graph_links_docs_and_scope_to_project(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    ensure_layout(vault, account="alice")
    repo = _init_repo(tmp_path / "demo", {"README.md": "# Demo\n\n图谱项目简介\n"})
    projects.join_repo(vault, str(repo), project="demo")
    rule_dir = vault / "projects" / "demo" / "rules"
    (rule_dir / "R001.md").write_text(
        "---\nid: R001\ntype: rule\nproject: demo\ntitle: 演示规则\n---\n\n正文\n",
        encoding="utf-8",
    )
    (vault / "harness" / "rules" / "R002.md").write_text(
        "---\nid: R002\ntype: rule\ntitle: 范围规则\nscope: [project:demo]\n---\n\n正文\n",
        encoding="utf-8",
    )
    memory_graph.rebuild_index(vault)
    conn = memory_graph._connect(memory_graph.graph_db_path(vault))
    try:
        project_row = conn.execute("SELECT summary FROM nodes WHERE id = 'project:demo'").fetchone()
        assert "图谱项目简介" in project_row["summary"]
        doc_rows = conn.execute("SELECT id FROM nodes WHERE kind = 'doc'").fetchall()
        assert len(doc_rows) >= 3
        edge_rows = conn.execute(
            "SELECT src FROM edges WHERE rel = 'applies_to' AND dst = 'project:demo'"
        ).fetchall()
        assert len(edge_rows) == 2
        doc_edge = conn.execute(
            "SELECT COUNT(*) AS n FROM edges WHERE src = 'doc:demo:overview' AND rel = 'documents' AND dst = 'project:demo'"
        ).fetchone()
        assert doc_edge["n"] == 1
    finally:
        conn.close()


def test_sync_refuses_protected_branch(tmp_path: Path) -> None:
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    work = _init_repo(tmp_path / "work", {"a.md": "1\n"})
    _git(work, "remote", "add", "origin", str(remote))
    _git(work, "branch", "-M", "main")
    result = sync(work, push_enabled=True)
    assert result.ok is False
    assert "受保护分支" in result.message


def _review_repo(tmp_path: Path) -> tuple[Path, Path]:
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    work = _init_repo(tmp_path / "work", {"base.md": "base\n"})
    _git(work, "branch", "-M", "main")
    _git(work, "remote", "add", "origin", str(remote))
    _git(work, "push", "-u", "origin", "main")
    _git(work, "checkout", "-b", "requests/dev")
    (work / "new.md").write_text("new\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-m", "change")
    _git(work, "push", "origin", "requests/dev")
    _git(work, "checkout", "main")
    return remote, work


def test_review_default_manual_skips_and_writes_receipt(tmp_path: Path) -> None:
    _remote, work = _review_repo(tmp_path)
    report = request_review.review_requests(work)
    assert report["policy"] == "manual"
    assert report["merged"] == 0
    reasons = [item["reason"] for item in report["outcomes"]]
    assert "manual_review_required" in reasons
    assert (work / "distilled" / "requests" / "client" / "dev.md").is_file()


def test_review_auto_merges_when_explicit(tmp_path: Path) -> None:
    _remote, work = _review_repo(tmp_path)
    report = request_review.review_requests(work, policy="auto")
    assert report["policy"] == "auto"
    assert report["merged"] == 1
    assert (work / "new.md").is_file()


def _open_pr(branch: str, number: int = 7, head_sha: str = "") -> list[dict]:
    return [{
        "number": number, "title": "vault request",
        "html_url": f"https://gitee.com/owner/repo/pulls/{number}",
        "head": {"ref": branch, "sha": head_sha, "repo": {"full_name": "owner/repo"}},
        "user": {"login": "dev"},
    }]


def _platform_merge(remote: Path, branch: str, tmp_path: Path) -> str:
    """模拟平台 PR 合并：在临时 clone 里 merge 源分支并推回 bare 远端 main。"""
    merger = tmp_path / f"platform-{branch.replace('/', '-')}"
    subprocess.run(
        ["git", "clone", "-b", "main", str(remote), str(merger)],
        check=True, capture_output=True, text=True,
    )
    _git(merger, "config", "user.email", "platform@example.com")
    _git(merger, "config", "user.name", "platform")
    _git(merger, "fetch", "origin", branch)
    _git(merger, "merge", "--no-ff", "--no-edit", f"origin/{branch}")
    _git(merger, "push", "origin", "main")
    return _git(merger, "rev-parse", "HEAD")


def _strict_review_mocks(
    monkeypatch, remote: Path, tmp_path: Path, *,
    approved: bool, merge_error: str = "", calls: list | None = None,
) -> None:
    state = {
        "platform": "gitee", "number": 7, "state": "open", "approved": approved,
        "approved_count": 1 if approved else 0, "required": 1,
        "reason": "approved" if approved else "approval_pending(0/1)", "reviewers": [],
    }
    monkeypatch.setattr(
        "server.vault.contribution.list_open_pull_requests",
        lambda url: _open_pr("requests/dev"),
    )
    monkeypatch.setattr(
        "server.vault.contribution.pull_request_review_status",
        lambda url, number, required_approvals=1: dict(state),
    )

    def fake_merge(url, number, *, title="", description=""):  # noqa: ANN001
        if calls is not None:
            calls.append(number)
        if merge_error:
            raise request_review.contribution.ContributionError(merge_error)
        sha = _platform_merge(remote, "requests/dev", tmp_path)
        return {"merged": True, "sha": sha}

    monkeypatch.setattr("server.vault.contribution.merge_pull_request", fake_merge)


def test_review_strict_pr_pending_approval_is_skipped(tmp_path: Path, monkeypatch) -> None:
    remote, work = _review_repo(tmp_path)
    calls: list = []
    _strict_review_mocks(monkeypatch, remote, tmp_path, approved=False, calls=calls)
    report = request_review.review_requests(work)
    pr_item = next(item for item in report["outcomes"] if item["kind"] == "pr")
    assert pr_item["status"] == "skipped"
    assert "approval_pending" in pr_item["reason"]
    assert calls == []
    assert report["merged"] == 0


def test_review_strict_pr_approved_merges_via_platform_api(tmp_path: Path, monkeypatch) -> None:
    remote, work = _review_repo(tmp_path)
    calls: list = []
    _strict_review_mocks(monkeypatch, remote, tmp_path, approved=True, calls=calls)
    before = _git(remote, "rev-parse", "refs/heads/main")
    report = request_review.review_requests(work)
    pr_item = next(item for item in report["outcomes"] if item["kind"] == "pr")
    assert pr_item["status"] == "merged", pr_item
    assert calls == [7]
    assert pr_item["review"]["approved"] is True
    assert report["merged"] == 1
    remote_main = _git(remote, "rev-parse", "refs/heads/main")
    assert remote_main != before
    assert _git(work, "rev-parse", "HEAD") == remote_main
    assert (work / "new.md").is_file()


def test_review_strict_pr_rejects_forbidden_before_merge(tmp_path: Path, monkeypatch) -> None:
    remote, work = _review_repo(tmp_path)
    _git(work, "checkout", "requests/dev")
    (work / ".env").write_text("SECRET=1\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-m", "add secret")
    _git(work, "push", "origin", "requests/dev")
    _git(work, "checkout", "main")
    calls: list = []
    _strict_review_mocks(monkeypatch, remote, tmp_path, approved=True, calls=calls)
    report = request_review.review_requests(work)
    pr_item = next(item for item in report["outcomes"] if item["kind"] == "pr")
    assert pr_item["status"] == "rejected"
    assert "forbidden_paths" in pr_item["reason"]
    assert calls == []
    assert report["merged"] == 0


def test_review_strict_pr_platform_merge_failure_is_rejected(tmp_path: Path, monkeypatch) -> None:
    remote, work = _review_repo(tmp_path)
    calls: list = []
    _strict_review_mocks(
        monkeypatch, remote, tmp_path, approved=True, calls=calls, merge_error="HTTP 403"
    )
    report = request_review.review_requests(work)
    pr_item = next(item for item in report["outcomes"] if item["kind"] == "pr")
    assert pr_item["status"] == "rejected"
    assert "platform_merge_failed" in pr_item["reason"]
    assert report["ok"] is False
    assert calls == [7]


def test_review_required_approvals_config(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    config = root / ".teamharness" / "vault.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("sync:\n  required_approvals: 2\n", encoding="utf-8")
    assert request_review.review_required_approvals(root) == 2
    config.write_text("sync:\n  required_approvals: bad\n", encoding="utf-8")
    assert request_review.review_required_approvals(root) == 1