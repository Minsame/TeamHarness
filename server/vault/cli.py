"""vault 命令行入口。

命令划分对应两个角色：
- 客户端（笔记本）：login / bootstrap / status / materialize / migrate / sync / adopt / resume / context / inject
- 服务端（家里那台）：analyze / dossier

命令设计只覆盖「换机换账号」这条主线，不做 git 的通用封装。

退出码约定（供脚本与 CI 使用）：
- 0：全部成功
- 1：有失败步骤（CLI 会把原因打到 stderr）
- 2：参数错误（argparse 默认）
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Sequence

from server.vault import memory, service
from server.vault.bootstrap import bootstrap, default_local_root
from server.vault.context import build_injection, vault_context, write_injection
from server.vault.dossier import DossierError, apply_dossier, run_dossier
from server.vault.layout import vault_summary
from server.vault.manifest import MANIFEST_RELPATH, adopt, load_manifest
from server.vault.materialize import detect_softwares, materialize
from server.vault.migrate import migrate_legacy
from server.vault.profile import (
    ensure_profile,
    get_active_account,
    list_profiles,
    load_profile,
    set_active_account,
)
from server.vault.paths import app_home, profile_dir
from server.vault.resume import DEFAULT_TOP_K, build_resume, render_resume
from server.vault.nightly import run_batch
from server.vault.sync import sync


def _ensure_utf8_stdout() -> None:
    """把标准输出切到 UTF-8。

    Windows 控制台默认代码页常是 GBK，直接 print 中文在部分终端会抛
    UnicodeEncodeError；统一重配为 utf-8 并允许替换字符，保证不因编码崩掉。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            # 被重定向到不支持 reconfigure 的对象时忽略，保持默认行为
            continue


def _ensure_std_streams() -> None:
    """pythonw 等无控制台的宿主下 stdout/stderr 为 None，挂到 devnull 兜底。"""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def _parse_softwares(raw: str | None) -> list[str] | None:
    """解析 --software 参数（逗号分隔）；空值返回 None 表示自动探测。"""
    if not raw:
        return None
    items = [item.strip() for item in raw.split(",") if item.strip()]
    return items or None


# ---------------------------------------------------------------------------
# 子命令实现
# ---------------------------------------------------------------------------


def _cmd_login(args: argparse.Namespace) -> int:
    """登记（或切换）账号：只写 profile，不动仓库。"""
    profile = ensure_profile(
        args.account,
        vault_url=args.vault_url or "",
        local_root=args.local_root or "",
    )
    set_active_account(args.account)

    print(f"已登录账号：{profile.account}")
    print(f"  device_id ：{profile.device_id}")
    print(f"  本机目录  ：{profile_dir(profile.account)}")
    if profile.local_root:
        print(f"  vault 路径：{profile.local_root}")
    else:
        print(f"  vault 路径：（尚未 bootstrap，默认将落在 {default_local_root(profile.account)}）")
    print("下一步：harness bootstrap")
    return 0


def _cmd_bootstrap(args: argparse.Namespace) -> int:
    """执行 bootstrap 并打印逐步结果。"""
    account = args.account or get_active_account()
    if not account:
        print("尚未登录任何账号，请先执行：harness login <账号>", file=sys.stderr)
        return 1

    result = bootstrap(
        account,
        vault_url=args.vault_url or "",
        local_root=args.local_root,
        device_id=args.device_id or "",
        force=args.force,
        dry_run=args.dry_run,
        softwares=_parse_softwares(args.software),
        skip_materialize=args.skip_materialize,
    )

    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(f"bootstrap：{result.account}（device {result.device_id}）")
        print(f"vault 路径：{result.local_root}")
        for step in result.steps:
            mark = "OK  " if step.ok else "FAIL"
            print(f"  [{mark}] {step.name:<12} {step.detail}")

        report = result.materialize_report
        if report and not args.dry_run:
            # 冲突单独列出来：这是唯一需要人看一眼的状态
            conflict = [a for a in report.actions if a.action == "conflict"]
            if conflict:
                print("")
                print("有文件因本机内容不同被保留（未覆盖）：")
                for action in conflict:
                    print(f"  - {action.target}")

        if result.context_path:
            print("")
            print(f"上下文快照已生成：{result.context_path}")
            print("agent 开场可以直接读这份文件，不必再让人复述背景。")

    return 0 if result.ok else 1


