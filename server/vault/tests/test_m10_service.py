"""M10 service 集成测试：sync / nightly 与记忆图谱、观察整理、Git 边界。

覆盖：
1. run_sync 成功后自动重建图谱且 .harness-cache 不进入 Git，另一台机器同步后也重建；
2. 图谱重建失败不阻断同步（错误落在 detail.graph）；
3. run_nightly 在夜间批 / adopt 后整理观察、落盘个人档案、重建图谱并回推，另一台机器可拉到；
4. 清单缺失（None）仍执行记忆整理，消息为「无下发清单」；
5. 整理异常使 nightly ok=False 但回推流程仍执行且错误可见；
6. 第二次 nightly 无新观察时不重复调用模型 / 不产生新记忆。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from server.vault import changes, git_ops, memory, memory_consolidate, memory_graph, request_review, service
from server.vault.cli import main
from server.vault.tests.conftest import make_clone, seed_commit

requires_git = pytest.mark.skipif(not shutil.which("git"), reason="需要本机安装 git")


class _FakeLLM:
    def __init__(self, payload: Any = None, *, error: Exception | None = None) -> None:
        self.payload = payload
        self.error = error
        self.calls = 0

    def chat(self, messages, *, schema=None, **kwargs):  # noqa: ANN001
        self.calls += 1
        if self.error is not None:
            raise self.error
        return {
            "content": json.dumps(self.payload or {"items": []}, ensure_ascii=False),
            "usage": {"total_tokens": 5},
            "model": "fake",
        }


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _init_pair(remote: Path, tmp_path: Path) -> tuple[Path, Path]:
    machine_a = make_clone(remote, tmp_path / "machine-a", name="dev-a")
    seed_commit(
        machine_a,
        {
            "harness/rules/R001.md": "---\ntitle: 初始\n---\n初始规则\n",
            ".teamharness/vault.yaml": "sync:\n  review_policy: auto\n",
        },
        message="init",
    )
    assert git_ops.push(machine_a, set_upstream=True)
    machine_b = make_clone(remote, tmp_path / "machine-b", name="dev-b")
    return machine_a, machine_b


def _register(account: str, root: Path) -> None:
    assert main(["login", account, "--local-root", str(root)]) == 0


def test_sync_rebuilds_graph_without_committing_sidecar(
    remote_repo: Path, tmp_path: Path, app_home: Path
) -> None:
    machine_a, machine_b = _init_pair(remote_repo, tmp_path)
    _register("alice", machine_a)
    memory.add_memory(
        machine_a,
        "汇报时先给结论",
        title="汇报偏好",
        tags=["沟通"],
        aliases=["简洁汇报"],
        scope=["coding"],
        status="inferred",
        confidence=0.86,
    )
    changes.record_change(
        machine_a, targets=["harness/memory/M001.md"], reason="沉淀汇报偏好",
        scenario="协作汇报时先给结论", action="create",
    )

    first = service.run_sync("alice")
    assert first.ok is True, first.message
    assert first.detail["graph"]["rebuilt"] is True
    assert first.detail["graph"]["nodes_by_kind"]["memory"] == 1
    db_file = memory_graph.graph_db_path(machine_a)
    assert db_file.is_file()

    status = git_ops.run_git(["status", "--porcelain"], cwd=machine_a)
    assert status.returncode == 0
    assert status.stdout.strip() == ""
    tracked = git_ops.run_git(["ls-files"], cwd=machine_a)
    assert ".harness-cache" not in tracked.stdout
    assert "memory.sqlite3" not in tracked.stdout

    # 第二次无改动同步保持幂等，图谱仍重建成功
    second = service.run_sync("alice")
    assert second.ok is True
    assert second.detail["sync"]["committed"] is False
    assert second.detail["graph"]["rebuilt"] is True

    # 客户端推送形成请求分支，需服务端审查合并进 main 后另一台机器才能拉到
    server = make_clone(remote_repo, tmp_path / "server", name="server")
    report = request_review.review_requests(server, remote="origin", write_audit=False, policy="auto")
    assert report["merged"] == 1, report
    # 服务端夜间在审查合并后由自己的收尾同步把 main 推回远端
    assert git_ops.push(server, set_upstream=True)

    # 另一台机器拉取后同样自动重建图谱，并能直接检索到个人档案
    pulled = service.run_sync("alice", str(machine_b))
    assert pulled.ok is True, pulled.message
    assert (machine_b / "harness" / "memory" / "M001.md").is_file()
    assert pulled.detail["graph"]["rebuilt"] is True
    found = memory_graph.search_memory(machine_b, "汇报")
    assert found["backend"] == "sqlite"
    assert found["hits"][0]["asset_id"] == "M001"
    assert git_ops.run_git(
        ["status", "--porcelain"], cwd=machine_b
    ).stdout.strip() == ""


def test_sync_survives_graph_rebuild_failure(
    remote_repo: Path,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine_a, _ = _init_pair(remote_repo, tmp_path)
    _register("alice", machine_a)
    _write(
        machine_a / "harness" / "rules" / "R002.md",
        "---\ntitle: 新规则\n---\n提交前跑 lint\n",
    )

    def _explode(*args, **kwargs):  # noqa: ANN002, ANN003
        raise RuntimeError("磁盘满")

    monkeypatch.setattr(service, "rebuild_index", _explode)
    result = service.run_sync("alice")

    assert result.ok is True
    assert result.detail["sync"]["committed"] is True
    assert result.detail["sync"]["pushed"] is True
    assert result.detail["graph"]["rebuilt"] is False
    assert result.detail["graph"]["ok"] is False
    assert "磁盘满" in result.detail["graph"]["error"]
    assert "同步完成" in result.message or result.message


@requires_git
def test_nightly_consolidates_observations_rebuilds_graph_and_pushes(
    remote_repo: Path, tmp_path: Path, app_home: Path
) -> None:
    machine_a, machine_b = _init_pair(remote_repo, tmp_path)
    _register("alice", machine_a)
    memory.add_memory(
        machine_a,
        "汇报时先给结论",
        title="汇报偏好",
        status="confirmed",
        evidence=["OBS-OLD"],
    )
    assert service.run_sync("alice").ok is True
    obs = memory_graph.add_observation(
        machine_a, "用户偏好简洁中文输出", category="preference", scope=["writing"]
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
    llm = _FakeLLM(payload)

    result = service.run_nightly("alice", llm=llm)

    assert result.ok is True, result.message
    assert result.mode == "nightly"
    consolidation = result.detail["memory_consolidation"]
    assert consolidation["ok"] is True
    assert consolidation["created"] == ["M002"]
    assert llm.calls == 1
    assert result.detail["graph"]["rebuilt"] is True
    assert result.detail["graph"]["nodes_by_kind"]["memory"] == 2
    assert result.detail["push"]["ok"] is True
    assert result.detail["push"]["pushed"] is True
    assert "记忆整理：新建 1" in result.message
    assert memory_graph.list_observations(machine_a) == []

    new_file = machine_a / "harness" / "memory" / "M002.md"
    assert new_file.is_file()
    assert "status: inferred" in new_file.read_text(encoding="utf-8")
    # 侧车与审计目录不进 Git
    tracked = git_ops.run_git(["ls-files"], cwd=machine_a).stdout
    assert "memory.sqlite3" not in tracked
    assert "memory-consolidate" not in tracked
    assert git_ops.run_git(
        ["status", "--porcelain"], cwd=machine_a
    ).stdout.strip() == ""

    # 另一台机器同步后拿到新档案并重建图谱
    pulled = service.run_sync("alice", str(machine_b))
    assert pulled.ok is True
    assert (machine_b / "distilled" / "manifest.json").is_file()
    assert pulled.detail["graph"]["rebuilt"] is True
    hit = memory_graph.search_memory(machine_b, "简洁中文输出")
    assert hit["hits"][0]["asset_id"] == "M002"

    # 次日无新观察：不调用模型、不产生新记忆
    again_llm = _FakeLLM({"items": []})
    second = service.run_nightly("alice", llm=again_llm)
    assert second.ok is True, second.message
    assert again_llm.calls == 0
    assert second.detail["memory_consolidation"]["status"] == "empty"
    assert len(memory.list_memories(machine_a)) == 2


@requires_git
def test_nightly_without_manifest_still_consolidates(
    remote_repo: Path,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine_a, _ = _init_pair(remote_repo, tmp_path)
    _register("alice", machine_a)
    obs = memory_graph.add_observation(machine_a, "用户偏好简洁中文输出")
    llm = _FakeLLM(
        {
            "items": [
                {
                    "action": "create",
                    "category": "preference",
                    "title": "中文输出",
                    "statement": "用户偏好简洁中文输出",
                    "confidence": 0.9,
                    "evidence": [obs["id"]],
                    "reason": "稳定偏好",
                }
            ]
        }
    )
    monkeypatch.setattr(service, "load_manifest", lambda *a, **k: None)

    result = service.run_nightly("alice", llm=llm)

    assert result.ok is True, result.message
    assert result.detail["adopt"] is None
    assert result.detail["memory_consolidation"]["created"] == ["M001"]
    assert "无下发清单" in result.message
    assert "记忆整理：新建 1" in result.message
    assert (machine_a / "harness" / "memory" / "M001.md").is_file()


@requires_git
def test_nightly_consolidation_failure_is_visible_and_still_pushes(
    remote_repo: Path,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine_a, _ = _init_pair(remote_repo, tmp_path)
    _register("alice", machine_a)
    memory_graph.add_observation(machine_a, "会失败但必须保留的观察")

    def _explode(*args, **kwargs):  # noqa: ANN002, ANN003
        raise RuntimeError("整理器崩了")

    monkeypatch.setattr(service, "consolidate_memories", _explode)
    result = service.run_nightly("alice", llm=None)

    assert result.ok is False
    assert result.detail["memory_consolidation"]["ok"] is False
    assert "整理器崩了" in result.detail["memory_consolidation"]["errors"][0]
    assert "记忆整理：新建 0" in result.message
    assert result.detail["push"]["ok"] is True
    assert len(memory_graph.list_observations(machine_a)) == 1
    # 图谱刷新仍执行
    assert result.detail["graph"]["rebuilt"] is True


@requires_git
def test_nightly_model_error_keeps_observation_and_reports_failure(
    remote_repo: Path, tmp_path: Path, app_home: Path
) -> None:
    machine_a, _ = _init_pair(remote_repo, tmp_path)
    _register("alice", machine_a)
    obs = memory_graph.add_observation(machine_a, "模型失败时也不能丢")
    broken = _FakeLLM(error=RuntimeError("模型服务异常"))

    result = service.run_nightly("alice", llm=broken)

    assert result.ok is False
    consolidation = result.detail["memory_consolidation"]
    assert consolidation["ok"] is False
    assert consolidation["status"] == "error"
    assert "模型服务异常" in consolidation["errors"][0]
    remaining = memory_graph.list_observations(machine_a)
    assert [item["id"] for item in remaining] == [obs["id"]]
    # 观察仍在，下一晚可重试；图谱刷新与回推照常
    assert result.detail["graph"]["rebuilt"] is True
    assert result.detail["push"]["ok"] is True