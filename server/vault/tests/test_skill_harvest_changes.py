"""技能反向收集、变更记录与服务端审查的回归测试。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from server.vault import assets, changes, desktop, git_ops, materialize, request_review, skills
from server.vault.layout import ensure_layout
from server.vault.tests.conftest import make_clone, seed_commit

requires_git = pytest.mark.skipif(not shutil.which("git"), reason="需要本机安装 git")


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def test_change_record_requires_reason_and_scenario_and_can_be_queried(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    ensure_layout(root, account="alice")
    with pytest.raises(changes.ChangeRecordError):
        changes.record_change(root, targets=["harness/rules/R001.md"], reason="", scenario="场景")
    with pytest.raises(changes.ChangeRecordError):
        changes.record_change(root, targets=["harness/rules/R001.md"], reason="原因", scenario=" ")
    record = changes.record_change(
        root,
        targets=["harness/rules/R001.md"],
        reason="补充发布前检查",
        scenario="上线前漏跑测试",
        source_tool="trae",
        before_hashes={"harness/rules/R001.md": "old"},
        after_hashes={"harness/rules/R001.md": "new"},
    )
    assert record["change_id"] == "C001"
    assert (root / "harness" / "changes" / "C001.md").is_file()
    listed = changes.list_changes(root, target="harness/rules/R001.md", query="漏跑")
    assert listed["total"] == 1
    shown = changes.show_change(root, "C001")
    assert shown["ok"] and shown["record"]["reason"] == "补充发布前检查"
    assert changes.missing_for_paths(root, ["harness/rules/R001.md"]) == []
    assert changes.missing_for_paths(root, ["harness/skills/new-skill/SKILL.md"]) == [
        "harness/skills/new-skill/SKILL.md"
    ]


def test_asset_add_records_change_and_requires_both_fields(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    ensure_layout(root, account="alice")
    with pytest.raises(ValueError, match="必须同时填写"):
        assets.add_asset(root, "rule", "发布前必须跑回归", change_reason="只给原因")
    with pytest.raises(ValueError, match="必须同时填写"):
        assets.add_asset(root, "rule", "发布前必须跑回归", change_scenario="只给场景")
    assert not list((root / "harness" / "rules").glob("R*.md"))

    added = assets.add_asset(
        root, "rule", "发布前必须跑回归",
        change_reason="沉淀发布门禁", change_scenario="发版前漏跑测试", source_tool="trae",
    )
    assert added["created"] is True and added["change_id"] == "C001"
    record = changes.show_change(root, added["change_id"])["record"]
    assert added["path"] == "harness/rules/R001.md"
    assert record["targets"] == [added["path"]]
    assert record["source_tool"] == "trae"


def test_desktop_harvest_reports_missing_note_then_reads_model_note(
    tmp_path: Path, fake_memory_root: Path, app_home: Path
) -> None:
    root = tmp_path / "vault"
    ensure_layout(root, account="alice")
    _write(root / "harness" / "skills" / "demo" / "SKILL.md", "---\nname: demo\n---\n旧内容\n")
    materialize.materialize(root, account="alice", softwares=["trae"])
    target_file = fake_memory_root / "harness" / "skills" / "demo" / "SKILL.md"
    _write(target_file, "---\nname: demo\n---\n桌面回传内容\n")
    config = desktop.DesktopConfig(
        mode=desktop.MODE_CLIENT, account="alice", local_root=str(root), softwares=["trae"],
    )
    snapshot = desktop.status_snapshot(config, query_tasks=False)
    assert snapshot["pending_skill_changes"]["count"] == 1
    checks = desktop.readiness_checks(config, snapshot=snapshot)
    harvest_check = next(c for c in checks if c["id"] == "pending-skill-changes")
    assert harvest_check["level"] == "warn" and harvest_check["action"] == "harvest"

    refused = desktop.harvest_skill_changes(config)
    assert refused["ok"] is False and refused["needs_record"] is True
    assert refused["missing_records"][0]["missing_fields"] == ["reason", "scenario"]
    assert "旧内容" in (root / "harness" / "skills" / "demo" / "SKILL.md").read_text(encoding="utf-8")

    note_path = target_file.parent / skills.CHANGE_NOTE
    _write(
        note_path,
        json.dumps({
            "reason": "桌面端修正技能",
            "scenario": "工具内使用后调整",
            "source_tool": "trae",
        }, ensure_ascii=False),
    )
    done = desktop.harvest_skill_changes(config)
    assert done["ok"] is True
    assert "桌面回传内容" in (root / "harness" / "skills" / "demo" / "SKILL.md").read_text(encoding="utf-8")
    record = changes.show_change(root, done["change_ids"][0])["record"]
    assert record["reason"] == "桌面端修正技能"
    assert record["scenario"] == "工具内使用后调整"
    assert not note_path.exists()


def test_write_skill_note_requires_both_fields_and_target(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    ensure_layout(root, account="alice")
    _write(root / "harness" / "skills" / "demo" / "SKILL.md", "---\nname: demo\n---\n旧内容\n")
    target = tmp_path / "tool-skills"
    skills.install_skill(root, "demo", target)
    with pytest.raises(skills.SkillError, match="必须同时提供"):
        skills.write_skill_note(root, "demo", reason="", scenario="场景", targets=[str(target)])
    with pytest.raises(skills.SkillError, match="必须同时提供"):
        skills.write_skill_note(root, "demo", reason="原因", scenario=" ", targets=[str(target)])
    with pytest.raises(skills.SkillError, match="未找到已安装"):
        skills.write_skill_note(root, "missing", reason="原因", scenario="场景", targets=[str(target)])
    written = skills.write_skill_note(
        root, "demo", reason="说明边界", scenario="工具使用中误触发", source_tool="trae", targets=[str(target)]
    )
    assert written["count"] == 1
    note = json.loads((target / "demo" / skills.CHANGE_NOTE).read_text(encoding="utf-8"))
    assert note["reason"] == "说明边界" and note["source_tool"] == "trae"


def test_harvest_reads_model_note_and_rejects_corrupt_note(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    ensure_layout(root, account="alice")
    _write(root / "harness" / "skills" / "demo" / "SKILL.md", "---\nname: demo\n---\n旧内容\n")
    target = tmp_path / "tool-skills"
    skills.install_skill(root, "demo", target)
    _write(target / "demo" / "SKILL.md", "---\nname: demo\n---\n工具里改后的内容\n")
    missing = skills.harvest_skill_changes(root, softwares=[])
    assert missing["ok"] is False and missing["needs_record"] is True
    assert missing["missing_records"][0]["name"] == "demo"
    partial = skills.harvest_skill_changes(root, reason="只给原因", softwares=[])
    assert partial["ok"] is False and "同时提供" in partial["message"]

    note_path = target / "demo" / skills.CHANGE_NOTE
    _write(note_path, "{not json")
    pending = skills.pending_harvest(root, softwares=[])
    assert pending["count"] == 1 and pending["pending"][0]["needs_record"] is True
    assert "无法读取或解析" in pending["pending"][0]["note"]["error"]
    corrupt = skills.harvest_skill_changes(root, softwares=[])
    assert corrupt["ok"] is False and corrupt["needs_record"] is True
    assert "旧内容" in (root / "harness" / "skills" / "demo" / "SKILL.md").read_text(encoding="utf-8")

    skills.write_skill_note(
        root, "demo", reason="补充技能边界说明", scenario="工具里修改后没有回传金库",
        source_tool="trae", targets=[str(target)],
    )
    pending = skills.pending_harvest(root, softwares=[])
    item = pending["pending"][0]
    assert item["needs_record"] is False
    assert [Path(entry["vault_rel"]).name for entry in item["files"]] == ["SKILL.md"]
    done = skills.harvest_skill_changes(root, softwares=[])
    assert done["ok"] is True and len(done["imported"]) == 1
    record = changes.show_change(root, done["change_ids"][0])["record"]
    assert record["reason"] == "补充技能边界说明"
    assert record["scenario"] == "工具里修改后没有回传金库"
    assert record["source_tool"] == "trae"
    assert "工具里改后的内容" in (root / "harness" / "skills" / "demo" / "SKILL.md").read_text(encoding="utf-8")
    assert not note_path.exists()


def test_harvest_processes_other_skills_when_one_missing_note(tmp_path: Path) -> None:
    from server.vault import failures

    root = tmp_path / "vault"
    ensure_layout(root, account="alice")
    _write(root / "harness" / "skills" / "alpha" / "SKILL.md", "---\nname: alpha\n---\n旧A\n")
    _write(root / "harness" / "skills" / "beta" / "SKILL.md", "---\nname: beta\n---\n旧B\n")
    target = tmp_path / "tool-skills"
    skills.install_skill(root, "alpha", target)
    skills.install_skill(root, "beta", target)
    _write(target / "alpha" / "SKILL.md", "---\nname: alpha\n---\n新A\n")
    _write(target / "beta" / "SKILL.md", "---\nname: beta\n---\n新B\n")
    skills.write_skill_note(
        root, "alpha", reason="修正 alpha 触发条件", scenario="alpha 误触发",
        source_tool="tool-skills", targets=[str(target)],
    )

    first = skills.harvest_skill_changes(root, softwares=[])
    assert first["ok"] is False and first["needs_record"] is True
    assert [item["name"] for item in first["imported"]] == ["alpha"]
    assert [item["name"] for item in first["missing_records"]] == ["beta"]
    assert first["failures"][0]["error_code"] == "skill_missing_change_note"
    assert "新A" in (root / "harness" / "skills" / "alpha" / "SKILL.md").read_text(encoding="utf-8")
    assert "旧B" in (root / "harness" / "skills" / "beta" / "SKILL.md").read_text(encoding="utf-8")
    open_items = failures.list_failures(root, source="skills")["items"]
    assert len(open_items) == 1 and open_items[0]["error_code"] == "skill_missing_change_note"
    assert open_items[0]["targets"] == ["beta"]

    skills.write_skill_note(
        root, "beta", reason="修正 beta 说明", scenario="beta 使用偏差",
        source_tool="tool-skills", targets=[str(target)],
    )
    second = skills.harvest_skill_changes(root, softwares=[])
    assert second["ok"] is True and second["failures"] == []
    assert [item["name"] for item in second["imported"]] == ["beta"]
    assert "新B" in (root / "harness" / "skills" / "beta" / "SKILL.md").read_text(encoding="utf-8")
    assert failures.list_failures(root, source="skills")["total"] == 0


def test_harvest_closes_stale_missing_note_failure_when_group_becomes_conflict(tmp_path: Path) -> None:
    from server.vault import failures

    root = tmp_path / "vault"
    ensure_layout(root, account="alice")
    _write(root / "harness" / "skills" / "demo" / "SKILL.md", "---\nname: demo\n---\n旧内容\n")
    target = tmp_path / "tool-skills"
    skills.install_skill(root, "demo", target)
    _write(target / "demo" / "SKILL.md", "---\nname: demo\n---\n工具侧改动\n")

    first = skills.harvest_skill_changes(root, softwares=[])
    assert first["needs_record"] is True
    open_items = failures.list_failures(root, source="skills")["items"]
    assert [item["error_code"] for item in open_items] == ["skill_missing_change_note"]

    _write(root / "harness" / "skills" / "demo" / "SKILL.md", "---\nname: demo\n---\n金库侧改动\n")
    second = skills.harvest_skill_changes(root, softwares=[])

    assert second["ok"] is False and len(second["conflicts"]) == 1
    open_items = failures.list_failures(root, source="skills")["items"]
    assert [item["error_code"] for item in open_items] == ["skill_harvest_conflict"]
    assert open_items[0]["action_key"].startswith("skill_conflict:")


def test_mcp_skill_record_change_writes_note(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from server.mcp_server.tools import execute_tool

    root = tmp_path / "vault"
    ensure_layout(root, account="alice")
    _write(root / "harness" / "skills" / "demo" / "SKILL.md", "---\nname: demo\n---\n旧内容\n")
    target = tmp_path / "tool-skills"
    skills.install_skill(root, "demo", target)
    monkeypatch.setenv("HARNESS_VAULT_ROOT", str(root))
    result = execute_tool(None, "skill_record_change", {
        "name": "demo",
        "reason": "模型改了触发条件",
        "scenario": "用户任务中出现漏触发",
        "source_tool": "trae",
        "target": str(target),
    })
    assert "result" in result, result
    note = json.loads((target / "demo" / skills.CHANGE_NOTE).read_text(encoding="utf-8"))
    assert note["reason"] == "模型改了触发条件"
    bad = execute_tool(None, "skill_record_change", {
        "name": "demo", "reason": "", "scenario": "场景", "target": str(target),
    })
    assert "error" in bad


def test_harvest_install_skill_requires_record_then_writes_back(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    ensure_layout(root, account="alice")
    _write(root / "harness" / "skills" / "demo" / "SKILL.md", "---\nname: demo\n---\n旧内容\n")
    target = tmp_path / "tool-skills"
    skills.install_skill(root, "demo", target)
    _write(target / "demo" / "SKILL.md", "---\nname: demo\n---\n工具里改后的内容\n")
    pending = skills.pending_harvest(root, softwares=[])
    assert pending["ok"] and pending["count"] == 1
    refused = skills.harvest_skill_changes(root, reason="", scenario="", softwares=[])
    assert refused["ok"] is False and refused["needs_record"] is True
    assert "旧内容" in (root / "harness" / "skills" / "demo" / "SKILL.md").read_text(encoding="utf-8")

    done = skills.harvest_skill_changes(
        root, reason="补充技能边界说明", scenario="工具里修改后没有回传金库", softwares=[]
    )
    assert done["ok"] is True and len(done["imported"]) == 1
    vault_text = (root / "harness" / "skills" / "demo" / "SKILL.md").read_text(encoding="utf-8")
    assert "工具里改后的内容" in vault_text
    record = changes.show_change(root, done["change_ids"][0])["record"]
    assert record["source"] == "tool_harvest"
    assert record["reason"] == "补充技能边界说明"
    assert record["scenario"] == "工具里修改后没有回传金库"
    assert skills.pending_harvest(root, softwares=[])["count"] == 0
    manifest = json.loads((target / skills.SKILLS_MANIFEST).read_text(encoding="utf-8"))
    assert manifest["skills"]["demo"]["files"]["SKILL.md"]


def test_harvest_detects_conflict_and_archives_instead_of_overwriting(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    ensure_layout(root, account="alice")
    source = _write(root / "harness" / "skills" / "demo.md", "金库初始\n")
    target = tmp_path / "tool-skills"
    skills.install_skill(root, "demo", target)
    _write(source, "金库也改了\n")
    _write(target / "demo" / "SKILL.md", "工具也改了\n")
    result = skills.harvest_skill_changes(
        root, reason="原因", scenario="场景", softwares=[]
    )
    assert result["ok"] is False and len(result["conflicts"]) == 1
    assert "金库也改了" in source.read_text(encoding="utf-8")
    assert Path(result["conflicts"][0]["archive"]).exists()
    assert not (root / "harness" / "changes").exists() or not list(
        (root / "harness" / "changes").glob("C*.md")
    )
    from server.vault import failures

    open_items = failures.list_failures(root, source="skills")["items"]
    assert [item["error_code"] for item in open_items] == ["skill_harvest_conflict"]
    assert open_items[0]["category"] == "human_action"
    assert result["failures"][0]["error_id"] == open_items[0]["id"]


def test_harvest_new_skill_dir_from_tool_target(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    ensure_layout(root, account="alice")
    target = tmp_path / "tool-skills"
    _write(target / "new-skill" / "SKILL.md", "---\nname: new-skill\n---\n新技能\n")
    done = skills.harvest_skill_changes(
        root, reason="沉淀新技能", scenario="工具中新增技能包",
        targets=[str(target)], softwares=[],
    )
    assert done["ok"] is True
    assert (root / "harness" / "skills" / "new-skill" / "SKILL.md").is_file()
    assert done["imported"][0]["name"] == "new-skill"


def test_materialized_skill_drift_can_be_harvested(tmp_path: Path, fake_memory_root: Path) -> None:
    root = tmp_path / "vault"
    ensure_layout(root, account="alice")
    _write(root / "harness" / "skills" / "demo" / "SKILL.md", "---\nname: demo\n---\n旧内容\n")
    materialize.materialize(root, account="alice", softwares=["trae"])
    target_file = fake_memory_root / "harness" / "skills" / "demo" / "SKILL.md"
    _write(target_file, "---\nname: demo\n---\n物化副本改后的内容\n")
    pending = skills.pending_harvest(root, softwares=["trae"])
    assert pending["count"] == 1 and pending["pending"][0]["tool"] == "materialize:trae"
    done = skills.harvest_skill_changes(
        root, reason="物化技能修正", scenario="工具使用中修改副本", softwares=["trae"]
    )
    assert done["ok"] is True
    assert "物化副本改后的内容" in (root / "harness" / "skills" / "demo" / "SKILL.md").read_text(encoding="utf-8")
    assert skills.pending_harvest(root, softwares=["trae"])["count"] == 0


@requires_git
def test_request_review_rejects_missing_change_record_and_accepts_recorded(
    remote_repo: Path, tmp_path: Path
) -> None:
    seed = make_clone(remote_repo, tmp_path / "seed", name="seed")
    seed_commit(seed, {"README.md": "v1\n"}, message="init")
    assert git_ops.push(seed, branch="main", set_upstream=True)
    server = make_clone(remote_repo, tmp_path / "server", name="server")
    bad = make_clone(remote_repo, tmp_path / "bad", name="bad")
    seed_commit(bad, {"harness/skills/demo/SKILL.md": "demo\n"}, message="skill no record")
    assert git_ops.push(bad, branch="main", target_branch="requests/bad")
    report = request_review.review_requests(server, remote="origin", write_audit=False, policy="auto")
    outcome = next(item for item in report["outcomes"] if item["branch"] == "requests/bad")
    assert outcome["status"] == "rejected"
    assert "missing_change_record" in outcome["reason"]

    good = make_clone(remote_repo, tmp_path / "good", name="good")
    seed_commit(good, {
        "harness/skills/demo/SKILL.md": "demo v2\n",
        "harness/changes/C001.md": (
            "---\nchange_id: C001\ntargets:\n  - harness/skills/demo/SKILL.md\n"
            "action: create\nreason: 补充技能\nscenario: 需要统一技能行为\nstatus: candidate\n---\n"
        ),
    }, message="skill with record")
    assert git_ops.push(good, branch="main", target_branch="requests/good")
    report2 = request_review.review_requests(server, remote="origin", write_audit=False, policy="auto")
    outcome2 = next(item for item in report2["outcomes"] if item["branch"] == "requests/good")
    assert outcome2["status"] == "merged", outcome2
    assert (server / "harness" / "skills" / "demo" / "SKILL.md").is_file()


def test_cleaned_skill_note_failure_is_resolved_when_note_is_gone(tmp_path: Path) -> None:
    from server.vault import failures

    root = tmp_path / "vault"
    ensure_layout(root, account="alice")
    note_path = tmp_path / "trae" / "skills" / "demo" / skills.CHANGE_NOTE
    failures.record_failure(
        root, source="skills", operation="harvest_note_cleanup",
        error_code="skill_note_cleanup_failed", category="model_fix",
        action_key="skill_note_cleanup:trae:demo", targets=["demo"],
        message="便签未清理", details={"note_path": str(note_path)},
    )
    skills._resolve_cleaned_note_failures(root)
    resolved = failures.list_failures(root, source="skills", status="all")
    assert resolved["total"] == 1 and resolved["items"][0]["status"] == "resolved"

    note_path.parent.mkdir(parents=True)
    note_path.write_text("{}", encoding="utf-8")
    skills._resolve_cleaned_note_failures(root)
    assert failures.list_failures(root, source="skills")["total"] == 0

    note_path.unlink()
    failures.record_failure(
        root, source="skills", operation="harvest_note_cleanup",
        error_code="skill_note_cleanup_failed", category="model_fix",
        action_key="skill_note_cleanup:trae:demo", targets=["demo"],
        message="便签仍未清理", details={"note_path": str(note_path)},
    )
    assert failures.list_failures(root, source="skills")["total"] == 1
    skills._resolve_cleaned_note_failures(root)
    assert failures.list_failures(root, source="skills")["total"] == 0