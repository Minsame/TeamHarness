"""失败收件箱：去重、脱敏、关闭/复发与上下文注入测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from server.vault import failures
from server.vault.context import build_injection, vault_context


def test_record_dedupes_redacts_and_reopens(tmp_path: Path) -> None:
    first = failures.record_failure(
        tmp_path, source="skills", operation="harvest", error_code="missing_note",
        action_key="skill_missing_note:trae:demo", targets=["demo"],
        message="调用 token=abc123secret 失败", next_actions=["补写便签"],
        details={"password": "p@ss", "nested": "sk-abcdefghijk"},
    )
    assert first["id"] == "E0001" and first["status"] == "open"
    assert "abc123secret" not in first["message"]
    assert "p@ss" not in str(first["details"]) and "sk-abcdefghijk" not in str(first["details"])

    again = failures.record_failure(
        tmp_path, source="skills", operation="harvest", error_code="missing_note",
        action_key="skill_missing_note:trae:demo", targets=["demo"],
        message="调用 token=abc123secret 失败", next_actions=["补写便签"],
    )
    assert again["id"] == "E0001" and again["count"] == 2

    resolved = failures.resolve_failure(tmp_path, "E0001", by="model", resolution="已补写便签")
    assert resolved["status"] == "resolved" and resolved["resolved_at"]
    assert failures.list_failures(tmp_path)["total"] == 0
    assert failures.list_failures(tmp_path, status="resolved")["total"] == 1

    reopened = failures.record_failure(
        tmp_path, source="skills", operation="harvest", error_code="missing_note",
        action_key="skill_missing_note:trae:demo", targets=["demo"],
        message="调用 token=abc123secret 失败", next_actions=["补写便签"],
    )
    assert reopened["id"] == "E0001" and reopened["status"] == "open" and reopened["count"] == 3
    assert reopened["resolved_at"] == "" and reopened["resolution"] == ""


def test_record_reuses_existing_record_when_message_changes_for_same_action_key(tmp_path: Path) -> None:
    first = failures.record_failure(
        tmp_path, source="skills", operation="harvest", error_code="skill_harvest_conflict",
        action_key="skill_conflict:materialize:trae:demo", message="冲突已归档到 run-1",
    )
    second = failures.record_failure(
        tmp_path, source="skills", operation="harvest", error_code="skill_harvest_conflict",
        action_key="skill_conflict:materialize:trae:demo", message="冲突已归档到 run-2",
    )

    assert second["id"] == first["id"] and second["count"] == 2
    assert second["message"] == "冲突已归档到 run-2"
    assert failures.list_failures(tmp_path, source="skills")["total"] == 1

    # 历史遗留的同键重复记录：优先更新未关闭记录，并关闭其它重复项
    first_path = tmp_path / ".harness-cache" / "errors" / f"{first['id']}.json"
    legacy = json.loads(first_path.read_text(encoding="utf-8"))
    legacy["id"] = "E0099"
    legacy["message"] = "历史重复冲突记录"
    (first_path.parent / "E0099.json").write_text(
        json.dumps(legacy, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    third = failures.record_failure(
        tmp_path, source="skills", operation="harvest", error_code="skill_harvest_conflict",
        action_key="skill_conflict:materialize:trae:demo", message="冲突已归档到 run-3",
    )
    assert third["id"] in {first["id"], "E0099"} and third["count"] == 3
    open_items = failures.list_failures(tmp_path, source="skills")["items"]
    assert [item["id"] for item in open_items] == [third["id"]]


def test_list_filters_actions_and_ignore(tmp_path: Path) -> None:
    a = failures.record_failure(
        tmp_path, source="service", operation="sync", error_code="sync_failed",
        action_key="sync", category="model_fix", message="远端不可达",
    )
    b = failures.record_failure(
        tmp_path, source="skills", operation="harvest", error_code="conflict",
        action_key="skill_conflict:trae:demo", category="human_action", message="冲突待合并",
    )
    c = failures.record_failure(
        tmp_path, source="changes", operation="sync", error_code="missing_change_record",
        action_key="missing_record:harness/rules/R001.md", message="缺少变更记录",
    )
    listing = failures.list_failures(tmp_path, source="skills")
    assert [item["id"] for item in listing["items"]] == [b["id"]]
    assert failures.list_failures(tmp_path, category="human_action")["total"] == 1
    assert failures.list_failures(tmp_path, status="all")["total"] == 3

    assert failures.resolve_action_key(tmp_path, "sync", resolution="同步成功") == 1
    assert failures.show_failure(tmp_path, a["id"])["status"] == "resolved"
    assert failures.reconcile_actions(
        tmp_path, "missing_record:", [], resolution="记录已补齐"
    ) == 1
    assert failures.show_failure(tmp_path, c["id"])["status"] == "resolved"
    ignored = failures.ignore_failure(tmp_path, b["id"], by="user", resolution="人工确认忽略")
    assert ignored["status"] == "ignored"
    assert failures.open_summary(tmp_path)["total"] == 0

    with pytest.raises(failures.FailureError):
        failures.show_failure(tmp_path, "E9999")
    with pytest.raises(failures.FailureError):
        failures.show_failure(tmp_path, "../bad")


def test_desktop_status_and_readiness_surface_failures(
    vault_root: Path, app_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from server.vault import desktop

    monkeypatch.setattr(desktop, "detect_softwares", lambda: [])
    vault_root.mkdir(parents=True, exist_ok=True)
    rec = failures.record_failure(
        vault_root, source="skills", operation="harvest", error_code="skill_missing_change_note",
        action_key="skill_missing_note:trae:demo", category="model_fix",
        message="技能 demo 缺少变更便签", next_actions=["模型调用 skill_record_change 补写"],
    )
    config = desktop.DesktopConfig(
        mode=desktop.MODE_CLIENT, account="alice", local_root=str(vault_root), softwares=[],
    )
    snapshot = desktop.status_snapshot(config, query_tasks=False)
    assert snapshot["failures"]["open_total"] == 1
    assert snapshot["failures"]["items"][0]["id"] == rec["id"]
    checks = {item["id"]: item for item in desktop.readiness_checks(config, snapshot)}
    assert checks["failures"]["level"] == "error"
    assert checks["failures"]["action"] == "failures"
    assert rec["id"] in checks["failures"]["detail"]

    failures.resolve_failure(vault_root, rec["id"], resolution="已补写便签")
    snapshot_after = desktop.status_snapshot(config, query_tasks=False)
    assert snapshot_after["failures"]["open_total"] == 0
    checks_after = {item["id"]: item for item in desktop.readiness_checks(config, snapshot_after)}
    assert "failures" not in checks_after


def test_cli_error_commands_list_show_resolve_ignore(
    tmp_path: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from server.vault.cli import main

    vault = tmp_path / "vault"
    vault.mkdir()
    assert main(["login", "tester", "--local-root", str(vault)]) == 0
    capsys.readouterr()
    first = failures.record_failure(
        vault, source="skills", operation="harvest", error_code="skill_missing_change_note",
        action_key="skill_missing_note:trae:demo", message="技能 demo 缺少便签",
        next_actions=["调用 skill_record_change 补写"],
    )
    second = failures.record_failure(
        vault, source="service", operation="sync", error_code="sync_failed", message="同步失败",
        next_actions=["检查远端后重试"],
    )

    assert main(["error", "list", "--json"]) == 0
    listed = capsys.readouterr().out
    assert first["id"] in listed and second["id"] in listed
    assert main(["error", "show", first["id"]]) == 0
    shown = capsys.readouterr().out
    assert "skill_missing_change_note" in shown and "调用 skill_record_change 补写" in shown
    assert main(["error", "resolve", first["id"], "--resolution", "模型已补写"]) == 0
    assert "resolved" in capsys.readouterr().out
    assert main(["error", "ignore", second["id"], "--resolution", "确认忽略"]) == 0
    assert "ignored" in capsys.readouterr().out
    assert failures.list_failures(vault)["total"] == 0
    assert failures.list_failures(vault, status="all")["total"] == 2


def test_context_and_injection_show_open_failures_before_identity(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    rec = failures.record_failure(
        vault, source="skills", operation="harvest", error_code="skill_missing_change_note",
        action_key="skill_missing_note:trae:demo", category="model_fix",
        message="技能 demo 缺少变更便签", next_actions=["调用 skill_record_change 补写"],
    )
    payload = vault_context(vault)
    assert payload["failures"]["total"] == 1
    assert payload["counts"]["open_failures"] == 1
    markdown = payload["markdown"]
    assert "## 待处理失败" in markdown and rec["id"] in markdown
    assert markdown.index("## 待处理失败") < markdown.index("## 本体背景")

    injected = build_injection(vault, budget_chars=4000)
    assert "## 待处理失败" in injected and rec["id"] in injected
    assert "调用 skill_record_change 补写" in injected
    assert injected.index("## 待处理失败") < injected.index("## 资产索引")

    # 解决后不再出现在上下文与注入中
    failures.resolve_failure(vault, rec["id"], resolution="模型已补记")
    assert "待处理失败" not in vault_context(vault)["markdown"]
    assert "待处理失败" not in build_injection(vault, budget_chars=4000)