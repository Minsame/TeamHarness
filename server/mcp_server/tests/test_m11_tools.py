"""M11 CLI 与 MCP 工具端到端测试。

覆盖 `harness asset add` / `rule feedback` / `audit`、context / inject / memory search
自动记录 surfaced，以及 MCP 的 asset_add / rule_feedback / rule_audit 与自动 surfaced。
每条主链重复两次并覆盖参数错误、未知事件、缺 vault 等异常场景。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from server.mcp_server.tools import TOOL_DEFINITIONS, execute_tool
from server.vault import rule_events
from server.vault.cli import main
from server.vault.layout import ensure_layout


@pytest.fixture
def vault_root(tmp_path: Path) -> Path:
    path = tmp_path / "vault"
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture
def app_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "apphome"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HARNESS_HOME", str(home))
    return home


def _run_json(
    capsys: pytest.CaptureFixture[str], argv: list[str], *, expected: int = 0
) -> Any:
    code = main(argv)
    captured = capsys.readouterr()
    assert code == expected, captured.err + captured.out
    return json.loads(captured.out) if captured.out.strip() else None


def _seed(root: Path, capsys: pytest.CaptureFixture[str] | None = None) -> None:
    ensure_layout(root, account="alice")
    if capsys is not None:
        assert main(["login", "alice", "--local-root", str(root)]) == 0
        capsys.readouterr()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_asset_add_and_validation(
    vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed(vault_root, capsys)
    base = ["--local-root", str(vault_root)]

    rule1 = _run_json(
        capsys,
        ["asset", "add", "rule", "发版前必须跑全量回归", "--title", "发版回归",
         "--tags", "release,testing", "--aliases", "回归,发布前测试",
         "--evidence", "conv-1", "--evidence-notes", "用户要求发版前跑回归",
         "--json", *base],
    )
    assert rule1["created"] is True
    assert rule1["qualified_id"] == "R001"
    assert rule1["path"] == "harness/rules/R001.md"

    rule2 = _run_json(
        capsys,
        ["asset", "add", "rule", "禁止直接推送到 main", "--title", "保护 main",
         "--json", *base],
    )
    assert rule2["qualified_id"] == "R002"

    # 重复正文返回已有资产
    dup = _run_json(
        capsys, ["asset", "add", "rule", "发版前必须跑全量回归", "--json", *base]
    )
    assert dup["created"] is False
    assert dup["qualified_id"] == "R001"

    # 文本模式两次
    assert main(["asset", "add", "memory", "用户偏好列表汇报", "--category", "preference", *base]) == 0
    out1 = capsys.readouterr().out
    assert "已写入资产：M001" in out1
    assert main(["asset", "add", "memory", "用户偏好列表汇报", *base]) == 0
    out2 = capsys.readouterr().out
    assert "已存在相同的资产：M001" in out2

    # 场景 + 踩坑两次
    scenario = _run_json(
        capsys,
        ["asset", "add", "scenario", "部署时缺依赖直接退出", "--project", "demo",
         "--trigger-context", "执行部署脚本", "--expected-behavior", "先检查依赖",
         "--json", *base],
    )
    assert scenario["qualified_id"] == "demo/S0001"
    gotcha = _run_json(
        capsys,
        ["asset", "add", "gotcha", "忘记检查依赖", "--project", "demo",
         "--scenario", "S0001", "--json", *base],
    )
    assert gotcha["qualified_id"] == "demo/G001"
    gotcha2 = _run_json(
        capsys,
        ["asset", "add", "gotcha", "第二个踩坑", "--project", "demo",
         "--scenario", "S0001", "--json", *base],
    )
    assert gotcha2["qualified_id"] == "demo/G002"

    # 异常：踩坑缺场景、场景不存在、项目非法
    bad = main(["asset", "add", "gotcha", "缺场景", "--project", "demo", *base])
    assert bad == 1
    assert "场景编号" in capsys.readouterr().err
    bad2 = main(
        ["asset", "add", "gotcha", "场景不存在", "--project", "demo", "--scenario", "S9999", *base]
    )
    assert bad2 == 1
    assert "场景不存在" in capsys.readouterr().err
    bad3 = main(["asset", "add", "rule", "缺目录", "--local-root", str(vault_root / "nope")])
    assert bad3 == 1
    assert "vault 目录不存在" in capsys.readouterr().err


def test_cli_rule_feedback_and_audit_twice(
    vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed(vault_root, capsys)
    base = ["--local-root", str(vault_root)]
    _run_json(capsys, ["asset", "add", "rule", "容易出错的规则", "--tags", "ops", "--json", *base])

    fb1 = _run_json(
        capsys,
        ["rule", "feedback", "R001", "applied", "--task-id", "t1", "--note", "第一次",
         "--source", "pytest", "--json", *base],
    )
    assert fb1["asset_id"] == "R001" and fb1["event"] == "applied" and fb1["source"] == "pytest"
    fb2 = _run_json(
        capsys,
        ["rule", "feedback", "R001", "failed", "--note", "第二次失败", "--json", *base],
    )
    assert fb2["event"] == "failed"

    # 文本模式
    assert main(["rule", "feedback", "R001", "success", "--note", "文本模式", *base]) == 0
    text = capsys.readouterr().out
    assert "已记录反馈：R001 success" in text and "文本模式" in text
    # 再失败一次，保证失败数 > 成功数且占比 > 0.5
    _run_json(capsys, ["rule", "feedback", "R001", "failed", "--note", "再次失败", "--json", *base])

    # 异常：非法备注字符 / 非法资产 ID / 缺 vault
    bad = main(["rule", "feedback", "R 001", "applied", *base])
    assert bad == 1
    assert "非法字符" in capsys.readouterr().err
    bad2 = main(
        ["rule", "feedback", "R001", "applied", "--local-root", str(vault_root / "nope")]
    )
    assert bad2 == 1

    # 两次审计：JSON 过滤 + 文本
    report = _run_json(capsys, ["audit", "--json", *base])
    assert report["ok"] is True
    item = next(it for it in report["assets"] if it["id"] == "R001")
    assert item["health"] == "review"
    assert "effect_failing" in item["reasons"]

    filtered = _run_json(capsys, ["audit", "--status", "ok", "--json", *base])
    assert filtered["counts"]["filtered_total"] == 0
    filtered2 = _run_json(capsys, ["audit", "--kind", "rule", "--status", "review", "--json", *base])
    assert filtered2["counts"]["filtered_total"] == 1

    assert main(["audit", "--limit", "5", *base]) == 0
    rendered = capsys.readouterr().out
    assert "资产健康度审计" in rendered and "R001" in rendered
    assert main(["audit", "--kind", "memory", *base]) == 0
    assert "没有需要关注的资产" in capsys.readouterr().out

    bad_audit = main(["audit", "--local-root", str(vault_root / "nope")])
    assert bad_audit == 1
    assert "vault 目录不存在" in capsys.readouterr().err


def test_cli_context_inject_and_memory_search_record_surfaced(
    vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed(vault_root, capsys)
    base = ["--local-root", str(vault_root)]
    _run_json(capsys, ["asset", "add", "rule", "发版前跑回归", "--tags", "release", "--json", *base])
    _run_json(
        capsys,
        ["asset", "add", "memory", "用户偏好列表汇报", "--category", "preference",
         "--tags", "沟通", "--json", *base],
    )

    assert main(["context", "--json", *base]) == 0
    ctx = json.loads(capsys.readouterr().out)
    assert ctx["index"]
    events1 = rule_events.list_events(vault_root, event="surfaced", source="cli.context")
    assert {item["asset_id"] for item in events1} == {"R001", "M001"}

    # 第二次 context / inject 继续各记一条（跨调用去重按 eid，不吞新调用）
    assert main(["context", "--json", *base]) == 0
    capsys.readouterr()
    context_events = rule_events.list_events(vault_root, event="surfaced", source="cli.context")
    assert len(context_events) == 4

    assert main(["inject", "--json", *base]) == 0
    inject_payload = json.loads(capsys.readouterr().out)
    assert "R001" in inject_payload["injection"]
    inject_events = rule_events.list_events(vault_root, event="surfaced", source="cli.inject")
    assert {item["asset_id"] for item in inject_events} == {"R001", "M001"}
    assert len(inject_events) == 2
    assert main(["inject", "--write", "--json", *base]) == 0
    written = json.loads(capsys.readouterr().out)
    assert Path(written["path"]).is_file()
    assert len(rule_events.list_events(vault_root, event="surfaced", source="cli.inject")) == 4

    # 文本 inject 模式
    assert main(["inject", *base]) == 0
    assert "R001" in capsys.readouterr().out

    # memory search 每次命中都记录 surfaced
    found = _run_json(capsys, ["memory", "search", "回归", "--json", *base])
    assert found["hits"] and found["hits"][0]["id"] == "R001"
    found2 = _run_json(capsys, ["memory", "search", "列表汇报", "--json", *base])
    assert any(hit["id"] == "M001" for hit in found2["hits"])
    search_events = rule_events.list_events(vault_root, event="surfaced", source="cli.memory_search")
    assert any(item["asset_id"] == "R001" for item in search_events)
    assert any(item["asset_id"] == "M001" for item in search_events)

    # 异常：context 查询非法时间
    bad = main(["context", "--since", "bad", *base])
    assert bad == 1
    assert "since" in capsys.readouterr().err or "时间" in capsys.readouterr().err


def test_cli_real_subprocess_entry(vault_root: Path, tmp_path: Path) -> None:
    """走真实进程入口 `python -m server.vault.cli`，验证环境变量与退出码。"""
    _seed(vault_root)
    env = os.environ.copy()
    env["HARNESS_HOME"] = str(tmp_path / "home")
    env["HARNESS_VAULT_ROOT"] = str(vault_root)
    env["PYTHONIOENCODING"] = "utf-8"

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "server.vault.cli", *args],
            cwd=Path(__file__).resolve().parents[3],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )

    login = run("login", "alice", "--local-root", str(vault_root))
    assert login.returncode == 0, login.stderr
    added = run("asset", "add", "rule", "子进程写入规则", "--json")
    assert added.returncode == 0, added.stderr
    assert json.loads(added.stdout)["qualified_id"] == "R001"
    added2 = run("asset", "add", "memory", "子进程写入档案", "--category", "profile", "--json")
    assert added2.returncode == 0, added2.stderr
    assert json.loads(added2.stdout)["qualified_id"] == "M001"

    fb = run("rule", "feedback", "R001", "success", "--note", "子进程", "--json")
    assert fb.returncode == 0, fb.stderr
    assert json.loads(fb.stdout)["event"] == "success"

    audit = run("audit", "--json")
    assert audit.returncode == 0, audit.stderr
    payload = json.loads(audit.stdout)
    assert payload["counts"]["total"] == 2

    ctx = run("context", "--json")
    assert ctx.returncode == 0, ctx.stderr
    ctx_events = rule_events.list_events(vault_root, event="surfaced", source="cli.context")
    assert {item["asset_id"] for item in ctx_events} == {"R001", "M001"}

    failed = run("asset", "add", "gotcha", "缺场景", "--project", "demo", "--json")
    assert failed.returncode == 1
    assert "场景编号" in failed.stderr


# ---------------------------------------------------------------------------
# MCP
# ---------------------------------------------------------------------------


def _def(name: str) -> dict[str, Any]:
    return next(tool for tool in TOOL_DEFINITIONS if tool["name"] == name)


def test_mcp_new_tool_definitions() -> None:
    assert _def("asset_add")["inputSchema"]["required"] == ["kind", "body"]
    assert _def("asset_add")["inputSchema"]["properties"]["kind"]["enum"] == [
        "rule", "gotcha", "scenario", "memory"
    ]
    assert _def("rule_feedback")["inputSchema"]["required"] == ["asset_id", "event"]
    assert _def("rule_audit")["inputSchema"]["properties"]["kind"]["type"] == "string"
    description = _def("get_context")["description"]
    assert "memory_search" in description and "asset_add" not in description


def test_mcp_asset_add_feedback_audit_roundtrip_twice(
    vault_root: Path, app_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(vault_root)
    monkeypatch.setenv("HARNESS_VAULT_ROOT", str(vault_root))

    added = execute_tool(
        None,
        "asset_add",
        {
            "kind": "rule",
            "body": "MCP 写入的规则",
            "tags": ["mcp", "ops"],
            "aliases": "MCP规则",
            "evidence": "conv-1",
            "evidence_notes": "用户在对话中确认",
            "confidence": 0.9,
        },
    )
    assert "error" not in added
    assert added["result"]["qualified_id"] == "R001"
    assert added["result"]["graph_refreshed"] is True

    dup = execute_tool(None, "asset_add", {"kind": "rule", "body": "MCP 写入的规则"})
    assert dup["result"]["created"] is False and dup["result"]["qualified_id"] == "R001"

    # 场景 + 踩坑（第二次写第二条踩坑）
    scenario = execute_tool(
        None,
        "asset_add",
        {
            "kind": "scenario",
            "body": "部署缺依赖",
            "project": "demo",
            "trigger_context": "部署",
            "expected_behavior": "报错清晰",
        },
    )
    assert scenario["result"]["qualified_id"] == "demo/S0001"
    gotcha = execute_tool(
        None,
        "asset_add",
        {"kind": "gotcha", "body": "忘记装依赖", "project": "demo", "scenario": "S0001"},
    )
    assert gotcha["result"]["qualified_id"] == "demo/G001"
    gotcha2 = execute_tool(
        None,
        "asset_add",
        {"kind": "gotcha", "body": "路径写错", "project": "demo", "scenario": "S0001"},
    )
    assert gotcha2["result"]["qualified_id"] == "demo/G002"

    # 个人档案含证据摘要
    profile = execute_tool(
        None,
        "asset_add",
        {
            "kind": "memory",
            "body": "用户偏好直接给结论",
            "category": "preference",
            "evidence": "OBS-1",
            "evidence_notes": "OBS-1: 多次要求",
        },
    )
    assert profile["result"]["qualified_id"] == "M001"

    # 参数 / 业务异常
    assert "error" in execute_tool(None, "asset_add", {"kind": "rule"})
    assert "error" in execute_tool(None, "asset_add", {"body": "缺类型"})
    err_gotcha = execute_tool(
        None, "asset_add", {"kind": "gotcha", "body": "缺场景", "project": "demo"}
    )
    assert "场景编号" in err_gotcha["error"]
    err_project = execute_tool(None, "asset_add", {"kind": "memory", "body": "带项目", "project": "demo"})
    assert "不支持项目" in err_project["error"]

    # 反馈两次：success + failed
    fb1 = execute_tool(
        None, "rule_feedback",
        {"asset_id": "R001", "event": "success", "task_id": "t1", "note": "有效"},
    )
    assert fb1["result"]["event"] == "success"
    fb2 = execute_tool(
        None, "rule_feedback", {"asset_id": "demo/G001", "event": "failed", "note": "仍然踩坑"}
    )
    assert fb2["result"]["asset_id"] == "demo/G001"
    fb3 = execute_tool(
        None, "rule_feedback", {"asset_id": "R001", "event": "failed", "note": "第二次失败"}
    )
    assert fb3["result"]["event"] == "failed"
    fb4 = execute_tool(
        None, "rule_feedback", {"asset_id": "R001", "event": "failed", "note": "第三次失败"}
    )
    assert fb4["result"]["event"] == "failed"
    assert "必须提供" in execute_tool(None, "rule_feedback", {"event": "applied"})["error"]
    assert "未知反馈事件" in execute_tool(
        None, "rule_feedback", {"asset_id": "R001", "event": "boom"}
    )["error"]
    assert "非法字符" in execute_tool(
        None, "rule_feedback", {"asset_id": "R 001", "event": "applied"}
    )["error"]

    report = execute_tool(None, "rule_audit", {"orphan_days": 99999, "review_days": 99999})
    assert "error" not in report
    items = {item["id"]: item for item in report["result"]["assets"]}
    assert items["R001"]["health"] == "review"
    assert "effect_failing" in items["R001"]["reasons"]
    assert report["result"]["counts"]["total"] == 5

    filtered = execute_tool(None, "rule_audit", {"kind": "gotcha", "orphan_days": 99999})
    assert {item["kind"] for item in filtered["result"]["assets"]} == {"gotcha"}
    filtered2 = execute_tool(None, "rule_audit", {"kind": "memory,scenario", "status": "ok"})
    assert all(item["kind"] in {"memory", "scenario"} for item in filtered2["result"]["assets"])
    assert "error" in execute_tool(None, "rule_audit", {"stale_days": "abc"})


def test_mcp_get_context_and_memory_search_record_surfaced(
    vault_root: Path, app_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(vault_root)
    monkeypatch.setenv("HARNESS_VAULT_ROOT", str(vault_root))
    execute_tool(None, "asset_add", {"kind": "rule", "body": "MCP 回归规则", "tags": ["release"]})
    execute_tool(
        None,
        "asset_add",
        {"kind": "memory", "body": "MCP 列表汇报偏好", "category": "preference", "tags": ["沟通"]},
    )

    first = execute_tool(None, "get_context", {"top_k": 10})
    assert "error" not in first
    assert first["result"]["index"]
    events = rule_events.list_events(vault_root, event="surfaced", source="mcp.get_context")
    assert {item["asset_id"] for item in events} == {"R001", "M001"}

    # 预算模式第二次
    budget = execute_tool(None, "get_context", {"top_k": 10, "budget_chars": 4000})
    assert "markdown" in budget["result"]
    assert len(rule_events.list_events(vault_root, event="surfaced", source="mcp.get_context")) >= 2

    # memory_search 两次不同关键词，命中资产写入 surfaced
    hit1 = execute_tool(None, "memory_search", {"query": "回归", "depth": 0})
    assert hit1["result"]["hits"]
    hit2 = execute_tool(None, "memory_search", {"query": "列表汇报", "depth": 0})
    assert any(item["id"] == "M001" for item in hit2["result"]["hits"])
    # 写入前两次事件与本次检索事件都可读
    search_events = rule_events.list_events(vault_root, event="surfaced", source="mcp.memory_search")
    assert any(item["asset_id"] == "R001" for item in search_events)
    assert any(item["asset_id"] == "M001" for item in search_events)

    # memory_search 无命中时不写空事件
    before = len(rule_events.list_events(vault_root, event="surfaced"))
    empty = execute_tool(None, "memory_search", {"query": "完全不存在zzz", "depth": 0})
    assert "error" not in empty
    assert len(rule_events.list_events(vault_root, event="surfaced")) == before


def test_mcp_tools_report_missing_vault(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HARNESS_HOME", str(tmp_path / "empty-home"))
    monkeypatch.delenv("HARNESS_VAULT_ROOT", raising=False)
    for name, args in (
        ("asset_add", {"kind": "rule", "body": "x"}),
        ("rule_feedback", {"asset_id": "R001", "event": "applied"}),
        ("rule_audit", {}),
    ):
        out = execute_tool(None, name, args)
        assert "error" in out
        assert out["error"]