def _cmd_status(args: argparse.Namespace) -> int:
    """展示当前账号、仓库与物化基线。"""
    active = get_active_account()
    profiles = list_profiles()
    payload: dict = {
        "app_home": str(app_home()),
        "active_account": active,
        "profiles": [
            {
                "account": p.account,
                "device_id": p.device_id,
                "local_root": p.local_root,
                "vault_url": p.vault_url,
            }
            for p in profiles
        ],
    }

    if active:
        profile = load_profile(active)
        if profile is not None:
            root = Path(profile.local_root) if profile.local_root else default_local_root(active)
            payload["summary"] = vault_summary(root)
            payload["installed_softwares"] = detect_softwares()

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if active else 1

    if not active:
        print("尚未登录任何账号。")
        print("执行：harness login <账号> [--vault-url <仓库地址>]")
        return 1

    profile = load_profile(active)
    print(f"当前账号：{active}")
    if profile is not None:
        print(f"  device_id ：{profile.device_id}")
        print(f"  vault 地址：{profile.vault_url or '（本地仓库，无远端）'}")
        root = Path(profile.local_root) if profile.local_root else default_local_root(active)
        print(f"  vault 路径：{root}")
        summary = payload.get("summary") or {}
        print(
            f"  资产      ：规则 {summary.get('rules_total', 0)} 条"
            f"，踩坑 {summary.get('gotchas_total', 0)} 条"
            f"，场景 {summary.get('scenario_total', 0)} 条"
            f"，项目 {len(summary.get('projects') or [])} 个"
        )
        print(f"  Git 仓库  ：{'是' if summary.get('has_git') else '否'}")
        software = payload.get("installed_softwares") or []
        print(f"  已装软件  ：{'、'.join(software) if software else '（未探测到已知软件）'}")

    others = [p.account for p in profiles if p.account != active]
    if others:
        print(f"  其它账号  ：{'、'.join(others)}")
    return 0


def _cmd_sync(args: argparse.Namespace) -> int:
    """预演并执行一次同步。"""
    account = args.account or get_active_account()
    if not account:
        print("尚未登录任何账号，请先执行：harness login <账号>", file=sys.stderr)
        return 1

    profile = load_profile(account)
    if profile is None:
        print(f"账号 {account} 没有 profile 记录", file=sys.stderr)
        return 1

    root = Path(args.local_root) if args.local_root else Path(
        profile.local_root or default_local_root(account)
    )
    if not root.is_dir():
        print(f"vault 目录不存在：{root}（请先 bootstrap）", file=sys.stderr)
        return 1

    result = sync(
        root,
        remote=args.remote,
        branch=args.branch,
        dry_run=args.dry_run,
        auto_commit=not args.no_commit,
        commit_message=args.message,
        push_enabled=not args.no_push,
    )

    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        return 0 if result.ok else 1

    prefix = "[预演] " if args.dry_run else ""
    for step in result.steps:
        mark = "OK  " if step.ok else "FAIL"
        print(f"{prefix}[{mark}] {step.name:<8} {step.detail}")

    plan = result.plan
    if plan and plan.has_remote:
        print("")
        print(f"本地改动 {len(plan.local_changes)} 项，远端改动 {len(plan.remote_changes)} 项")

    if result.archived:
        print("")
        print(f"两侧都改、已保留本机版本的文件（远端版本留档）：{len(result.archived)} 个")
        for rel in result.archived[:10]:
            print(f"  - {rel}")
        if len(result.archived) > 10:
            print(f"  …… 其余 {len(result.archived) - 10} 个见留档目录")
        if result.conflict_dir:
            print(f"  留档目录：{result.conflict_dir}")

    print("")
    print(result.message or ("同步完成" if result.ok else "同步未完成"))
    return 0 if result.ok else 1


def _resolve_vault_root(args: argparse.Namespace) -> Path | None:
    """按 --account / --local-root 定位 vault 目录；定位不到返回 None。"""
    account = args.account or get_active_account()
    if not account:
        print("尚未登录任何账号，请先执行：harness login <账号>", file=sys.stderr)
        return None
    profile = load_profile(account)
    if profile is None:
        print(f"账号 {account} 没有 profile 记录", file=sys.stderr)
        return None
    root = Path(args.local_root) if args.local_root else Path(
        profile.local_root or default_local_root(account)
    )
    if not root.is_dir():
        print(f"vault 目录不存在：{root}", file=sys.stderr)
        return None
    return root


def _try_build_llm() -> tuple[object | None, str]:
    """按环境变量构造 LLM 客户端。

    没有配置时返回 None：夜间批降级为「只做确定性预筛，其余转人工」，
    而不是拿一个空地址去发请求再一路超时。
    """
    return service.try_build_llm()


