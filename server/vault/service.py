"""独立后台同步服务：不依赖任何 coding 软件，只操作 vault 这个 Git 仓库。

两种模式：
- sync：每天开机登录后跑一次——提交本机规则/踩坑改动 → 拉取 → 裁决 → 推送。
- nightly：服务端每天定时跑一次——拉取 → 夜间批分析 → 合入清单 → 回推。

计划任务由 Windows 任务计划程序（schtasks）注册，用 pythonw 启动不弹控制台窗口；
每次运行结果写入机关目录的 logs/service.log 与 service/last-run.json。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from server.vault import changes, contribution, failures, git_ops, request_review, skill_versions, skills
from server.vault.bootstrap import default_local_root
from server.vault.manifest import MANIFEST_RELPATH, adopt, load_manifest
from server.vault.memory_consolidate import consolidate_memories
from server.vault.memory_graph import rebuild_index
from server.vault.nightly import run_batch
from server.vault.paths import app_home
from server.vault.profile import get_active_account, load_profile
from server.vault.sync import sync

MODE_SYNC = "sync"
MODE_NIGHTLY = "nightly"
MODES = (MODE_SYNC, MODE_NIGHTLY)

SYNC_TASK_NAME = "HarnessVaultSync"
NIGHTLY_TASK_NAME = "HarnessVaultNightly"

DEFAULT_NIGHTLY_AT = "03:00"
DEFAULT_SYNC_DELAY_SECONDS = 60
PLATFORM_ENV_FILENAME = "platform.env"
PLATFORM_TOKEN_KEYS = ("GITEE_TOKEN", "GITHUB_TOKEN")

# 「本地仓库没有配置远端」不是错误：单机也能跑分析，只是没有可推拉的对象
_NO_REMOTE_MARK = "没有配置远端"


class ServiceError(RuntimeError):
    """服务层可直接展示给用户的错误。"""


@dataclass
class ServiceResult:
    """一次后台执行的最终结果。"""

    ok: bool = False
    mode: str = MODE_SYNC
    message: str = ""
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "mode": self.mode,
            "message": self.message,
            "detail": self.detail,
        }


@dataclass
class TaskResult:
    """计划任务操作（安装 / 卸载 / 查询）的结果。"""

    ok: bool = False
    action: str = ""
    task_name: str = ""
    message: str = ""
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "action": self.action,
            "task_name": self.task_name,
            "message": self.message,
            "detail": self.detail,
        }


# ---------------------------------------------------------------------------
# 路径与日志
# ---------------------------------------------------------------------------


def log_path() -> Path:
    """后台运行日志（pythonw 下没有控制台，只能落文件）。"""
    return app_home() / "logs" / "service.log"


def last_run_path() -> Path:
    """最近一次运行结果的 JSON，供 `service status` 展示。"""
    return app_home() / "service" / "last-run.json"


def _append_log(line: str) -> None:
    """追加一行日志；写失败不影响主流程。"""
    try:
        target = log_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(target, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"{stamp} {line.rstrip()}\n")
    except OSError:
        pass


def _save_last_run(result: ServiceResult) -> None:
    """记录最近一次运行结果；写失败不影响主流程。"""
    try:
        target = last_run_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "at": datetime.now().isoformat(timespec="seconds"),
            **result.to_dict(),
        }
        target.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        pass


def last_run() -> dict[str, Any] | None:
    """读取最近一次运行结果；没有或损坏返回 None。"""
    target = last_run_path()
    if not target.is_file():
        return None
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


# ---------------------------------------------------------------------------
# 环境文件与模型
# ---------------------------------------------------------------------------


def platform_env_path() -> Path:
    """桌面客户端保存平台令牌的本地环境文件（不进入金库）。"""
    return app_home() / PLATFORM_ENV_FILENAME


def apply_env_file(
    path: Path | str,
    *,
    overwrite: bool = False,
    allowed_keys: Sequence[str] | None = None,
) -> int:
    """把 KEY=VALUE 形式的环境文件读入 os.environ。

    默认已存在的环境变量不覆盖；overwrite=True 时用文件值覆盖。
    返回实际写入的键数量。
    """
    target = Path(path)
    if not target.is_file():
        raise ServiceError(f"环境文件不存在：{target}")
    try:
        content = target.read_text(encoding="utf-8").lstrip("\ufeff")
    except (OSError, UnicodeDecodeError) as exc:
        raise ServiceError(f"环境文件读取失败：{target}：{exc}") from exc
    allowed = set(allowed_keys) if allowed_keys is not None else None
    applied = 0
    for raw in content.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not key or (allowed is not None and key not in allowed):
            continue
        if key in os.environ and not overwrite:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        os.environ[key] = value
        applied += 1
    return applied


def apply_platform_env(path: Path | str | None = None) -> int:
    """加载桌面设置页保存的平台令牌；文件不存在视为未配置。"""
    target = Path(path) if path is not None else platform_env_path()
    if not target.is_file():
        return 0
    return apply_env_file(target, overwrite=True, allowed_keys=PLATFORM_TOKEN_KEYS)


def try_build_llm() -> tuple[object | None, str]:
    """按环境变量构造 LLM 客户端；没配置时返回 (None, 原因)。"""
    try:
        from server.distill_personal.llm_provider import create_llm_provider

        provider = create_llm_provider()
    except Exception as exc:  # noqa: BLE001 - 配置错误不该让整条命令崩掉
        return None, f"模型初始化失败：{exc}"
    if not getattr(provider, "base_url", ""):
        return None, "未配置 LLM_BASE_URL，本次只做确定性预筛"
    return provider, ""


# ---------------------------------------------------------------------------
# 仓库定位
# ---------------------------------------------------------------------------


def resolve_root(account: str = "", local_root: str = "") -> Path:
    """按显式账号 / 激活账号定位 vault 目录；定位不到抛 ServiceError。"""
    name = (account or "").strip() or (get_active_account() or "")
    if not name:
        raise ServiceError("尚未登录任何账号，请先执行：harness login <账号>")
    profile = load_profile(name)
    if profile is None:
        raise ServiceError(f"账号 {name} 没有 profile 记录")
    root = Path(local_root) if local_root else Path(
        profile.local_root or default_local_root(name)
    )
    if not root.is_dir():
        raise ServiceError(f"vault 目录不存在：{root}（请先 bootstrap）")
    return root


# ---------------------------------------------------------------------------
# 一次执行：sync / nightly
# ---------------------------------------------------------------------------


def run_sync(
    account: str = "",
    local_root: str = "",
    *,
    remote: str = "origin",
    branch: str = "",
    push_enabled: bool = True,
    contribution_mode: str = "",
    fork_url: str = "",
    contributor_account: str = "",
    push_remote: str = "",
    push_branch: str = "",
    softwares: list[str] | None = None,
) -> ServiceResult:
    """执行一次同步（自动回传有便签技能 → 提交本机改动 → 拉取裁决 → 推送）。"""
    try:
        root = resolve_root(account, local_root)
    except ServiceError as exc:
        return ServiceResult(ok=False, mode=MODE_SYNC, message=str(exc))

    name = (account or "").strip() or (get_active_account() or "")
    profile = load_profile(name)
    if profile is None:
        return ServiceResult(ok=False, mode=MODE_SYNC, message=f"账号 {name} 没有 profile 记录")
    upstream_url = profile.vault_url or git_ops.remote_url(root, remote=remote)
    fork_resolved = ""
    try:
        mode = contribution.normalize_mode(
            contribution_mode or str(profile.extras.get("contribution_mode") or "")
        )
        req_branch = contribution.request_branch(profile.device_id)
        target_remote = push_remote or remote
        target_branch = push_branch or req_branch
        contributor = contributor_account or str(profile.extras.get("contributor_account") or "")
        if mode == contribution.MODE_FORK and not push_remote:
            fork_resolved = (
                fork_url or str(profile.extras.get("fork_url") or "")
                or contribution.derive_fork_url(upstream_url, contributor)
            )
            if not contribution.ensure_fork_remote(root, fork_resolved, remote="fork"):
                raise contribution.ContributionError(f"配置 Fork 远端失败：{fork_resolved}")
            target_remote = "fork"
    except contribution.ContributionError as exc:
        return ServiceResult(
            ok=False, mode=MODE_SYNC, message=str(exc), detail={"root": str(root)}
        )

    harvest_detail: dict[str, Any] = {}
    try:
        from server.vault.pipeline import StageContext, run_stage

        harvest_detail = _auto_harvest_skills(root, softwares or [])
        dirty_before = git_ops.worktree_paths(root)
        pending_scan = skills.pending_harvest(root, softwares=softwares or [])
        result = run_stage(
            root,
            "sync",
            ctx=StageContext(root=root),
            remote=remote,
            branch=branch,
            push_enabled=push_enabled,
            push_remote=target_remote,
            push_branch=target_branch,
        )
        version_detail = _refresh_skill_versions(root)
    except Exception as exc:  # noqa: BLE001 - 后台任务不能把 traceback 抛到无人看的地方
        tb = traceback.format_exc(limit=8)
        _append_log(f"[sync] traceback:\n{tb}")
        failures.record_failure(
            root, source="service", operation="sync", error_code="sync_failed",
            category="model_fix", action_key="sync", retryable=True,
            message=f"同步异常：{exc}",
            next_actions=["查看 harness error show 对应错误详情并修复后重试同步"],
            details={"error": type(exc).__name__, "traceback": tb},
        )
        return ServiceResult(
            ok=False,
            mode=MODE_SYNC,
            message=f"同步异常：{exc}",
            detail={"root": str(root), "skill_harvest": harvest_detail, "traceback": tb},
        )

    message = result.message or ("同步完成" if result.ok else "同步未完成")
    patch: dict[str, Any] = {
        "mode": mode,
        "device_id": profile.device_id,
        "request_branch": target_branch,
        "push_remote": target_remote,
        "upstream_url": upstream_url,
    }
    if mode == contribution.MODE_FORK:
        patch["fork_url"] = fork_resolved or git_ops.remote_url(root, remote="fork")
    pr_url = ""
    if result.ok and target_branch.startswith(contribution.REQUEST_PREFIX):
        pr_fork_url = fork_resolved if mode == contribution.MODE_FORK else upstream_url
        if pr_fork_url:
            pr = contribution.ensure_pull_request(
                upstream_url, pr_fork_url, target_branch,
                contributor=contributor or profile.device_id,
                title=f"vault: 来自 {contributor or profile.device_id} 的同步请求",
                body=f"来源设备：{profile.device_id}\n请求分支：{target_branch}",
            )
            patch["pull_request"] = pr
            pr_url = str(pr.get("url") or "")
            if pr.get("created"):
                message += f"；已创建 PR：{pr_url}"
            elif pr.get("existing"):
                message += f"；已有开放 PR：{pr_url}"
            else:
                message += (
                    f"；PR 未自动创建：{pr.get('reason', '')}"
                    f"；手动创建：{pr.get('manual_url', '')}"
                )
    elif mode == contribution.MODE_FORK and fork_resolved:
        patch["manual_url"] = contribution.manual_pr_url(
            upstream_url, fork_resolved, target_branch
        )
    detail: dict[str, Any] = {
        "root": str(root), "sync": result.to_dict(), "contribution": patch,
        "skill_harvest": harvest_detail, "skill_versions": version_detail,
    }
    if harvest_detail.get("imported"):
        message += f"；同步前自动回传 {len(harvest_detail['imported'])} 个技能修改"
    if not pending_scan.get("ok"):
        detail["pending_skill_changes"] = {"ok": False, "message": pending_scan.get("message", ""), "pending": []}
    elif pending_scan.get("pending"):
        detail["pending_skill_changes"] = {
            "ok": True,
            "count": len(pending_scan["pending"]),
            "items": [
                {"name": item["name"], "tool": item["tool"], "files": [f["vault_rel"] for f in item["files"]]}
                for item in pending_scan["pending"]
            ],
        }
        message += (
            f"；检测到 {len(pending_scan['pending'])} 个工具侧技能修改尚未回传"
            "（已记录失败，等待模型补写变更便签或解决冲突）"
        )
    missing_records = changes.missing_for_paths(root, dirty_before)
    if missing_records:
        detail["missing_change_records"] = missing_records
        message += f"；{len(missing_records)} 项资产改动缺少变更记录（服务端审核会拒绝，已记录失败等待模型补记）"
        for raw_path in missing_records:
            path = str(raw_path or "").strip()
            if not path:
                continue
            failures.record_failure(
                root, source="changes", operation="sync", error_code="missing_change_record",
                category="model_fix", action_key=f"missing_record:{path}", targets=[path],
                message=f"资产改动缺少变更记录：{path}",
                next_actions=["模型补调 change_record / harness change record 记录原因和触发场景后重新同步"],
                details={"path": path},
            )
    active_missing = {f"missing_record:{str(path).strip()}" for path in missing_records if str(path).strip()}
    failures.reconcile_actions(root, "missing_record:", active_missing, resolution="资产改动已补齐变更记录")
    if result.ok:
        failures.resolve_action_key(root, "sync", resolution="同步成功")
        detail["graph"] = _refresh_graph(root)
    else:
        failures.record_failure(
            root, source="service", operation="sync", error_code="sync_failed",
            category="model_fix", action_key="sync", retryable=True,
            message=result.message or "同步未完成",
            next_actions=["查看 harness error show 对应错误详情并修复后重试同步"],
            details=result.to_dict(),
        )
    return ServiceResult(
        ok=result.ok,
        mode=MODE_SYNC,
        message=message,
        detail=detail,
    )


def _auto_harvest_skills(root: Path, softwares: list[str]) -> dict[str, Any]:
    """同步前自动回传带模型便签的技能修改；扫描异常写入失败收件箱后继续同步。"""
    try:
        result = skills.harvest_skill_changes(root, softwares=softwares)
    except Exception as exc:  # noqa: BLE001 - 单点技能扫描失败不能阻断主同步
        failures.record_failure(
            root, source="skills", operation="sync_harvest", error_code="skill_harvest_scan_failed",
            category="model_fix", action_key="skill_harvest", retryable=True,
            message=f"同步前扫描工具侧技能修改失败：{exc}",
            next_actions=["执行 harness skill pending 查看扫描错误，修复后重新同步"],
            details={"error": type(exc).__name__},
        )
        return {"ok": False, "message": str(exc), "imported": [], "failures": []}
    failures.resolve_action_key(root, "skill_harvest", resolution="技能扫描恢复正常")
    return {
        "ok": bool(result.get("ok")),
        "message": result.get("message", ""),
        "imported": result.get("imported", []),
        "conflicts": result.get("conflicts", []),
        "missing_records": result.get("missing_records", []),
        "failures": result.get("failures", []),
    }


def _refresh_skill_versions(root: Path) -> dict[str, Any]:
    """刷新技能版本缓存供上下文注入读取；失败写入日志和失败收件箱，不阻断同步。"""
    try:
        report = skill_versions.refresh_version_cache(root)
        summary = skill_versions.version_summary(report)
        try:
            failures.resolve_action_key(root, "skill_version_scan", resolution="技能版本扫描恢复正常")
        except Exception as ledger_exc:  # noqa: BLE001 - 台账异常不能把成功当失败
            _append_log(f"[failures] resolve_failed {ledger_exc}")
        return {
            "ok": True,
            "counts": report.get("counts") or {},
            "issues": len(summary.get("skills") or []),
            "duplicates": len(report.get("duplicates") or []),
        }
    except Exception as exc:  # noqa: BLE001 - 版本缓存失败不能掩盖同步结果
        _append_log(f"[skill_versions] refresh_failed {exc}")
        try:
            failures.record_failure(
                root, source="skills", operation="version_scan",
                error_code="skill_version_scan_failed", category="auto_retry",
                action_key="skill_version_scan", retryable=True,
                message=f"技能版本扫描失败：{exc}",
                next_actions=["执行 harness skill versions 查看错误，修复后重新同步"],
                details={"error": type(exc).__name__},
            )
        except Exception as ledger_exc:  # noqa: BLE001 - 台账自身失败只写日志
            _append_log(f"[failures] record_failed {ledger_exc}")
        return {"ok": False, "error": str(exc), "counts": {}, "issues": 0, "duplicates": 0}


def _refresh_graph(root: Path) -> dict[str, Any]:
    """同步/合入后重建派生图谱；失败写入失败收件箱，不阻断 Git 同步。"""
    try:
        index = rebuild_index(root)
        failures.resolve_action_key(root, "memory_graph", resolution="图谱重建成功")
        return index
    except Exception as exc:  # noqa: BLE001 - 派生索引失败不能掩盖同步结果
        _append_log(f"[graph] rebuild_failed {exc}")
        try:
            failures.record_failure(
                root, source="memory_graph", operation="rebuild", error_code="graph_rebuild_failed",
                category="model_fix", action_key="memory_graph", retryable=True,
                message=f"派生图谱重建失败：{exc}",
                next_actions=["查看 harness error show 对应错误详情并修复后重新同步"],
                details={"error": type(exc).__name__},
            )
        except Exception as ledger_exc:  # noqa: BLE001 - 错误台账自身失败只写日志
            _append_log(f"[failures] record_failed {ledger_exc}")
        return {"rebuilt": False, "ok": False, "error": str(exc)}


def _is_no_remote(message: str) -> bool:
    return _NO_REMOTE_MARK in (message or "")


def run_nightly(
    account: str = "",
    local_root: str = "",
    *,
    llm: Any | None = None,
    force: bool = False,
    remote: str = "origin",
    now: datetime | None = None,
) -> ServiceResult:
    """服务端夜间任务：拉取 → 夜间批分析 → 合入清单 → 回推。"""
    try:
        root = resolve_root(account, local_root)
    except ServiceError as exc:
        return ServiceResult(ok=False, mode=MODE_NIGHTLY, message=str(exc))

    detail: dict[str, Any] = {"root": str(root)}
    from server.vault.pipeline import StageContext, run_stage

    stage_ctx = StageContext(root=root, llm=llm, now=now)

    try:
        pre = run_stage(root, "sync", ctx=stage_ctx, remote=remote, push_enabled=False)
    except Exception as exc:  # noqa: BLE001 - 拉取异常转成可读失败结果
        return ServiceResult(
            ok=False,
            mode=MODE_NIGHTLY,
            message=f"拉取失败：{exc}",
            detail=detail,
        )
    detail["pull"] = pre.to_dict()
    if not pre.ok and not _is_no_remote(pre.message):
        return ServiceResult(
            ok=False,
            mode=MODE_NIGHTLY,
            message=f"拉取失败：{pre.message}",
            detail=detail,
        )

    try:
        review = request_review.review_requests(
            root, remote=remote, upstream_url=git_ops.remote_url(root, remote=remote)
        )
    except Exception as exc:  # noqa: BLE001 - 请求审查异常要可见，但不让夜间任务崩掉
        _append_log(f"[request_review] failed {exc}")
        review = {"ok": False, "message": f"请求审查异常：{exc}", "outcomes": []}
    if review.get("ok") is False:
        failures.record_failure(
            root, source="request_review", operation="nightly", error_code="request_review_failed",
            category="model_fix", action_key="request_review", retryable=True,
            message=str(review.get("message") or "服务端请求审查失败"),
            next_actions=["查看 harness error show 对应错误详情并在下一次夜间核查时重试"],
            details={"outcomes": review.get("outcomes", [])},
        )
    else:
        failures.resolve_action_key(root, "request_review", resolution="请求审查成功")
    detail["request_review"] = review

    try:
        batch = run_stage(root, "distill", ctx=stage_ctx, force=force, write=True)
    except Exception as exc:  # noqa: BLE001
        return ServiceResult(
            ok=False,
            mode=MODE_NIGHTLY,
            message=f"夜间批失败：{exc}",
            detail=detail,
        )
    detail["batch"] = batch.to_report()

    try:
        manifest = load_manifest(root / MANIFEST_RELPATH)
    except ValueError as exc:
        return ServiceResult(
            ok=False,
            mode=MODE_NIGHTLY,
            message=f"清单损坏：{exc}",
            detail=detail,
        )

    adopted = None
    if manifest is None:
        detail["adopt"] = None
    else:
        adopted = adopt(root, manifest)
        detail["adopt"] = adopted.to_dict()

    try:
        validation = run_stage(root, "validate", ctx=stage_ctx, write=True)
    except Exception as exc:  # noqa: BLE001 - 验收失败要可见，但不让 traceback 丢给后台
        _append_log(f"[validation] failed {exc}")
        validation = {
            "ok": False,
            "status": "error",
            "reason": str(exc),
            "stats": {},
            "results": [],
        }
    detail["validation"] = validation

    try:
        consolidation = consolidate_memories(root, llm=llm, write=True, now=now)
    except Exception as exc:  # noqa: BLE001 - 整理失败要可见，但不让 traceback 丢给后台
        _append_log(f"[memory_consolidate] failed {exc}")
        consolidation = {"ok": False, "status": "error", "errors": [str(exc)]}
    detail["memory_consolidation"] = consolidation
    detail["graph"] = _refresh_graph(root)

    try:
        post = run_stage(root, "sync", ctx=stage_ctx, remote=remote, allow_protected=True)
    except Exception as exc:  # noqa: BLE001 - 回推异常按失败处理，但不丢已有结果
        _append_log(f"[push] failed {exc}")

        class _PushFailure:
            ok = False

            def __init__(self, message: str) -> None:
                self.message = message

            def to_dict(self) -> dict[str, Any]:
                return {"ok": False, "message": self.message}

        post = _PushFailure(str(exc))
    detail["push"] = post.to_dict()
    if post.ok:
        push_text = "回推成功"
    elif _is_no_remote(post.message):
        push_text = "未配置远端，跳过回推"
    else:
        push_text = "回推失败：" + post.message
    push_ok = post.ok or _is_no_remote(post.message)

    adopted_ok = adopted.ok if adopted is not None else True
    consolidation_ok = bool(consolidation.get("ok", True))
    validation_ok = bool(validation.get("ok", True))
    ok = adopted_ok and push_ok and consolidation_ok and validation_ok
    if adopted is None:
        message = f"夜间批完成，无下发清单；{push_text}"
    else:
        message = (
            f"夜间批完成：新增 {len(adopted.added)}，替换 {len(adopted.replaced)}，"
            f"待确认 {len(adopted.pending)}，跳过 {len(adopted.skipped)}；{push_text}"
        )
    if consolidation.get("status") not in ("empty", ""):
        message += (
            f"；记忆整理：新建 {len(consolidation.get('created', []))}，"
            f"更新 {len(consolidation.get('updated', []))}，"
            f"待确认 {len(consolidation.get('pending', []))}"
        )
    val_stats = validation.get("stats") or {}
    if review.get("merged") or review.get("rejected"):
        message += (
            f"；请求审查：合并 {review.get('merged', 0)}，拒绝 {review.get('rejected', 0)}，"
            f"跳过 {review.get('skipped', 0)}"
        )
    if int(val_stats.get("candidates_found") or 0) > 0:
        message += (
            f"；候选验收：确认 {val_stats.get('confirmed', 0)}，"
            f"收紧 {val_stats.get('narrowed', 0)}，"
            f"驳回 {val_stats.get('rejected', 0)}，"
            f"保留 {int(val_stats.get('kept', 0)) + int(val_stats.get('skipped', 0))}"
        )
    if not validation_ok:
        message += f"；候选验收失败：{validation.get('reason') or validation.get('error') or '未知原因'}"
    return ServiceResult(ok=ok, mode=MODE_NIGHTLY, message=message, detail=detail)


def run_once(
    mode: str = MODE_SYNC,
    *,
    account: str = "",
    local_root: str = "",
    delay_seconds: int = 0,
    env_file: str = "",
    llm: Any | None = None,
    use_llm: bool = True,
    force: bool = False,
    remote: str = "origin",
    contribution_mode: str = "",
    fork_url: str = "",
    contributor_account: str = "",
    softwares: list[str] | None = None,
) -> ServiceResult:
    """后台任务入口：等待延迟 → 执行 → 写日志与最近运行结果。"""
    if mode not in MODES:
        return ServiceResult(ok=False, mode=str(mode), message=f"未知模式：{mode}")

    try:
        apply_platform_env()
        if env_file:
            apply_env_file(env_file)
    except ServiceError as exc:
        result = ServiceResult(ok=False, mode=mode, message=str(exc))
        _append_log(f"[{mode}] ok=False {result.message}")
        _save_last_run(result)
        return result

    if delay_seconds and delay_seconds > 0:
        time.sleep(delay_seconds)

    if mode == MODE_SYNC:
        result = run_sync(
            account, local_root, remote=remote,
            contribution_mode=contribution_mode,
            fork_url=fork_url,
            contributor_account=contributor_account,
            softwares=softwares,
        )
    else:
        llm_client = llm
        note = ""
        if llm_client is None and use_llm:
            llm_client, note = try_build_llm()
        result = run_nightly(
            account, local_root, llm=llm_client, force=force, remote=remote
        )
        if note and not llm_client:
            result.detail["llm_note"] = note
        _persist_nightly_result(result)

    _append_log(f"[{mode}] ok={result.ok} {result.message}")
    try:
        detail_text = json.dumps(result.detail, ensure_ascii=False)
    except (TypeError, ValueError):
        detail_text = str(result.detail)
    _append_log(f"[{mode}] detail={detail_text}")
    _save_last_run(result)
    return result


def _persist_nightly_result(result: ServiceResult) -> None:
    """把夜间任务结果写入失败收件箱：失败保留详情，成功自动关闭，不覆盖任务结果。"""
    root_text = str(result.detail.get("root") or "")
    if not root_text or not Path(root_text).is_dir():
        return
    root = Path(root_text)
    try:
        if result.ok:
            failures.resolve_action_key(root, "nightly", resolution="夜间任务成功")
            return
        failures.record_failure(
            root, source="service", operation="nightly", error_code="nightly_failed",
            category="model_fix", action_key="nightly", retryable=True,
            message=result.message or "夜间任务未完成",
            next_actions=["查看夜间任务详情并修复后重试；服务端模型会在下次夜间核查时读取此记录"],
            details=result.to_dict(),
        )
    except Exception as exc:  # noqa: BLE001 - 失败台账写入异常不能改变任务返回结果
        _append_log(f"[failures] nightly_record_failed {exc}")


# ---------------------------------------------------------------------------
# Windows 计划任务
# ---------------------------------------------------------------------------


def is_windows() -> bool:
    return os.name == "nt"


def _no_window_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if is_windows() else 0


def default_task_name(mode: str) -> str:
    return SYNC_TASK_NAME if mode == MODE_SYNC else NIGHTLY_TASK_NAME


def validate_time(at: str) -> str:
    """校验 HH:MM 24 小时制时间。"""
    text = (at or "").strip()
    try:
        hour_text, minute_text = text.split(":")
        hour, minute = int(hour_text), int(minute_text)
    except ValueError as exc:
        raise ValueError(f"时间格式应为 HH:MM：{at!r}") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"时间超出范围：{at!r}")
    return f"{hour:02d}:{minute:02d}"


def _service_python() -> str:
    """计划任务用的解释器：Windows 优先同目录的 pythonw.exe（无控制台窗口）。"""
    exe = Path(sys.executable)
    if is_windows():
        pythonw = exe.with_name("pythonw.exe")
        if pythonw.is_file():
            return str(pythonw)
    return str(exe)


def build_task_command(
    mode: str,
    *,
    account: str = "",
    local_root: str = "",
    delay_seconds: int | None = None,
    env_file: str = "",
    python_exe: str = "",
) -> list[str]:
    """构造计划任务要执行的命令行（已拆分好的参数列表）。"""
    if mode not in MODES:
        raise ValueError(f"未知模式：{mode}")
    if delay_seconds is None:
        delay_seconds = DEFAULT_SYNC_DELAY_SECONDS if mode == MODE_SYNC else 0

    if getattr(sys, "frozen", False):
        argv = [str(sys.executable), "--run-service", "run"]
    else:
        argv = [python_exe or _service_python(), "-m", "server.vault.service", "run"]
    argv += ["--mode", mode]
    if account:
        argv += ["--account", account]
    if local_root:
        argv += ["--local-root", str(local_root)]
    if delay_seconds and delay_seconds > 0:
        argv += ["--delay", str(int(delay_seconds))]
    if env_file:
        argv += ["--env-file", str(env_file)]
    return argv


def _schedule_args(mode: str, at: str) -> list[str]:
    if mode == MODE_SYNC:
        return ["/SC", "ONLOGON"]
    return ["/SC", "DAILY", "/ST", validate_time(at)]


def build_create_args(
    mode: str,
    *,
    task_name: str,
    command: Sequence[str],
    at: str = DEFAULT_NIGHTLY_AT,
) -> list[str]:
    """构造 schtasks /Create 的参数列表（不含 schtasks 本身）。"""
    if mode not in MODES:
        raise ValueError(f"未知模式：{mode}")
    tr = subprocess.list2cmdline(list(command))
    return [
        "/Create",
        "/TN",
        task_name,
        "/TR",
        tr,
        *_schedule_args(mode, at),
        "/RL",
        "LIMITED",
        "/F",
    ]


def _run_schtasks(args: Sequence[str], *, runner: Any | None = None) -> subprocess.CompletedProcess:
    fn = runner or subprocess.run
    return fn(
        ["schtasks", *args],
        capture_output=True,
        text=True,
        errors="replace",
        creationflags=_no_window_flags(),
    )


def _output_of(completed: subprocess.CompletedProcess) -> str:
    return ((completed.stdout or "") + "\n" + (completed.stderr or "")).strip()


def install_task(
    mode: str = MODE_SYNC,
    *,
    account: str = "",
    local_root: str = "",
    at: str = DEFAULT_NIGHTLY_AT,
    delay_seconds: int | None = None,
    env_file: str = "",
    task_name: str = "",
    runner: Any | None = None,
) -> TaskResult:
    """注册 Windows 计划任务：sync 在登录时触发，nightly 每天定时触发。"""
    if mode not in MODES:
        return TaskResult(ok=False, action="install", message=f"未知模式：{mode}")
    if not is_windows():
        return TaskResult(
            ok=False,
            action="install",
            task_name=task_name or default_task_name(mode),
            message="仅支持 Windows 任务计划程序",
        )

    name = task_name or default_task_name(mode)
    resolved_account = (account or "").strip() or (get_active_account() or "")
    if not resolved_account:
        return TaskResult(
            ok=False,
            action="install",
            task_name=name,
            message="尚未登录任何账号，请先执行：harness login <账号>",
        )

    # 计划任务的工作目录是系统目录，相对路径必须提前转成绝对路径
    if env_file:
        env_path = Path(env_file).expanduser()
        if not env_path.is_file():
            return TaskResult(
                ok=False,
                action="install",
                task_name=name,
                message=f"环境文件不存在：{env_path}",
            )
        env_file = str(env_path.resolve())
    if local_root:
        local_root = str(Path(local_root).expanduser().resolve())

    try:
        if mode == MODE_NIGHTLY:
            at = validate_time(at)
        command = build_task_command(
            mode,
            account=resolved_account,
            local_root=local_root,
            delay_seconds=delay_seconds,
            env_file=env_file,
        )
        args = build_create_args(mode, task_name=name, command=command, at=at)
    except ValueError as exc:
        return TaskResult(ok=False, action="install", task_name=name, message=str(exc))

    completed = _run_schtasks(args, runner=runner)
    ok = completed.returncode == 0
    return TaskResult(
        ok=ok,
        action="install",
        task_name=name,
        message="计划任务已注册" if ok else f"注册失败：{_output_of(completed)}",
        detail={
            "command": command,
            "schedule": "ONLOGON" if mode == MODE_SYNC else f"DAILY {at}",
            "args": args,
            "output": _output_of(completed),
        },
    )


def uninstall_task(
    mode: str = MODE_SYNC,
    *,
    task_name: str = "",
    runner: Any | None = None,
) -> TaskResult:
    """删除已注册的计划任务。"""
    if mode not in MODES:
        return TaskResult(ok=False, action="uninstall", message=f"未知模式：{mode}")
    name = task_name or default_task_name(mode)
    if not is_windows():
        return TaskResult(
            ok=False, action="uninstall", task_name=name, message="仅支持 Windows 任务计划程序"
        )
    completed = _run_schtasks(["/Delete", "/TN", name, "/F"], runner=runner)
    ok = completed.returncode == 0
    return TaskResult(
        ok=ok,
        action="uninstall",
        task_name=name,
        message="计划任务已删除" if ok else f"删除失败：{_output_of(completed)}",
        detail={"output": _output_of(completed)},
    )


def query_task(
    mode: str = MODE_SYNC,
    *,
    task_name: str = "",
    runner: Any | None = None,
) -> TaskResult:
    """查询计划任务是否已注册。"""
    if mode not in MODES:
        return TaskResult(ok=False, action="query", message=f"未知模式：{mode}")
    name = task_name or default_task_name(mode)
    if not is_windows():
        return TaskResult(
            ok=False, action="query", task_name=name, message="仅支持 Windows 任务计划程序"
        )
    completed = _run_schtasks(["/Query", "/TN", name, "/FO", "LIST"], runner=runner)
    installed = completed.returncode == 0
    return TaskResult(
        ok=installed,
        action="query",
        task_name=name,
        message="已注册" if installed else "未注册",
        detail={"installed": installed, "output": _output_of(completed)},
    )


def main(argv: Sequence[str] | None = None) -> int:
    """`python -m server.vault.service ...` 等价于 `harness service ...`。"""
    from server.vault.cli import main as cli_main

    args = list(sys.argv[1:] if argv is None else argv)
    return cli_main(["service", *args])


__all__ = [
    "DEFAULT_NIGHTLY_AT",
    "DEFAULT_SYNC_DELAY_SECONDS",
    "MODE_NIGHTLY",
    "MODE_SYNC",
    "MODES",
    "NIGHTLY_TASK_NAME",
    "SYNC_TASK_NAME",
    "ServiceError",
    "ServiceResult",
    "TaskResult",
    "apply_env_file",
    "apply_platform_env",
    "platform_env_path",
    "PLATFORM_ENV_FILENAME",
    "build_create_args",
    "build_task_command",
    "default_task_name",
    "install_task",
    "is_windows",
    "last_run",
    "last_run_path",
    "log_path",
    "main",
    "query_task",
    "resolve_root",
    "run_nightly",
    "run_once",
    "run_sync",
    "try_build_llm",
    "uninstall_task",
    "validate_time",
]

if __name__ == "__main__":
    raise SystemExit(main())