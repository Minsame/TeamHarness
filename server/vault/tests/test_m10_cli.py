"""M10 CLI 端到端链路测试。

覆盖 `harness graph rebuild|status`、`harness memory add/list/search/entity/timeline/
remember/observations/consolidate/profile` 的正常、重复、异常与降级链路。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import server.vault.cli as cli_module
from server.vault import memory_graph
from server.vault.cli import main


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _seed(root: Path) -> None:
    _write(
        root / "harness" / "memory" / "M001.md",
        "---\n"
        "title: 汇报偏好\n"
        "category: preference\n"
        "tags: [沟通]\n"
        "aliases: [简洁汇报]\n"
        "related: [R001]\n"
        "status: inferred\n"
        "confidence: 0.86\n"
        "scope: [coding]\n"
        "valid_from: 2026-01-01\n"
        "evidence: [OBS-OLD]\n"
        "---\n"
        "汇报时先给结论\n",
    )
    _write(
        root / "projects" / "demo" / "rules" / "R001.md",
        "---\n"
        "title: 发布回归规则\n"
        "tags: [发布]\n"
        "---\n"
        "发布前必须跑一遍全量回归\n",
    )


def _login(root: Path) -> None:
    assert main(["login", "alice", "--local-root", str(root)]) == 0


class _FakeLLM:
    def __init__(self, payload: Any = None, *, error: Exception | None = None) -> None:
        self.payload = payload
        self.error = error
        self.calls = 0

    def chat(self, messages, *, schema=None, **kwargs):  # noqa: ANN001
        self.calls += 1
        if self.error is not None:
            raise self.error
        return {"content": json.dumps(self.payload, ensure_ascii=False)}


def _run_json(
    capsys: pytest.CaptureFixture[str], argv: list[str], *, expected: int = 0
) -> dict[str, Any]:
    code = main(argv)
    captured = capsys.readouterr()
    assert code == expected, captured.err + captured.out
    return json.loads(captured.out)


def test_graph_rebuild_status_and_auto_refresh_cli(
    vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed(vault_root)
    _login(vault_root)
    capsys.readouterr()

    first = _run_json(capsys, ["graph", "rebuild", "--json"])
    assert first["rebuilt"] is True
    assert first["nodes_by_kind"]["memory"] == 1
    assert first["db_path"].endswith("memory.sqlite3")
    # 第二次重建同样成功且计数一致
    second = _run_json(capsys, ["graph", "rebuild", "--json"])
    assert second["nodes"] == first["nodes"]
    assert second["edges"] == first["edges"]

    status = _run_json(capsys, ["graph", "status", "--json"])
    assert status["exists"] is True
    assert status["ok"] is True
    assert status["stale"] is False
    assert status["nodes"] == first["nodes"]

    # 文本输出模式
    assert main(["graph", "status"]) == 0
    text = capsys.readouterr().out
    assert "记忆图谱" in text
    assert "是否过期：否" in text

    _write(
        vault_root / "harness" / "memory" / "M002.md",
        "---\ntitle: 新偏好\ncategory: preference\n---\n用户偏好中文输出\n",
    )
    stale = _run_json(capsys, ["graph", "status", "--json"])
    assert stale["stale"] is True

    found = _run_json(capsys, ["memory", "search", "中文输出", "--json"])
    assert found["backend"] == "sqlite"
    assert found["hits"][0]["asset_id"] == "M002"
    healed = _run_json(capsys, ["graph", "status", "--json"])
    assert healed["stale"] is False
    assert healed["nodes"] > first["nodes"]


def test_memory_add_extended_fields_list_and_validation_cli(
    vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed(vault_root)
    _login(vault_root)
    capsys.readouterr()

    added = _run_json(
        capsys,
        [
            "memory",
            "add",
            "改动代码前先读现有实现",
            "--title",
            "改动前先读",
            "--category",
            "preference",
            "--tags",
            "coding,规范",
            "--aliases",
            "先读后改",
            "--related",
            "M001",
            "--scope",
            "coding,project:demo",
            "--status",
            "inferred",
            "--confidence",
            "0.88",
            "--valid-from",
            "2026-01-01",
            "--evidence",
            "OBS-1,OBS-2",
            "--supersedes",
            "M000",
            "--json",
        ],
    )
    assert added["created"] is True
    item = added
    assert item["asset_id"] == "M002"
    assert item["status"] == "inferred"
    assert item["confidence"] == 0.88
    assert item["scope"] == ["coding", "project:demo"]
    assert item["evidence"] == ["OBS-1", "OBS-2"]
    assert item["supersedes"] == ["M000"]
    raw = (vault_root / "harness" / "memory" / "M002.md").read_text(encoding="utf-8")
    assert "status: inferred" in raw and "supersedes:" in raw

    # 重复添加相同陈述：不新建、返回已有条目
    duplicate = _run_json(
        capsys, ["memory", "add", "改动代码前先读现有实现", "--json"]
    )
    assert duplicate["created"] is False
    assert duplicate["asset_id"] == "M002"

    listed = _run_json(capsys, ["memory", "list", "--json"])
    assert len(listed["items"]) == 2
    # 文本输出带状态 / 范围 / 有效期信息
    assert main(["memory", "list"]) == 0
    text = capsys.readouterr().out
    assert "推断" in text
    assert "范围：coding、project:demo" in text

    filtered = _run_json(
        capsys, ["memory", "list", "--category", "profile", "--json"]
    )
    assert filtered["items"] == []

    # argparse 层拒绝非法枚举
    with pytest.raises(SystemExit):
        main(["memory", "add", "非法状态", "--status", "weird"])


def test_cli_remember_observations_search_profile_timeline_and_no_llm_consolidate(
    vault_root: Path, app_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed(vault_root)
    _login(vault_root)
    capsys.readouterr()

    obs1 = _run_json(
        capsys,
        [
            "memory",
            "remember",
            "汇报时先给结论",
            "--category",
            "preference",
            "--scope",
            "coding",
            "--evidence",
            "conv-1",
            "--json",
        ],
    )
    assert obs1["status"] == "pending"
    assert obs1["scope"] == ["coding"]
    obs2 = _run_json(
        capsys,
        ["memory", "remember", "用户偏好简洁中文输出", "--json"],
    )
    observations = _run_json(capsys, ["memory", "observations", "--json"])
    assert {item["id"] for item in observations["items"]} == {obs1["id"], obs2["id"]}

    # 观察只在侧车，不进图谱正文检索（需要夜间整理）
    assert main(["memory", "observations"]) == 0
    assert obs1["id"] in capsys.readouterr().out

    search = _run_json(capsys, ["memory", "search", "汇报", "--depth", "1", "--json"])
    assert search["hits"][0]["asset_id"] == "M001"
    assert "R001" in {hit["asset_id"] for hit in search["hits"]}

    entity = _run_json(capsys, ["memory", "entity", "简洁汇报", "--json"])
    assert entity["found"] is True
    assert entity["matches"][0]["asset_id"] == "M001"
    assert any(node["asset_id"] == "R001" for node in entity["nodes"])

    assert main(["memory", "entity", "M001"]) == 0
    entity_text = capsys.readouterr().out
    assert "实体：M001" in entity_text
    assert "汇报偏好" in entity_text

    timeline = _run_json(capsys, ["memory", "timeline", "M001", "--json"])
    assert timeline["found"] is True
    assert any(event["type"] == "node" for event in timeline["events"])
    assert any(event["type"] == "edge" for event in timeline["events"])

    profile = _run_json(capsys, ["memory", "profile", "汇报", "--json"])
    assert profile["items"][0]["asset_id"] == "M001"
    assert "R001" in {rule["asset_id"] for rule in profile["related_rules"]}

    # 无模型整理：可确定性合并的那条入证据，另一条仍待模型
    result = _run_json(capsys, ["memory", "consolidate", "--no-llm", "--json"])
    assert result["status"] == "skipped"
    assert result["updated"] == ["M001"]
    assert result["needs_llm"] == [obs2["id"]]
    saved = _run_json(capsys, ["memory", "list", "--json"])["items"][0]
    assert saved["evidence"] == ["OBS-OLD", obs1["id"]]
    # 合并后观察成为记忆条目的证据，时间线上可见
    timeline_after = _run_json(capsys, ["memory", "timeline", "M001", "--json"])
    assert any(event["type"] == "observation" for event in timeline_after["events"])
    remaining = _run_json(capsys, ["memory", "observations", "--json"])
    assert [item["id"] for item in remaining["items"]] == [obs2["id"]]

    # 再跑一次不重复合并
    again = _run_json(capsys, ["memory", "consolidate", "--no-llm", "--json"])
    assert again["updated"] == []
    assert again["needs_llm"] == [obs2["id"]]


def test_cli_consolidate_with_fake_llm_dry_run_then_write(
    vault_root: Path,
    app_home: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(vault_root)
    _login(vault_root)
    capsys.readouterr()
    obs = _run_json(
        capsys,
        ["memory", "remember", "用户偏好简洁中文输出", "--json"],
    )
    payload = {
        "items": [
            {
                "action": "create",
                "category": "preference",
                "title": "中文输出",
                "statement": "用户偏好简洁中文输出",
                "confidence": 0.9,
                "scope": ["writing"],
                "evidence": [obs["id"]],
                "reason": "稳定偏好",
            }
        ]
    }
    fake = _FakeLLM(payload)
    monkeypatch.setattr(cli_module, "_try_build_llm", lambda: (fake, "使用测试模型"))

    # dry-run：给计划、不落盘、不消费观察
    dry = _run_json(capsys, ["memory", "consolidate", "--dry-run", "--json"])
    assert dry["dry_run"] is True
    assert dry["planned"] == payload["items"]
    assert fake.calls == 1
    assert (vault_root / "harness" / "memory" / "M002.md").exists() is False
    assert _run_json(capsys, ["memory", "observations", "--json"])["total"] == 1
    assert not (vault_root / "distilled" / "memory-consolidate").exists()

    # 正式运行：新建档案、消费观察、重建图谱并可检索/画像/时间线
    done = _run_json(capsys, ["memory", "consolidate", "--json"])
    assert done["ok"] is True
    assert done["created"] == ["M002"]
    assert fake.calls == 2
    assert _run_json(capsys, ["memory", "observations", "--json"])["total"] == 0

    found = _run_json(capsys, ["memory", "search", "简洁中文", "--json"])
    assert found["hits"][0]["asset_id"] == "M002"
    assert found["hits"][0]["status"] == "inferred"
    profile = _run_json(capsys, ["memory", "profile", "--json"])
    assert "M002" in {item["asset_id"] for item in profile["items"]}
    timeline = _run_json(capsys, ["memory", "timeline", "M002", "--json"])
    assert any(event["type"] == "observation" for event in timeline["events"])
    status = _run_json(capsys, ["graph", "status", "--json"])
    assert status["nodes_by_kind"]["memory"] == 2


def test_cli_memory_error_paths_and_corrupt_graph_recovery(
    vault_root: Path,
    app_home: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 未登录：结构化错误 + 退出码 1
    assert main(["memory", "search", "abc"]) == 1
    assert "尚未登录" in capsys.readouterr().err
    assert main(["graph", "status"]) == 1
    assert "尚未登录" in capsys.readouterr().err

    _seed(vault_root)
    _login(vault_root)
    capsys.readouterr()

    # 图谱缺失：status 文本提示未建立（返回 0），首次查询自动建库
    assert main(["graph", "status"]) == 0
    assert "尚未建立" in capsys.readouterr().out

    # 空实体 / 空时间线 / 空观察文本
    assert main(["memory", "entity", "  "]) == 1
    err = capsys.readouterr().err
    assert "实体" in err
    assert main(["memory", "timeline", "  "]) == 1
    capsys.readouterr()
    assert main(["memory", "remember", "   "]) == 1
    capsys.readouterr()
    assert main(["memory", "entity", "完全不存在XYZ"]) == 0
    assert "未找到实体" in capsys.readouterr().out
    assert main(["memory", "timeline", "完全不存在XYZ"]) == 0
    assert "没有找到" in capsys.readouterr().out

    # 图谱损坏：status 报异常，首次查询自动隔离重建
    db_file = memory_graph.graph_db_path(vault_root)
    db_file.parent.mkdir(parents=True, exist_ok=True)
    db_file.write_bytes(b"broken-sqlite" * 20)
    assert main(["graph", "status", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False
    found = _run_json(capsys, ["memory", "search", "汇报", "--json"])
    assert found["backend"] == "sqlite"
    assert found["hits"][0]["asset_id"] == "M001"
    assert _run_json(capsys, ["graph", "status", "--json"])["ok"] is True

    # 模型异常时 consolidate --json 返回 1 且保留观察
    obs = _run_json(capsys, ["memory", "remember", "模型失败也要保留的观察", "--json"])
    broken = _FakeLLM(error=RuntimeError("模型不可用"))
    monkeypatch.setattr(cli_module, "_try_build_llm", lambda: (broken, "测试"))
    failed = _run_json(capsys, ["memory", "consolidate", "--json"], expected=1)
    assert failed["ok"] is False
    assert "模型不可用" in failed["errors"][0]
    assert _run_json(capsys, ["memory", "observations", "--json"])["items"][0]["id"] == obs["id"]

    # 无观察时 --no-llm 正常返回 empty
    ok = _run_json(capsys, ["memory", "consolidate", "--no-llm", "--json"])
    assert ok["status"] == "skipped"
    assert ok["needs_llm"] == [obs["id"]]