def _cmd_analyze(args: argparse.Namespace) -> int:
    """跑一次夜间批：确定性预筛 + 模型判定，产出次日下发的清单。"""
    root = _resolve_vault_root(args)
    if root is None:
        return 1

    llm: object | None = None
    note = ""
    if not args.no_llm:
        llm, note = _try_build_llm()

    result = run_batch(root, llm=llm, force=args.force, write=not args.dry_run)

    if args.json:
        print(json.dumps(result.to_report(), ensure_ascii=False, indent=2))
        return 0

    prefix = "[预演] " if args.dry_run else ""
    stats = result.stats
    print(f"{prefix}批次 {result.run_id}（状态 {result.status}）")
    print(
        f"{prefix}扫描 {stats.get('assets_scanned', 0)} 条，"
        f"疑似重复 {stats.get('pairs_found', 0)} 对"
        f"（指纹相同 {stats.get('exact_pairs', 0)}，"
        f"需判定 {stats.get('candidate_pairs', 0)}）"
    )
    print(
        f"{prefix}模型调用 {stats.get('model_calls', 0)} 次，"
        f"自动合并 {stats.get('auto_merged', 0)}，"
        f"各自保留 {stats.get('kept_both', 0)}，"
        f"待确认 {stats.get('pending', 0)}"
    )
    if note:
        print(f"说明：{note}")

    if result.pending:
        print("")
        print("以下判定需要人确认（没有自动下发）：")
        for item in result.pending[:10]:
            print(
                f"  - {item.get('pair')} → {item.get('decision')}"
                f"（置信度 {item.get('confidence')}）"
            )
            for blocker in item.get("blockers") or []:
                print(f"      · {blocker}")
        if len(result.pending) > 10:
            print(f"  …… 另有 {len(result.pending) - 10} 条")

    if not args.dry_run:
        print("")
        print(f"清单已写出：{root / MANIFEST_RELPATH}")
    return 0


def _cmd_adopt(args: argparse.Namespace) -> int:
    """把夜间分析产出的清单合入本地。"""
    account = args.account or get_active_account()
    if not account:
        print("尚未登录任何账号，请先执行：harness login <账号>", file=sys.stderr)
        return 1

    profile = load_profile(account)
    if profile is None:
        print(f"账号 {account} 没有 profile 记录", file=sys.stderr)
        return 1

    root = Path(args.local_root) if args.local_root else Path(
        profile.local_root or default_local_root(account)
    )
    if not root.is_dir():
        print(f"vault 目录不存在：{root}（请先 bootstrap）", file=sys.stderr)
        return 1

    manifest_path = Path(args.manifest) if args.manifest else root / MANIFEST_RELPATH
    try:
        manifest = load_manifest(manifest_path)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if manifest is None:
        print(f"未找到清单：{manifest_path}")
        print("夜间分析尚未产出，或还没有执行过同步。")
        return 0

    result = adopt(
        root,
        manifest,
        dry_run=args.dry_run,
        backup=not args.no_backup,
    )

    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        return 0 if result.ok else 1

    prefix = "[预演] " if args.dry_run else ""
    print(f"{prefix}批次 {manifest.batch_id or '（未标注）'}，清单 {len(manifest.entries)} 条")
    print(
        f"{prefix}新增 {len(result.added)}，替换 {len(result.replaced)}，"
        f"待确认 {len(result.pending)}，跳过 {len(result.skipped)}，"
        f"本地独有 {len(result.local_only)}"
    )

    if result.pending:
        print("")
        print("以下条目本地与清单版本不同，已放进待确认队列（没有自动覆盖）：")
        for asset_id in result.pending[:10]:
            print(f"  - {asset_id}")
        if result.pending_dir:
            print(f"  队列目录：{result.pending_dir}")

    # 夜间分析的判定建议：这一批服务端认为该合并/该取代，但需要人定口径
    if manifest.pending:
        print("")
        print(f"夜间分析另有 {len(manifest.pending)} 条判定待确认：")
        for item in manifest.pending[:10]:
            print(
                f"  - {item.get('pair')} → {item.get('decision')}"
                f"（置信度 {item.get('confidence')}）"
            )
            for blocker in item.get("blockers") or []:
                print(f"      · {blocker}")
        if len(manifest.pending) > 10:
            print(f"  …… 另有 {len(manifest.pending) - 10} 条")

    for error in result.errors:
        print(f"  错误：{error}", file=sys.stderr)

    return 0 if result.ok else 1


def _cmd_resume(args: argparse.Namespace) -> int:
    """打印某项目的续接简报（纯本地读取，断网可用）。"""
    root = _resolve_vault_root(args)
    if root is None:
        return 1

    project = args.project
    if not project:
        projects = vault_summary(root).get("projects") or []
        if len(projects) == 1:
            project = projects[0]
    try:
        brief = build_resume(
            root,
            project=project,
            since=args.since,
            query=args.query,
            top_k=args.top_k,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(brief.to_dict(), ensure_ascii=False, indent=2))
        return 0
    print(render_resume(brief).rstrip())
    return 0


def _cmd_context(args: argparse.Namespace) -> int:
    """打印完整上下文（本体背景 + 续接简报 + 统一资产索引），纯本地。"""
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    try:
        payload = vault_context(
            root,
            project=args.project,
            since=args.since,
            query=args.query,
            top_k=args.top_k,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print(payload["markdown"].rstrip())
    return 0


def _cmd_inject(args: argparse.Namespace) -> int:
    """输出每轮注入文本（受字数预算约束，断网可用）。"""
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    try:
        if args.write:
            path = write_injection(
                root,
                project=args.project,
                since=args.since,
                query=args.query,
                top_k=args.top_k,
                budget_chars=args.budget,
            )
            text = path.read_text(encoding="utf-8")
            payload = {"path": str(path), "chars": len(text)}
        else:
            text = build_injection(
                root,
                project=args.project,
                since=args.since,
                query=args.query,
                top_k=args.top_k,
                budget_chars=args.budget,
            )
            payload = {"path": "", "chars": len(text), "injection": text}
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.write:
        print(f"注入文件已写出：{payload['path']}（{payload['chars']} 字符）")
    else:
        print(text, end="")
    return 0


def _cmd_dossier(args: argparse.Namespace) -> int:
    """生成项目档案草稿，或把已有草稿落地到 docs/。"""
    root = _resolve_vault_root(args)
    if root is None:
        return 1

    if args.apply:
        try:
            applied = apply_dossier(
                root,
                args.project,
                dossier_dir=args.dossier_dir or None,
                dry_run=args.dry_run,
                force=args.force,
                backup=not args.no_backup,
            )
        except DossierError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(applied.to_dict(), ensure_ascii=False, indent=2))
            return 0 if applied.ok else 1
        prefix = "[预演] " if args.dry_run else ""
        print(
            f"{prefix}落地 {applied.project}：写入 {len(applied.written)}、"
            f"跳过 {len(applied.skipped)}、待确认 {len(applied.pending)}"
        )
        if applied.pending:
            print("")
            print("以下文档本机内容与草稿不同且不是 dossier 上次写入的（已保留本机版本，--force 可覆盖）：")
            for name in applied.pending:
                print(f"  - {name}")
        if applied.backed_up and applied.backup_dir:
            print(f"  覆盖前备份：{applied.backup_dir}")
        for error in applied.errors:
            print(f"  错误：{error}", file=sys.stderr)
        return 0 if applied.ok else 1

    llm: object | None = None
    note = ""
    if not args.no_llm:
        llm, note = _try_build_llm()
    try:
        result = run_dossier(root, args.project, llm=llm, write=not args.dry_run)
    except DossierError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result.to_report(), ensure_ascii=False, indent=2))
        return 0
    prefix = "[预演] " if args.dry_run else ""
    mode_label = "模型起草" if result.mode == "model" else "确定性草稿"
    print(f"{prefix}项目档案 {result.project}（{mode_label}）")
    stats = result.stats
    print(
        f"{prefix}资产 {stats.get('assets_total', 0)} 条"
        f"（规则 {stats.get('rules', 0)}，踩坑 {stats.get('gotchas', 0)}，"
        f"场景 {stats.get('scenarios', 0)}），缺少可回测场景的踩坑 {stats.get('gotchas_without_scenario', 0)} 条"
    )
    for note_line in [note, *result.notes]:
        if note_line:
            print(f"说明：{note_line}")
    if not args.dry_run:
        print(f"草稿已写出：{result.out_dir}")
        print(f"下一步：harness dossier {result.project} --apply 落地到 projects/{result.project}/docs/")
    return 0


def _cmd_materialize(args: argparse.Namespace) -> int:
    """单独重跑物化（改了 harness 但不想重走整个 bootstrap 时用）。"""
    account = args.account or get_active_account()
    if not account:
        print("尚未登录任何账号，请先执行：harness login <账号>", file=sys.stderr)
        return 1
    profile = load_profile(account)
    if profile is None:
        print(f"账号 {account} 没有 profile 记录，请先执行：harness login {account}", file=sys.stderr)
        return 1

    root = Path(args.local_root) if args.local_root else Path(profile.local_root or default_local_root(account))
    if not root.is_dir():
        print(f"vault 目录不存在：{root}（请先 bootstrap）", file=sys.stderr)
        return 1

    report = materialize(
        root,
        account=account,
        softwares=_parse_softwares(args.software),
        force=args.force,
        dry_run=args.dry_run,
    )

    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        return 0 if report.ok else 1

    counts = report.counts()
    prefix = "[预演] " if args.dry_run else ""
    print(f"{prefix}物化完成：写入 {counts['copied']}、跳过 {counts['skipped']}、"
          f"冲突 {counts['conflict']}、失败 {counts['error']}")
    for note in report.notes:
        print(f"  提示：{note}")
    for error in report.errors:
        print(f"  错误：{error}")
    for action in report.actions:
        if action.action in ("conflict", "error"):
            print(f"  - {action.action}: {action.target or action.software}（{action.detail}）")
    return 0 if report.ok else 1


def _cmd_migrate(args: argparse.Namespace) -> int:
    """旧 TeamHarness 仓库布局 → vault 布局（只改名挪位置，不覆盖）。"""
    account = args.account or get_active_account() or ""
    if args.source:
        source_root = Path(args.source)
    else:
        if not account:
            print("尚未登录任何账号，请先执行：harness login <账号> 或传 --account", file=sys.stderr)
            return 1
        profile = load_profile(account)
        if profile is None:
            print(f"账号 {account} 没有 profile 记录", file=sys.stderr)
            return 1
        source_root = Path(args.local_root) if args.local_root else Path(
            profile.local_root or default_local_root(account)
        )
    if not source_root.is_dir():
        print(f"源目录不存在：{source_root}", file=sys.stderr)
        return 1
    if not account:
        print("迁移需要归属账号：请传 --account 或先 harness login <账号>", file=sys.stderr)
        return 1

    try:
        result = migrate_legacy(
            source_root,
            account=account,
            target=args.target or None,
            dry_run=args.dry_run,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        return 0 if result.ok else 1

    counts = result.counts()
    prefix = "[预演] " if args.dry_run else ""
    print(f"{prefix}迁移 {result.source_root} → {result.target_root}")
    print(f"{prefix}移动 {counts['moved']}、跳过 {counts['skipped']}、"
          f"冲突 {counts['conflict']}、更新 {counts['updated']}")
    for note in result.notes:
        print(f"  提示：{note}")
    conflicts = [a for a in result.actions if a.kind == "conflict"]
    if conflicts:
        print("以下文件目标已存在且内容不同（双方均保留原样，请人工合并）：")
        for action in conflicts[:10]:
            print(f"  - {action.source} → {action.target}")
        if len(conflicts) > 10:
            print(f"  …… 另有 {len(conflicts) - 10} 条")
    for error in result.errors:
        print(f"  错误：{error}", file=sys.stderr)
    if not args.dry_run and counts["moved"]:
        print("下一步：检查后提交（git add -A && git commit），再 harness bootstrap")
    return 0 if result.ok else 1


# ---------------------------------------------------------------------------
# 个人档案（harness/memory）：偏好 / 个人信息 / 近期关注 / 常用语 / 描述对象
# ---------------------------------------------------------------------------


def _split_csv(raw: str) -> list[str]:
    """逗号分隔参数转列表，去空、去重、保持顺序。"""
    result: list[str] = []
    for item in (raw or "").split(","):
        text = item.strip()
        if text and text not in result:
            result.append(text)
    return result


def _cmd_memory_add(args: argparse.Namespace) -> int:
    """写入一条个人档案（内容完全重复时不重复建文件）。"""
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    try:
        item, path, created = memory.add_memory(
            root,
            args.statement,
            title=args.title,
            category=args.category,
            tags=_split_csv(args.tags),
            aliases=_split_csv(args.aliases),
            related=_split_csv(args.related),
            source=args.source,
        )
    except memory.MemoryError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if args.json:
        print(
            json.dumps(
                {"created": created, **item.to_dict()},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if created:
        print(f"已写入个人档案：{item.asset_id} {item.title}（{memory.category_label(item.category)}）")
        print(f"  路径：{path}")
    else:
        print(f"已存在相同的个人档案：{item.asset_id} {item.title}")
    return 0


def _cmd_memory_list(args: argparse.Namespace) -> int:
    """列出个人档案，可按分类过滤。"""
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    category = ""
    if args.category:
        try:
            category = memory.normalize_category(args.category)
        except memory.MemoryError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    items = memory.list_memories(root, category=category)

    if args.json:
        print(
            json.dumps(
                {"items": [item.to_dict() for item in items], "total": len(items)},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if not items:
        print("暂无个人档案")
        return 0
    for item in items:
        statement = (
            f"：{item.statement}"
            if item.statement and item.statement != item.title
            else ""
        )
        extras: list[str] = []
        if item.tags:
            extras.append("标签：" + "、".join(item.tags))
        if item.aliases:
            extras.append("别名：" + "、".join(item.aliases))
        if item.related:
            extras.append("关联：" + "、".join(item.related))
        meta = f"（{'；'.join(extras)}）" if extras else ""
        label = memory.category_label(item.category) if item.category else "未分类"
        print(f"- [{label}] {item.asset_id} {item.title}{statement}{meta}")
    return 0


# ---------------------------------------------------------------------------
# 独立后台同步服务（Windows 计划任务）
# ---------------------------------------------------------------------------


def _cmd_service_run(args: argparse.Namespace) -> int:
    """计划任务调用的一次性执行入口（也可手动触发）。"""
    result = service.run_once(
        args.mode,
        account=args.account,
        local_root=args.local_root or "",
        delay_seconds=args.delay,
        env_file=args.env_file,
        use_llm=not args.no_llm,
        force=args.force,
    )

    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        return 0 if result.ok else 1

    mark = "OK  " if result.ok else "FAIL"
    print(f"[{mark}] {result.mode}  {result.message}")
    root = result.detail.get("root")
    if root:
        print(f"  vault：{root}")
    return 0 if result.ok else 1


def _cmd_service_install(args: argparse.Namespace) -> int:
    """注册 Windows 计划任务（sync：登录时；nightly：每天定时）。"""
    result = service.install_task(
        args.mode,
        account=args.account,
        local_root=args.local_root or "",
        at=args.at,
        delay_seconds=args.delay,
        env_file=args.env_file,
        task_name=args.name,
    )

    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        return 0 if result.ok else 1

    if result.ok:
        print(f"已注册计划任务：{result.task_name}（{result.detail.get('schedule', '')}）")
        command = result.detail.get("command") or []
        if command:
            print(f"  命令：{subprocess.list2cmdline(command)}")
    else:
        print(result.message, file=sys.stderr)
    return 0 if result.ok else 1


def _cmd_service_uninstall(args: argparse.Namespace) -> int:
    """删除已注册的计划任务。"""
    result = service.uninstall_task(args.mode, task_name=args.name)
    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        return 0 if result.ok else 1
    if result.ok:
        print(f"已删除计划任务：{result.task_name}")
    else:
        print(result.message, file=sys.stderr)
    return 0 if result.ok else 1


def _cmd_service_status(args: argparse.Namespace) -> int:
    """查看计划任务是否注册，以及最近一次后台执行结果。"""
    tasks = {
        mode: service.query_task(mode).to_dict()
        for mode in service.MODES
    }
    last = service.last_run()
    payload = {"windows": service.is_windows(), "tasks": tasks, "last_run": last}

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if not payload["windows"]:
        print("计划任务仅支持 Windows；当前系统不可注册。")
    for mode in service.MODES:
        info = tasks[mode]
        state = "已注册" if info.get("ok") else "未注册"
        print(f"任务 {info.get('task_name')}：{state}（{mode}）")
    if last:
        mark = "成功" if last.get("ok") else "失败"
        print(
            f"上次后台运行：{last.get('at', '')} {last.get('mode', '')} "
            f"{mark}  {last.get('message', '')}"
        )
    else:
        print("尚无后台运行记录")
    return 0


# ---------------------------------------------------------------------------
# 参数解析
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器。"""
    parser = argparse.ArgumentParser(
        prog="harness",
        description="个人金库：跨账号、跨机器同步 harness、项目与对话记录",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_login = sub.add_parser("login", help="登记或切换账号（不拉仓库）")
    p_login.add_argument("account", help="账号名")
    p_login.add_argument("--vault-url", default="", help="远端 vault 仓库地址")
    p_login.add_argument("--local-root", default="", help="本机 vault 落盘目录")
    p_login.set_defaults(func=_cmd_login)

    p_boot = sub.add_parser("bootstrap", help="一条命令恢复本机上下文（克隆/初始化 + 物化 + 快照）")
    p_boot.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_boot.add_argument("--vault-url", default="", help="远端 vault 仓库地址")
    p_boot.add_argument("--local-root", default=None, help="本机 vault 落盘目录")
    p_boot.add_argument("--device-id", default="", help="显式指定 device_id（迁移用）")
    p_boot.add_argument("--force", action="store_true", help="允许覆盖本机内容不同的同名文件")
    p_boot.add_argument("--dry-run", action="store_true", help="只预演，不写任何文件")
    p_boot.add_argument("--software", default="", help="限定物化目标，逗号分隔（如 trae,claude_code）")
    p_boot.add_argument("--skip-materialize", action="store_true", help="跳过物化，只做骨架与快照")
    p_boot.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_boot.set_defaults(func=_cmd_bootstrap)

    p_status = sub.add_parser("status", help="查看当前账号、仓库与软件探测结果")
    p_status.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_status.set_defaults(func=_cmd_status)

    p_mat = sub.add_parser("materialize", help="把 harness 重新物化到本机记忆目录")
    p_mat.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_mat.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_mat.add_argument("--software", default="", help="限定目标，逗号分隔")
    p_mat.add_argument("--force", action="store_true", help="允许覆盖本机内容不同的文件")
    p_mat.add_argument("--dry-run", action="store_true", help="只预演")
    p_mat.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_mat.set_defaults(func=_cmd_materialize)

    p_sync = sub.add_parser("sync", help="与远端同步（本机为准，冲突留档）")
    p_sync.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_sync.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_sync.add_argument("--remote", default="origin", help="远端名")
    p_sync.add_argument("--branch", default="", help="分支，缺省用当前分支")
    p_sync.add_argument("--dry-run", action="store_true", help="只预演，不提交不推送")
    p_sync.add_argument("--no-commit", action="store_true", help="不自动提交，要求工作区干净")
    p_sync.add_argument("--no-push", action="store_true", help="只拉不推")
    p_sync.add_argument("--message", default="", help="自定义提交信息")
    p_sync.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_sync.set_defaults(func=_cmd_sync)

    p_adopt = sub.add_parser("adopt", help="合入夜间分析产出的清单")
    p_adopt.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_adopt.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_adopt.add_argument("--manifest", default="", help="清单路径，缺省 <vault>/distilled/manifest.json")
    p_adopt.add_argument("--dry-run", action="store_true", help="只报告，不写文件")
    p_adopt.add_argument("--no-backup", action="store_true", help="覆盖前不留备份（不建议）")
    p_adopt.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_adopt.set_defaults(func=_cmd_adopt)

    p_analyze = sub.add_parser("analyze", help="跑一次夜间批（确定性预筛 + 模型判定）")
    p_analyze.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_analyze.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_analyze.add_argument("--force", action="store_true", help="忽略幂等，强制重跑这一批")
    p_analyze.add_argument("--no-llm", action="store_true", help="只做确定性预筛，不调模型")
    p_analyze.add_argument("--dry-run", action="store_true", help="只报告，不写清单与审计")
    p_analyze.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_analyze.set_defaults(func=_cmd_analyze)

    p_resume = sub.add_parser(
        "resume",
        help="查看某项目的续接简报（最近决策 / 未完成 TODO / 资产索引：个人档案与规则同级按分类）",
    )
    p_resume.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_resume.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_resume.add_argument("--project", default="", help="项目名；只装了一个项目时可省略")
    p_resume.add_argument("--since", default="", help="只看该时间之后的条目：7d / 2w / YYYY-MM-DD")
    p_resume.add_argument("--query", default="", help="资产的查询词（标题 / 别名 / 标签 / 正文），缺省用项目名与文档正文")
    p_resume.add_argument("--top-k", type=int, default=DEFAULT_TOP_K, help="规则类资产条数（个人档案单独计数）")
    p_resume.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_resume.set_defaults(func=_cmd_resume)

    p_ctx = sub.add_parser(
        "context", help="输出完整上下文（本体背景 + 续接简报 + 统一资产索引，离线）"
    )
    p_ctx.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_ctx.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_ctx.add_argument("--project", default="", help="项目名；只有一个项目时自动选中")
    p_ctx.add_argument("--since", default="", help="只看该时间之后的条目：7d / 2w / YYYY-MM-DD")
    p_ctx.add_argument("--query", default="", help="资产的查询词")
    p_ctx.add_argument("--top-k", type=int, default=DEFAULT_TOP_K, help="规则类资产条数（个人档案单独计数）")
    p_ctx.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_ctx.set_defaults(func=_cmd_context)

    p_inject = sub.add_parser("inject", help="输出每轮注入文本（受字数预算约束，断网可用）")
    p_inject.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_inject.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_inject.add_argument("--project", default="", help="项目名；只有一个项目时自动选中")
    p_inject.add_argument("--since", default="", help="只看该时间之后的条目：7d / 2w / YYYY-MM-DD")
    p_inject.add_argument("--query", default="", help="资产索引的查询词")
    p_inject.add_argument("--top-k", type=int, default=40, help="资产索引最多条数（个人档案与规则各自限额）")
    p_inject.add_argument("--budget", type=int, default=4000, help="注入文本字数预算")
    p_inject.add_argument("--write", action="store_true", help="写到 <vault>/.harness-cache/injection.md 而不是打印")
    p_inject.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_inject.set_defaults(func=_cmd_inject)

    p_dossier = sub.add_parser("dossier", help="生成项目档案草稿（overview / decisions / todo），或落地到 docs/")
    p_dossier.add_argument("project", help="项目名（projects/ 下必须存在）")
    p_dossier.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_dossier.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_dossier.add_argument("--no-llm", action="store_true", help="不起草模型版本，直接出确定性草稿")
    p_dossier.add_argument("--apply", action="store_true", help="把已有草稿落地到 projects/<项目>/docs/")
    p_dossier.add_argument("--dossier-dir", default="", help="草稿目录，缺省 distilled/projects/<项目>/dossier")
    p_dossier.add_argument("--dry-run", action="store_true", help="只报告，不写文件")
    p_dossier.add_argument("--force", action="store_true", help="--apply 时覆盖被手改过的文档（先备份）")
    p_dossier.add_argument("--no-backup", action="store_true", help="--apply 覆盖前不留备份（不建议）")
    p_dossier.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_dossier.set_defaults(func=_cmd_dossier)

    p_mem = sub.add_parser(
        "memory",
        help="个人档案 / 个人本体（偏好 / 个人信息 / 近期关注 / 常用语 / 描述对象，harness/memory/M0xx.md）",
    )
    mem = p_mem.add_subparsers(dest="memory_command", required=True)

    p_mem_add = mem.add_parser("add", help="写入一条个人档案")
    p_mem_add.add_argument("statement", help="条目正文（一句可执行的陈述 / 释义 / 描述）")
    p_mem_add.add_argument("--title", default="", help="标题（常用语填说法本身），缺省取正文前 40 字")
    p_mem_add.add_argument(
        "--category",
        choices=list(memory.CATEGORIES),
        default=memory.CATEGORY_PREFERENCE,
        help="分类：preference 偏好 / profile 个人信息 / context 近期关注 / term 常用语 / entity 描述对象",
    )
    p_mem_add.add_argument("--tags", default="", help="标签，逗号分隔")
    p_mem_add.add_argument("--aliases", default="", help="别名 / 常用说法，逗号分隔")
    p_mem_add.add_argument("--related", default="", help="关联的其他资产 ID（如 R010,M002），逗号分隔")
    p_mem_add.add_argument("--source", default="manual", help="来源标记，缺省 manual")
    p_mem_add.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_mem_add.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_mem_add.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_mem_add.set_defaults(func=_cmd_memory_add)

    p_mem_list = mem.add_parser("list", help="列出个人档案")
    p_mem_list.add_argument("--category", default="", help="只列某个分类")
    p_mem_list.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_mem_list.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_mem_list.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_mem_list.set_defaults(func=_cmd_memory_list)

    p_migrate = sub.add_parser(
        "migrate",
        help="把旧 TeamHarness 仓库布局（rules/ + modules/）迁移到 vault 布局（harness/ + projects/）",
    )
    p_migrate.add_argument("source", nargs="?", default="", help="旧仓库目录；省略时用当前账号 vault 目录")
    p_migrate.add_argument("--target", default="", help="目标 vault 目录；省略时原地迁移")
    p_migrate.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_migrate.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_migrate.add_argument("--dry-run", action="store_true", help="只预演，不移动任何文件")
    p_migrate.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_migrate.set_defaults(func=_cmd_migrate)

    p_svc = sub.add_parser(
        "service", help="独立后台同步服务（Windows 计划任务，不依赖任何 coding 软件）"
    )
    svc = p_svc.add_subparsers(dest="service_command", required=True)

    def _add_service_common(node: argparse.ArgumentParser, *, with_name: bool) -> None:
        node.add_argument("--mode", choices=list(service.MODES), default=service.MODE_SYNC)
        node.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
        node.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
        if with_name:
            node.add_argument("--name", default="", help="计划任务名，缺省按模式取默认名")
        node.add_argument("--json", action="store_true", help="以 JSON 输出")

    p_svc_run = svc.add_parser("run", help="立即执行一次 sync 或 nightly（计划任务调用此入口）")
    _add_service_common(p_svc_run, with_name=False)
    p_svc_run.add_argument("--delay", type=int, default=0, help="执行前等待秒数（等开机网络就绪）")
    p_svc_run.add_argument("--env-file", default="", help="KEY=VALUE 环境文件（模型配置等）")
    p_svc_run.add_argument("--no-llm", action="store_true", help="nightly 时只做确定性预筛")
    p_svc_run.add_argument("--force", action="store_true", help="nightly 时忽略幂等重跑")
    p_svc_run.set_defaults(func=_cmd_service_run)

    p_svc_install = svc.add_parser("install", help="注册计划任务（sync 登录时触发，nightly 定时触发）")
    _add_service_common(p_svc_install, with_name=True)
    p_svc_install.add_argument("--at", default=service.DEFAULT_NIGHTLY_AT, help="nightly 每日触发时间 HH:MM")
    p_svc_install.add_argument(
        "--delay", type=int, default=None, help="执行前等待秒数；缺省 sync 60，nightly 0"
    )
    p_svc_install.add_argument("--env-file", default="", help="KEY=VALUE 环境文件（模型配置等）")
    p_svc_install.set_defaults(func=_cmd_service_install)

    p_svc_uninstall = svc.add_parser("uninstall", help="删除计划任务")
    _add_service_common(p_svc_uninstall, with_name=True)
    p_svc_uninstall.set_defaults(func=_cmd_service_uninstall)

    p_svc_status = svc.add_parser("status", help="查看计划任务与最近一次后台运行结果")
    p_svc_status.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_svc_status.set_defaults(func=_cmd_service_status)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 入口。"""
    _ensure_std_streams()
    _ensure_utf8_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
