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

from server.vault import assets, changes, contribution, entry_skill, failures, mcp_setup, memory, memory_consolidate, memory_graph, projects, rule_events, rule_health, seeds, service, skill_versions, skills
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

    try:
        target = contribution.resolve_push_target(root, profile, remote=args.remote)
    except contribution.ContributionError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    result = sync(
        root,
        remote=args.remote,
        branch=args.branch,
        dry_run=args.dry_run,
        auto_commit=not args.no_commit,
        commit_message=args.message,
        push_enabled=not args.no_push,
        push_remote=target["push_remote"],
        push_branch=target["request_branch"],
    )
    pr: dict | None = None
    if (
        target["mode"] == contribution.MODE_FORK
        and result.ok and result.pushed and not args.dry_run and not args.no_push
        and target["fork_url"]
    ):
        pr = contribution.create_pull_request(
            target["upstream_url"], target["fork_url"], target["request_branch"],
            contributor=target["contributor"],
        )
        if pr.get("created"):
            result.message += f"；已创建 PR：{pr.get('url', '')}"
        else:
            result.message += (
                f"；PR 未自动创建：{pr.get('reason', '')}"
                f"；手动创建：{pr.get('manual_url', '')}"
            )

    if args.json:
        payload = result.to_dict()
        payload["contribution"] = target
        if pr is not None:
            payload["pull_request"] = pr
        print(json.dumps(payload, ensure_ascii=False, indent=2))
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
    import os

    project = args.project
    if not project:
        project_names = vault_summary(root).get("projects") or []
        matched = projects.find_project_by_repo(
            root, getattr(args, "cwd", "") or os.getcwd()
        )
        if matched:
            project = matched
        elif len(project_names) == 1:
            project = project_names[0]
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
            surface_source="cli.context",
            cwd=getattr(args, "cwd", "") or os.getcwd(),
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
                surface_source="cli.inject",
                cwd=getattr(args, "cwd", "") or os.getcwd(),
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
                surface_source="cli.inject",
                cwd=getattr(args, "cwd", "") or os.getcwd(),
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


def _cmd_project(args: argparse.Namespace) -> int:
    """项目登记与查询：初始化项目目录并写入 INDEX.md。"""
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    if args.project_command == "list":
        names = projects.list_projects(root)
        if args.json:
            print(json.dumps({"ok": True, "projects": names}, ensure_ascii=False, indent=2))
        elif names:
            for name in names:
                print(name)
        else:
            print("还没有项目；用 harness project init <项目名> 建立第一个项目")
        return 0
    try:
        if args.project_command == "join":
            result = projects.join_repo(root, args.repo, project=args.name)
        else:
            result = projects.init_project(root, args.name, repo=getattr(args, "repo", ""))
    except (projects.ProjectError, OSError) as exc:
        print(f"项目初始化失败：{exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    state = "已登记" if result["registered"] else "此前已登记"
    print(f"项目已就绪：{result['project']}（{state}；目录 {result['path']}）")
    if result.get("repo"):
        print(f"已绑定代码仓库：{result['repo']}")
    if result.get("agents_action"):
        print(f"业务仓库 AGENTS.md：{result['agents_action']}（{result['agents_path']}）")
    if result["created_dirs"]:
        print("新建目录：" + "、".join(result["created_dirs"]))
    if result["created_files"]:
        print("新建文档：" + "、".join(result["created_files"]))
    print(f"下一步：harness resume --project {result['project']}")
    return 0


def _cmd_entry_skill(args: argparse.Namespace) -> int:
    """刷新带实时金库路径的全局入口 Skill。"""
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    targets = args.target or None
    result = entry_skill.write_entry_skill(root, targets=targets)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(f"入口 Skill {result['name']} 已刷新：写入 {result['written']} 处（金库 {result['vault_root']}）")
    for item in result["actions"]:
        print(f"  - [{item['action']}] {item['target']}")
    return 0


def _cmd_mcp(args: argparse.Namespace) -> int:
    """打印 / 写入 / 检查 MCP 接入配置。"""
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    if args.mcp_command == "print":
        payload = mcp_setup.render_mcp_config(root)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.mcp_command == "status":
        payload = mcp_setup.mcp_status(root)
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"MCP 状态（金库 {payload['vault_root']}）：")
            for item in payload["softwares"]:
                print(f"  - {item['software']}：{item['state']} {item['path']}")
        return 0
    try:
        payload = mcp_setup.setup_mcp(root, args.software, command=args.command)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if not payload.get("ok"):
        print(f"MCP 写入跳过：{payload.get('reason', '')}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"MCP 配置已写入：{payload['path']}（software={payload['software']}）")
    return 0


def _cmd_skill(args: argparse.Namespace) -> int:
    """列出金库技能，或把某个技能安装到开发软件的技能目录。"""
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    if args.skill_command == "note":
        try:
            result = skills.write_skill_note(
                root, args.name, reason=args.reason, scenario=args.scenario,
                source_tool=args.source_tool or "", targets=args.target or None,
            )
        except (skills.SkillError, OSError) as exc:
            print(f"记录技能变更便签失败：{exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"已记录技能 {result['name']} 的修改原因/场景到 {result['count']} 个安装目录，客户端回传时会自动读取")
        return 0
    if args.skill_command == "versions":
        try:
            report = skill_versions.refresh_version_cache(
                root, targets=args.target or None, auto_detect=not bool(args.target)
            )
        except OSError as exc:
            print(f"技能版本检查失败：{exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            counts = report.get("counts") or {}
            print(
                "技能版本检查："
                f"一致 {counts.get('identical', 0)}，金库较新 {counts.get('vault_newer', 0)}，"
                f"金库较旧 {counts.get('vault_older', 0)}，本地已改 {counts.get('local_modified', 0)}，"
                f"冲突 {counts.get('conflict', 0)}，未登记 {counts.get('unregistered', 0)}"
            )
            print("金库技能：")
            for item in report.get("skills") or []:
                copies = item.get("copies") or []
                dup = " ⚠重复副本" if item.get("duplicate") else ""
                print(
                    f"  - {item['name']} v{item['version']} r{str(item['revision'])[:8]}"
                    f"：{len(copies)} 个副本{dup}"
                )
                for copy in copies:
                    print(
                        f"      {copy['target']}：v{copy['version']} "
                        f"r{str(copy['revision'])[:8]} [{copy['state']}]"
                    )
        return 0
    if args.skill_command == "pending":
        result = skills.pending_harvest(root, targets=args.target or None)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif result.get("pending"):
            print(f"发现 {result['count']} 个工具侧技能修改待回传：")
            for item in result["pending"]:
                print(f"  - {item['name']}（{item['tool']}）：{len(item['files'])} 项文件，冲突 {len(item['conflicts'])}")
                note = item.get("note") or {}
                if note.get("complete"):
                    print(f"    模型记录原因：{note.get('reason')}｜场景：{note.get('scenario')}")
                elif conflict := item.get("conflicts"):
                    print(f"    存在冲突，回传时归档：{conflict}")
                else:
                    print(f"    ⚠ 模型未记录变更原因/场景（便签：{item.get('note_path', '')}）")
        else:
            print("未发现工具侧技能修改")
        return 0 if result.get("ok") else 1
    if args.skill_command == "harvest":
        try:
            result = skills.harvest_skill_changes(
                root, reason=args.reason or "", scenario=args.scenario or "",
                targets=args.target or None, source_tool=args.source_tool or "",
                dry_run=bool(args.dry_run),
            )
        except (skills.SkillError, OSError, changes.ChangeRecordError) as exc:
            print(f"技能回传失败：{exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(result.get("message") or "")
            for item in result.get("imported") or []:
                print(f"  已回传：{item['name']} -> {', '.join(item['targets'])}（变更记录 {item['change_id']}）")
            for item in result.get("missing_records") or []:
                print(
                    f"  缺少记录：{item['name']}（缺 {'/'.join(item['missing_fields'])}；便签 {item['note_path']}）",
                    file=sys.stderr,
                )
            for item in result.get("conflicts") or []:
                print(f"  冲突：{item['name']}：{'; '.join(item['reasons'])}（留档 {item['archive']}）", file=sys.stderr)
            for warning in result.get("warnings") or []:
                print(f"  提示：{warning}", file=sys.stderr)
        return 0 if result.get("ok") else 2
    if args.skill_command == "status":
        result = skills.skill_status(root, args.target)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            counts = result["counts"]
            print(
                f"技能状态（{result['target']}）：正常 {counts['ok']}，"
                f"缺失 {counts['missing']}，漂移 {counts['drift']}，未纳管 {counts.get('untracked', 0)}"
            )
            for item in result["skills"]:
                print(f"  - {item['name']}：{item['state']}")
        return 0 if result["ok"] else 1
    if args.skill_command == "list":
        items = [item.to_dict() for item in skills.list_skills(root)]
        if args.json:
            print(json.dumps({"ok": True, "skills": items}, ensure_ascii=False, indent=2))
        elif not items:
            print("金库还没有技能（harness/skills/ 为空）")
        else:
            for item in items:
                desc = f" - {item['description']}" if item["description"] else ""
                print(f"{item['name']} [{item['kind']}]{desc}")
        return 0
    try:
        result = skills.install_skill(root, args.name, args.target, force=args.force)
    except (skills.SkillError, OSError) as exc:
        print(f"技能安装失败：{exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(
        f"技能 {result['name']} 已就绪：{result['target']}"
        f"（写入 {result['copied']}，跳过 {result['skipped']}）"
    )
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
            status=getattr(args, "status", "confirmed"),
            confidence=getattr(args, "confidence", None),
            scope=_split_csv(getattr(args, "scope", "")),
            valid_from=getattr(args, "valid_from", ""),
            valid_to=getattr(args, "valid_to", ""),
            evidence=_split_csv(getattr(args, "evidence", "")),
            evidence_notes=_split_csv(getattr(args, "evidence_notes", "")),
            supersedes=_split_csv(getattr(args, "supersedes", "")),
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
        if item.status != "confirmed" or item.confidence is not None:
            status_text = memory.status_label(item.status)
            if item.confidence is not None:
                status_text += f" {item.confidence:.2f}"
            extras.append("状态：" + status_text)
        if item.scope:
            extras.append("范围：" + "、".join(item.scope))
        if item.valid_to:
            extras.append("有效期至：" + item.valid_to)
        meta = f"（{'；'.join(extras)}）" if extras else ""
        label = memory.category_label(item.category) if item.category else "未分类"
        print(f"- [{label}] {item.asset_id} {item.title}{statement}{meta}")
    return 0


# ---------------------------------------------------------------------------
# 记忆图谱 / 短期观察 / 夜间整理
# ---------------------------------------------------------------------------


def _cmd_graph_rebuild(args: argparse.Namespace) -> int:
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    try:
        report = memory_graph.rebuild_index(root)
    except memory_graph.GraphError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    print(f"记忆图谱已重建：{report['db_path']}")
    print(
        f"  扫描资产 {report['assets_scanned']} 条，节点 {report['nodes']} 个，"
        f"关系 {report['edges']} 条"
    )
    print(f"  保留概念节点 {report['preserved_concepts']} 个，推断关系 {report['preserved_inferred_edges']} 条")
    return 0


def _cmd_graph_status(args: argparse.Namespace) -> int:
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    status = memory_graph.graph_status(root)
    if args.json:
        print(json.dumps(status, ensure_ascii=False, indent=2))
        return 0 if status.get("ok") else 1
    if not status.get("exists"):
        print("记忆图谱尚未建立（执行 harness graph rebuild 或任意查询会自动建立）")
        return 0
    if not status.get("ok"):
        print(f"记忆图谱异常：{status.get('error', '')}", file=sys.stderr)
        return 1
    print(f"记忆图谱：{status['db_path']}")
    print(
        f"  节点 {status.get('nodes', 0)} 个，关系 {status.get('edges', 0)} 条，"
        f"证据片段 {status.get('episodes', 0)} 条"
    )
    print(f"  节点分布：{status.get('nodes_by_kind', {})}")
    print(f"  观察分布：{status.get('observations', {})}")
    print(f"  是否过期：{'是（下次查询会自动重建）' if status.get('stale') else '否'}")
    return 0


def _print_graph_hit(item: dict, *, index: int = 0) -> None:
    kind = str(item.get("kind") or "")
    label = str(item.get("category_label") or "") or kind
    prefix = f"{index}. " if index else "- "
    title = item.get("title") or item.get("id")
    summary = str(item.get("summary") or "")
    extras: list[str] = []
    status = str(item.get("status") or "confirmed")
    confidence = item.get("confidence")
    if status != "confirmed" or confidence is not None:
        status_text = memory.status_label(status)
        if confidence is not None:
            status_text += f" {float(confidence):.2f}"
        extras.append("状态：" + status_text)
    if item.get("scope"):
        extras.append("范围：" + "、".join(item["scope"]))
    if item.get("valid_to"):
        extras.append("有效期至：" + item["valid_to"])
    if item.get("aliases"):
        extras.append("别名：" + "、".join(item["aliases"]))
    if item.get("evidence"):
        extras.append("证据：" + "、".join(item["evidence"]))
    if item.get("score"):
        extras.append(f"相关度：{item['score']}")
    meta = f"（{'；'.join(extras)}）" if extras else ""
    print(f"{prefix}[{label}·{kind}] {item.get('id')} {title}：{summary}{meta}")
    if item.get("rel_path"):
        print(f"   路径：{item['rel_path']}")
    for neighbor in item.get("neighbors") or []:
        direction = "→" if neighbor.get("direction") == "out" else "←"
        print(
            f"   关系 {neighbor.get('relation')} {direction} "
            f"{neighbor.get('node_id')} {neighbor.get('title')}"
            f"（{neighbor.get('source')}，置信度 {neighbor.get('confidence')}）"
        )


def _cmd_memory_search(args: argparse.Namespace) -> int:
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    result = memory_graph.search_memory(
        root,
        args.query or "",
        kinds=_split_csv(args.kind) or None,
        project=args.project,
        entity=args.entity,
        scope=args.scope,
        as_of=args.as_of,
        include_inactive=args.include_inactive,
        limit=args.limit,
        depth=args.depth,
    )
    hits = result.get("hits") or []
    rule_events.record_surfaced(
        root,
        [
            str(item.get("id") or "")
            for item in hits
            if str(item.get("kind") or "") in rule_events.ASSET_EVENT_KINDS
        ],
        project=args.project,
        source="cli.memory_search",
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if result.get("warning"):
        print(f"提示：{result['warning']}", file=sys.stderr)
    hits = result.get("hits") or []
    if not hits:
        print("没有匹配结果")
        return 0
    for index, item in enumerate(hits, 1):
        _print_graph_hit(item, index=index)
    return 0


def _cmd_memory_entity(args: argparse.Namespace) -> int:
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    try:
        result = memory_graph.entity_lookup(
            root,
            args.name,
            as_of=args.as_of,
            include_inactive=args.include_inactive,
            depth=args.depth,
            limit=args.limit,
            kinds=_split_csv(args.kind) or None,
        )
    except memory_graph.GraphError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if result.get("warning"):
        print(f"提示：{result['warning']}", file=sys.stderr)
    if not result.get("found"):
        print(f"未找到实体：{args.name}")
        return 0
    print(f"实体：{args.name}")
    for node in result.get("nodes") or []:
        _print_graph_hit(node)
    edges = result.get("edges") or []
    if edges:
        print("关系：")
        for edge in edges:
            print(
                f"  - {edge['src_title']} --{edge['rel']}--> {edge['dst_title']}"
                f"（{edge['source']}，置信度 {edge['confidence']}）"
            )
    return 0


def _cmd_memory_timeline(args: argparse.Namespace) -> int:
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    try:
        result = memory_graph.timeline(root, args.name, limit=args.limit)
    except memory_graph.GraphError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    events = result.get("events") or []
    if not events:
        print(f"没有找到与 {args.name} 相关的时间线记录")
        return 0
    for event in events:
        date_text = event.get("date") or "（无日期）"
        kind = event.get("type")
        if kind == "node":
            print(
                f"- {date_text} [节点·{event.get('kind')}] {event.get('id')} "
                f"{event.get('title')}（{memory.status_label(event.get('status', ''))}）"
            )
        elif kind == "edge":
            print(
                f"- {date_text} [关系] {event.get('src_title')} --{event.get('relation')}--> "
                f"{event.get('dst_title')}（{event.get('source')}，置信度 {event.get('confidence')}）"
            )
        else:
            print(
                f"- {date_text} [观察] {event.get('id')} {event.get('text')}（{event.get('status')}）"
            )
    return 0


def _cmd_memory_remember(args: argparse.Namespace) -> int:
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    try:
        category = memory.normalize_category(args.category)
        observation = memory_graph.add_observation(
            root,
            args.text,
            category=category,
            scope=_split_csv(args.scope),
            source=args.source,
            evidence=_split_csv(args.evidence),
            occurred_at=args.occurred_at,
        )
    except (memory.MemoryError, memory_graph.GraphError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(observation, ensure_ascii=False, indent=2))
        return 0
    print(f"已记录短期观察：{observation['id']}（{memory.category_label(observation['category'])}）")
    print(f"  内容：{observation['text']}")
    print(f"  过期时间：{observation['expires_at']}")
    return 0


def _cmd_memory_observations(args: argparse.Namespace) -> int:
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    items = memory_graph.list_observations(
        root,
        status=args.status,
        include_expired=args.include_expired,
        limit=args.limit,
    )
    if args.json:
        print(json.dumps({"items": items, "total": len(items)}, ensure_ascii=False, indent=2))
        return 0
    if not items:
        print("暂无短期观察")
        return 0
    for obs in items:
        print(
            f"- [{obs['status']}·{memory.category_label(obs['category'])}] {obs['id']} "
            f"{obs['text']}（{obs['occurred_at']}）"
        )
    return 0


def _cmd_memory_consolidate(args: argparse.Namespace) -> int:
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    llm: object | None = None
    note = ""
    if not args.no_llm:
        llm, note = _try_build_llm()
    report = memory_consolidate.consolidate_memories(
        root,
        llm=llm,
        write=not args.dry_run,
        max_observations=args.limit,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok", True) else 1
    if note and report.get("needs_llm"):
        print(f"说明：{note}")
    prefix = "[预演] " if args.dry_run else ""
    print(f"{prefix}记忆整理（{report.get('status', '')}）：处理 {report.get('observations', 0)} 条观察")
    if report.get("status") == "empty":
        print("  没有待整理的短期观察")
        return 0
    if args.dry_run:
        planned = report.get("planned") or []
        print(f"  模型计划项 {len(planned)} 条（预演未落盘）")
        for item in planned:
            print(f"  - {item.get('action')}（置信度 {item.get('confidence')}）{item.get('statement') or item.get('reason')}")
        return 0
    print(
        f"  新建 {len(report.get('created', []))}，更新 {len(report.get('updated', []))}，"
        f"替代 {len(report.get('superseded', []))}，关系 {len(report.get('relations', []))} 条，"
        f"丢弃 {len(report.get('discarded', []))}，待确认 {len(report.get('pending', []))}"
    )
    if report.get("needs_llm"):
        print(f"  未配模型，仍需模型处理的观察：{len(report['needs_llm'])} 条")
    for error in report.get("errors") or []:
        print(f"  错误：{error}", file=sys.stderr)
    return 0 if report.get("ok", True) else 1


def _cmd_memory_profile(args: argparse.Namespace) -> int:
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    result = memory_graph.profile_view(
        root,
        args.topic or "",
        as_of=args.as_of,
        include_candidate=args.include_candidate,
        limit=args.limit,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if result.get("warning"):
        print(f"提示：{result['warning']}", file=sys.stderr)
    counts = result.get("counts") or {}
    print(f"个人画像（{result.get('topic') or '全部'}）：{counts.get('total', 0)} 条")
    print(f"  分类：{counts.get('by_category', {})}；状态：{counts.get('by_status', {})}")
    for item in result.get("items") or []:
        _print_graph_hit(item)
    related_rules = result.get("related_rules") or []
    if related_rules:
        print("相关规则：")
        for item in related_rules:
            _print_graph_hit(item)
    return 0


def _cmd_asset_add(args: argparse.Namespace) -> int:
    """通用正式写入入口：规则 / 踩坑 / 场景 / 个人档案。"""
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    try:
        result = assets.add_asset(
            root,
            args.kind,
            args.body,
            project=args.project,
            title=args.title,
            category=args.category,
            tags=_split_csv(args.tags),
            aliases=_split_csv(args.aliases),
            related=_split_csv(args.related),
            status=args.status,
            confidence=args.confidence,
            scope=_split_csv(args.scope),
            valid_from=args.valid_from,
            valid_to=args.valid_to,
            evidence=_split_csv(args.evidence),
            evidence_notes=_split_csv(args.evidence_notes),
            supersedes=_split_csv(args.supersedes),
            source=args.source,
            asset_id=args.asset_id,
            scenario=args.scenario,
            trigger_context=args.trigger_context,
            expected_behavior=args.expected_behavior,
            change_reason=getattr(args, "reason", ""),
            change_scenario=getattr(args, "change_scenario", ""),
            source_tool=getattr(args, "source_tool", ""),
        )
    except (assets.AssetWriteError, changes.ChangeRecordError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if result["created"]:
        print(
            f"已写入资产：{result['qualified_id']} {result['title']}"
            f"（{result['kind']}，{result['path']}）"
        )
    else:
        print(f"已存在相同的资产：{result['qualified_id']} {result['title']}")
    if result.get("warning"):
        print(f"警告：记忆图谱刷新失败（下次查询会自动重建）：{result['warning']}", file=sys.stderr)
    if result.get("change_id"):
        print(f"变更记录：{result['change_id']}")
    return 0


def _cmd_change(args: argparse.Namespace) -> int:
    """记录、查询变更原因与场景。"""
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    try:
        if args.change_command == "list":
            result = changes.list_changes(
                root, target=args.target or "", project=args.project or "",
                status=args.status or "", query=args.query or "", limit=args.limit,
            )
        elif args.change_command == "show":
            result = changes.show_change(root, args.change_id)
        else:
            result = changes.record_change(
                root, targets=args.target or [], reason=args.reason, scenario=args.scenario,
                action=args.action, source=args.source, source_tool=args.source_tool or "",
                evidence=args.evidence or "", project=args.project or "", status=args.status or "candidate",
            )
    except changes.ChangeRecordError as exc:
        print(f"变更记录失败：{exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.change_command in ("record", "show"):
        record = result.get("record") or {}
        if not result.get("ok"):
            print(result.get("message") or "未找到变更记录", file=sys.stderr)
            return 1
        print(f"{record.get('change_id')} [{record.get('status', '')}] {record.get('action', '')}")
        print(f"目标：{', '.join(record.get('targets') or [])}")
        print(f"原因：{record.get('reason', '')}")
        print(f"场景：{record.get('scenario', '')}")
        if result.get("path"):
            print(f"记录：{result['path']}")
    else:
        items = result.get("items") or []
        if not items:
            print("没有匹配的变更记录")
        for item in items:
            print(f"{item.get('change_id')} [{item.get('status', '')}] {', '.join(item.get('targets') or [])}")
            print(f"  原因：{item.get('reason', '')}")
            print(f"  场景：{item.get('scenario', '')}")
    return 0 if result.get("ok") else 1


def _cmd_error(args: argparse.Namespace) -> int:
    """查看、关闭或忽略本机失败收件箱记录。"""
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    try:
        if args.error_command == "list":
            result = failures.list_failures(
                root, status=args.status, source=args.source or "",
                category=args.category or "", limit=args.limit,
            )
        elif args.error_command == "show":
            result = failures.show_failure(root, args.error_id)
        elif args.error_command == "resolve":
            result = failures.resolve_failure(
                root, args.error_ids[0], by=args.by or "model", resolution=args.resolution or "",
            ) if len(args.error_ids) == 1 else {
                "ok": True,
                "items": [
                    failures.resolve_failure(root, item, by=args.by or "model", resolution=args.resolution or "")
                    for item in args.error_ids
                ],
            }
        else:
            result = failures.ignore_failure(
                root, args.error_ids[0], by=args.by or "user", resolution=args.resolution or "",
            ) if len(args.error_ids) == 1 else {
                "ok": True,
                "items": [
                    failures.ignore_failure(root, item, by=args.by or "user", resolution=args.resolution or "")
                    for item in args.error_ids
                ],
            }
    except failures.FailureError as exc:
        print(f"失败记录操作失败：{exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.error_command == "list":
        items = result.get("items") or []
        print(f"未解决 {result.get('open_total', 0)} 条，当前显示 {len(items)} 条")
        for line in failures.render_lines(items, limit=len(items) or 1):
            print(line)
        return 0
    if args.error_command == "show":
        print(f"{result.get('id')} [{result.get('status')}] {result.get('category')} {result.get('error_code')}")
        print(f"来源：{result.get('source')}/{result.get('operation')}  action_key={result.get('action_key')}")
        print(f"消息：{result.get('message')}")
        print(f"目标：{', '.join(result.get('targets') or []) or '（无）'}")
        print("下一步：")
        for action in result.get("next_actions") or []:
            print(f"  - {action}")
        if result.get("details"):
            print("详情：" + json.dumps(result["details"], ensure_ascii=False))
        if result.get("resolution"):
            print(f"处理结果：{result.get('resolved_by')} {result.get('resolution')}")
        return 0
    item = result.get("items")[0] if "items" in result else result
    print(f"{item.get('id')} 已标记为 {item.get('status')}（{item.get('resolution') or '无备注'}）")
    return 0


def _cmd_seed_import(args: argparse.Namespace) -> int:
    """把种子资产包幂等导入 vault。"""
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    try:
        result = seeds.import_seed_pack(root, pack=args.pack)
    except seeds.SeedImportError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(
            f"种子包 {result['pack']}：共 {result['total']} 条，"
            f"新增 {result['created']}，跳过 {result['skipped']}，失败 {result['failed']}"
        )
        for item in result["items"]:
            if item["status"] == "created":
                print(f"  + {item['asset_id']} {item['title']}（seed {item['seed_id']}）")
        for error in result["errors"]:
            print(f"  ! {error['seed_id']}: {error['error']}", file=sys.stderr)
        for warning in result["warnings"]:
            print(f"  警告：{warning}", file=sys.stderr)
    return 0 if result["failed"] == 0 else 1


def _parse_json_arg(value: str, *, name: str) -> Any:
    """解析 CLI 的 JSON 字符串参数；空串返回 None。"""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{name} 不是合法 JSON：{exc}") from exc


def _cmd_rule_submit(args: argparse.Namespace) -> int:
    """开发端预升维提交候选规则 / 踩坑。"""
    from server.vault import pipeline

    root = _resolve_vault_root(args)
    if root is None:
        return 1
    try:
        self_check = _parse_json_arg(args.self_check, name="--self-check")
        behavior_test = _parse_json_arg(args.behavior_test, name="--behavior-test")
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    ctx = pipeline.StageContext(root=root, project=args.project)
    try:
        gate = pipeline.run_stage(root, "trigger", ctx=ctx, event=args.trigger_event)
        if isinstance(gate, dict) and not gate.get("proceed", True):
            if args.json:
                print(
                    json.dumps(
                        {"ok": True, "skipped": True, "candidate": None, "gate": gate},
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                print(f"未提交：{gate.get('reason') or '触发环节判定不提交'}")
            return 0
        result = pipeline.run_stage(
            root,
            "record",
            ctx=ctx,
            action="pre_distill",
            kind=args.kind,
            project=args.project,
            body=args.body,
            title=args.title,
            scope=_split_csv(args.scope),
            scope_hypothesis=args.scope_hypothesis,
            evidence=_split_csv(args.evidence),
            evidence_notes=_split_csv(args.evidence_notes),
            trigger_context=args.trigger_context,
            expected_behavior=args.expected_behavior,
            scenario=args.scenario,
            confidence=args.confidence,
            self_check=self_check,
            behavior_test=behavior_test,
            source=args.source or "cli",
        )
    except Exception as exc:  # noqa: BLE001 - CLI 失败给出可读原因
        print(str(exc), file=sys.stderr)
        return 1
    result["gate"] = gate
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(result.get("message") or "已提交候选")
    for warning in (result.get("candidate") or {}).get("warnings") or []:
        print(f"提示：{warning}", file=sys.stderr)
    return 0


def _cmd_rule_feedback(args: argparse.Namespace) -> int:
    """记录规则 / 档案的应用与效果反馈。"""
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    try:
        event = rule_events.record_event(
            root,
            args.asset_id,
            args.event,
            project=args.project,
            task_id=args.task_id,
            note=args.note,
            source=args.source or "cli",
        )
    except rule_events.RuleEventError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(event, ensure_ascii=False, indent=2))
        return 0
    print(f"已记录反馈：{event['asset_id']} {event['event']}（{event['ts']}）")
    if event.get("note"):
        print(f"  备注：{event['note']}")
    return 0


def _cmd_audit(args: argparse.Namespace) -> int:
    """审计资产健康度（孤岛 / 效果异常 / 过时 / 重复 / 证据）。"""
    root = _resolve_vault_root(args)
    if root is None:
        return 1
    try:
        report = rule_health.audit_vault(
            root,
            stale_days=args.stale_days,
            review_days=args.review_days,
            orphan_days=args.orphan_days,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    items = report.get("assets") or []
    if args.kind:
        wanted = set(_split_csv(args.kind))
        items = [item for item in items if item.get("kind") in wanted]
    if args.status:
        items = [item for item in items if item.get("health") == args.status]
    if args.json:
        payload = dict(report)
        payload["assets"] = items
        payload["counts"] = {
            **report.get("counts", {}),
            "filtered_total": len(items),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    view = dict(report)
    view["assets"] = items
    print(rule_health.render_audit_report(view, limit=args.limit))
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

    p_project = sub.add_parser("project", help="项目登记与项目目录初始化")
    proj = p_project.add_subparsers(dest="project_command", required=True)
    p_proj_init = proj.add_parser("init", help="建立 projects/<项目>/ 目录、基础文档并登记到 INDEX.md")
    p_proj_init.add_argument("name", help="项目名（作为 projects/ 下的目录名）")
    p_proj_init.add_argument("--repo", default="", help="可选的本地代码仓库路径（写入 project.yaml 绑定）")
    p_proj_join = proj.add_parser("join", help="首次接入已有代码仓库：建项目档案并在仓库 AGENTS.md 留入口")
    p_proj_join.add_argument("repo", help="业务代码仓库目录")
    p_proj_join.add_argument("--name", default="", help="项目名（缺省用仓库目录名）")
    for _p in (p_proj_init, p_proj_join):
        _p.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
        _p.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
        _p.add_argument("--json", action="store_true", help="以 JSON 输出")
        _p.set_defaults(func=_cmd_project)
    p_proj_list = proj.add_parser("list", help="列出已有项目")
    p_proj_list.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_proj_list.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_proj_list.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_proj_list.set_defaults(func=_cmd_project)

    p_skill = sub.add_parser("skill", help="查看并安装金库技能到开发软件技能目录")
    skill = p_skill.add_subparsers(dest="skill_command", required=True)
    p_skill_list = skill.add_parser("list", help="列出金库里的技能包")
    p_skill_list.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_skill_list.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_skill_list.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_skill_list.set_defaults(func=_cmd_skill)
    p_skill_install = skill.add_parser("install", help="把指定技能安装到 <target>/<技能名>/")
    p_skill_install.add_argument("name", help="技能名（harness skill list 中的名称）")
    p_skill_install.add_argument("--target", required=True, help="开发软件的技能目录（会创建 <target>/<name>/）")
    p_skill_install.add_argument("--force", action="store_true", help="目标已有不同内容时允许覆盖")
    p_skill_install.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_skill_install.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_skill_install.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_skill_install.set_defaults(func=_cmd_skill)
    p_skill_status = skill.add_parser("status", help="检查已安装技能与金库源是否漂移")
    p_skill_status.add_argument("--target", required=True, help="开发软件的技能目录")
    p_skill_status.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_skill_status.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_skill_status.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_skill_status.set_defaults(func=_cmd_skill)
    p_skill_note = skill.add_parser("note", help="模型修改工具侧技能后记录变更原因与触发场景（客户端回传自动读取）")
    p_skill_note.add_argument("name", help="已安装到工具技能目录的技能名")
    p_skill_note.add_argument("--reason", required=True, help="为什么修改（模型填写）")
    p_skill_note.add_argument("--scenario", required=True, help="在什么场景下发现/触发（模型填写）")
    p_skill_note.add_argument("--source-tool", default="", help="来源工具名（可选）")
    p_skill_note.add_argument("--target", action="append", default=[], help="技能安装目录，可重复；缺省用登记目录")
    p_skill_note.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_skill_note.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_skill_note.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_skill_note.set_defaults(func=_cmd_skill)
    p_skill_versions = skill.add_parser(
        "versions", help="检查金库技能与各工具副本的版本号/内容哈希差异及重复副本"
    )
    p_skill_versions.add_argument(
        "--target", action="append", default=[], help="只检查指定技能目录，可重复；缺省扫描已登记与已知工具目录"
    )
    p_skill_versions.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_skill_versions.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_skill_versions.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_skill_versions.set_defaults(func=_cmd_skill)
    p_skill_pending = skill.add_parser("pending", help="扫描工具侧技能修改（只检查不回写）")
    p_skill_pending.add_argument("--target", action="append", default=[], help="技能安装目录，可重复；缺省用登记目录")
    p_skill_pending.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_skill_pending.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_skill_pending.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_skill_pending.set_defaults(func=_cmd_skill)
    p_skill_harvest = skill.add_parser("harvest", help="把工具侧技能修改回传金库（缺省自动读取模型便签）")
    p_skill_harvest.add_argument("--target", action="append", default=[], help="技能安装目录，可重复；缺省用登记目录")
    p_skill_harvest.add_argument("--reason", default="", help="变更原因（可选，缺省读取模型便签）")
    p_skill_harvest.add_argument("--scenario", default="", help="触发场景（可选，缺省读取模型便签）")
    p_skill_harvest.add_argument("--source-tool", default="", help="来源工具名（可选）")
    p_skill_harvest.add_argument("--dry-run", action="store_true", help="只检查并预演，不写金库")
    p_skill_harvest.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_skill_harvest.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_skill_harvest.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_skill_harvest.set_defaults(func=_cmd_skill)

    p_change = sub.add_parser("change", help="记录和查询规则/本体/技能变更的原因与场景")
    change_sub = p_change.add_subparsers(dest="change_command", required=True)
    for name, text in (("record", "写入一条变更记录"), ("list", "查询变更记录"), ("show", "查看单条变更记录")):
        p_change_item = change_sub.add_parser(name, help=text)
        p_change_item.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
        p_change_item.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
        p_change_item.add_argument("--json", action="store_true", help="以 JSON 输出")
        p_change_item.set_defaults(func=_cmd_change)
    p_change_record = change_sub.choices["record"]
    p_change_record.add_argument("--target", action="append", required=True, help="变更目标路径，可重复")
    p_change_record.add_argument("--reason", required=True, help="变更原因（必填）")
    p_change_record.add_argument("--scenario", required=True, help="触发场景（必填）")
    p_change_record.add_argument("--action", choices=["create", "update", "delete"], default="update")
    p_change_record.add_argument("--status", default="candidate", help="审核状态，缺省 candidate")
    p_change_record.add_argument("--source", default="manual", help="来源标记，缺省 manual")
    p_change_record.add_argument("--source-tool", default="", help="来源工具名")
    p_change_record.add_argument("--evidence", default="", help="证据或案例编号")
    p_change_record.add_argument("--project", default="", help="所属项目（可选）")
    p_change_list = change_sub.choices["list"]
    p_change_list.add_argument("--target", default="", help="按目标路径筛选")
    p_change_list.add_argument("--project", default="", help="按项目筛选")
    p_change_list.add_argument("--status", default="", help="按状态筛选")
    p_change_list.add_argument("--query", default="", help="按原因/场景/编号关键字筛选")
    p_change_list.add_argument("--limit", type=int, default=100)
    p_change_show = change_sub.choices["show"]
    p_change_show.add_argument("change_id", help="变更记录编号（如 C001）")

    p_error = sub.add_parser("error", help="查看和关闭本机失败收件箱（供模型下次读取并自修）")
    error_sub = p_error.add_subparsers(dest="error_command", required=True)
    p_error_list = error_sub.add_parser("list", help="列出失败记录")
    p_error_list.add_argument("--status", choices=["open", "resolved", "ignored", "all"], default="open")
    p_error_list.add_argument("--source", default="", help="按来源过滤，如 skills/service/changes")
    p_error_list.add_argument("--category", choices=["", *failures.CATEGORIES], default="")
    p_error_list.add_argument("--limit", type=int, default=50)
    p_error_list.set_defaults(func=_cmd_error)
    p_error_show = error_sub.add_parser("show", help="查看单条失败详情")
    p_error_show.add_argument("error_id", help="失败记录编号（如 E0001）")
    p_error_show.set_defaults(func=_cmd_error)
    for command_name, text in (("resolve", "标记为已解决"), ("ignore", "标记为忽略")):
        p_error_item = error_sub.add_parser(command_name, help=text)
        p_error_item.add_argument("error_ids", nargs="+", help="失败记录编号，可一次多个")
        p_error_item.add_argument("--by", default="", help="处理者，缺省 model（resolve）/ user（ignore）")
        p_error_item.add_argument("--resolution", default="", help="处理说明")
        p_error_item.set_defaults(func=_cmd_error)
    for p_error_item in [p_error_list, p_error_show, *[c for k, c in error_sub.choices.items() if k in ("resolve", "ignore")]]:
        p_error_item.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
        p_error_item.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
        p_error_item.add_argument("--json", action="store_true", help="以 JSON 输出")

    p_entry = sub.add_parser("entry-skill", help="刷新带实时金库路径的全局入口 Skill")
    p_entry.add_argument("--target", action="append", default=[], help="目标全局技能目录，可重复；缺省探测")
    p_entry.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_entry.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_entry.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_entry.set_defaults(func=_cmd_entry_skill)

    p_mcp = sub.add_parser("mcp", help="MCP 接入配置：打印 / 写入 / 检查状态")
    mcp_parser = p_mcp.add_subparsers(dest="mcp_command", required=True)
    p_mcp_print = mcp_parser.add_parser("print", help="打印标准 mcpServers 配置片段")
    p_mcp_status = mcp_parser.add_parser("status", help="检查各编码软件 MCP 配置是否指向当前金库")
    p_mcp_setup = mcp_parser.add_parser("setup", help="把 teamharness 条目合并进指定软件的 MCP 配置")
    p_mcp_setup.add_argument("--software", required=True, help="trae / claude_code / cursor / windsurf")
    p_mcp_setup.add_argument("--command", default="", help="MCP 启动命令，缺省当前 Python")
    for _mp in (p_mcp_print, p_mcp_status, p_mcp_setup):
        _mp.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
        _mp.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
        _mp.add_argument("--json", action="store_true", help="以 JSON 输出")
        _mp.set_defaults(func=_cmd_mcp)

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
    p_resume.add_argument("--cwd", default="", help="当前工作目录，用于按 project.yaml 绑定自动选项目")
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
    p_ctx.add_argument("--cwd", default="", help="当前工作目录，用于按 project.yaml 绑定自动选项目")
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
    p_inject.add_argument("--cwd", default="", help="当前工作目录，用于按 project.yaml 绑定自动选项目")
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
    p_mem_add.add_argument("--scope", default="", help="适用范围，逗号分隔（如 coding,project:demo）")
    p_mem_add.add_argument(
        "--status",
        choices=["confirmed", "inferred", "candidate", "deprecated"],
        default="confirmed",
        help="事实状态，缺省 confirmed",
    )
    p_mem_add.add_argument("--confidence", type=float, default=None, help="置信度 0~1（可选）")
    p_mem_add.add_argument("--valid-from", default="", help="生效日期 YYYY-MM-DD（可选）")
    p_mem_add.add_argument("--valid-to", default="", help="失效日期 YYYY-MM-DD（可选）")
    p_mem_add.add_argument("--evidence", default="", help="证据来源 ID，逗号分隔（可选）")
    p_mem_add.add_argument("--evidence-notes", default="", help="证据摘要，逗号分隔（可选）")
    p_mem_add.add_argument("--supersedes", default="", help="被本条替代的资产 ID，逗号分隔")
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

    p_mem_search = mem.add_parser("search", help="混合检索个人档案 / 规则 / 概念（BM25 + 图谱扩展）")
    p_mem_search.add_argument("query", nargs="?", default="", help="查询词（可省略以列出当前有效节点）")
    p_mem_search.add_argument("--kind", default="", help="限定类型，逗号分隔：memory,rule,gotcha,scenario,concept")
    p_mem_search.add_argument("--project", default="", help="限定项目（包含全局资产）")
    p_mem_search.add_argument("--entity", default="", help="以实体名作为检索起点")
    p_mem_search.add_argument("--scope", default="", help="限定适用范围（如 coding / communication）")
    p_mem_search.add_argument("--as-of", default="", help="按日期快照检索 YYYY-MM-DD")
    p_mem_search.add_argument("--depth", type=int, default=1, help="图扩展跳数 0~2")
    p_mem_search.add_argument("--limit", type=int, default=10, help="返回条数上限")
    p_mem_search.add_argument("--include-inactive", action="store_true", help="包含已失效 / 未来生效条目")
    p_mem_search.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_mem_search.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_mem_search.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_mem_search.set_defaults(func=_cmd_memory_search)

    p_mem_entity = mem.add_parser("entity", help="查一个实体的信息与关系网")
    p_mem_entity.add_argument("name", help="实体名 / 别名 / 资产 ID")
    p_mem_entity.add_argument("--kind", default="", help="限定返回类型，逗号分隔")
    p_mem_entity.add_argument("--as-of", default="", help="按日期快照查询 YYYY-MM-DD")
    p_mem_entity.add_argument("--depth", type=int, default=1, help="关系扩展跳数")
    p_mem_entity.add_argument("--limit", type=int, default=20, help="返回条数上限")
    p_mem_entity.add_argument("--include-inactive", action="store_true", help="包含已失效条目")
    p_mem_entity.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_mem_entity.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_mem_entity.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_mem_entity.set_defaults(func=_cmd_memory_entity)

    p_mem_timeline = mem.add_parser("timeline", help="查看实体的节点 / 关系 / 观察时间线")
    p_mem_timeline.add_argument("name", help="实体名 / 别名 / 资产 ID")
    p_mem_timeline.add_argument("--limit", type=int, default=50, help="返回事件上限")
    p_mem_timeline.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_mem_timeline.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_mem_timeline.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_mem_timeline.set_defaults(func=_cmd_memory_timeline)

    p_mem_remember = mem.add_parser("remember", help="写入一条短期观察（只进本机侧车，不进 Git）")
    p_mem_remember.add_argument("text", help="观察内容")
    p_mem_remember.add_argument(
        "--category",
        choices=list(memory.CATEGORIES),
        default=memory.CATEGORY_PREFERENCE,
        help="观察分类",
    )
    p_mem_remember.add_argument("--scope", default="", help="适用范围，逗号分隔")
    p_mem_remember.add_argument("--evidence", default="", help="证据来源，逗号分隔")
    p_mem_remember.add_argument("--source", default="model", help="来源标记")
    p_mem_remember.add_argument("--occurred-at", default="", help="发生时间 ISO 格式（测试 / 导入用）")
    p_mem_remember.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_mem_remember.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_mem_remember.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_mem_remember.set_defaults(func=_cmd_memory_remember)

    p_mem_obs = mem.add_parser("observations", help="列出短期观察")
    p_mem_obs.add_argument("--status", default="pending", help="pending / needs_review / consolidated / discarded（空串为全部）")
    p_mem_obs.add_argument("--include-expired", action="store_true", help="包含已过期观察")
    p_mem_obs.add_argument("--limit", type=int, default=200, help="返回条数上限")
    p_mem_obs.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_mem_obs.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_mem_obs.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_mem_obs.set_defaults(func=_cmd_memory_observations)

    p_mem_cons = mem.add_parser("consolidate", help="把短期观察整理为个人记忆与关系边")
    p_mem_cons.add_argument("--no-llm", action="store_true", help="不调模型，只做确定性去重")
    p_mem_cons.add_argument("--dry-run", action="store_true", help="只让模型给出计划，不写 vault 与侧车")
    p_mem_cons.add_argument("--limit", type=int, default=memory_consolidate.MAX_OBSERVATIONS, help="单批观察上限")
    p_mem_cons.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_mem_cons.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_mem_cons.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_mem_cons.set_defaults(func=_cmd_memory_consolidate)

    p_mem_profile = mem.add_parser("profile", help="查看个人画像（按主题取偏好 / 信息 / 关系）")
    p_mem_profile.add_argument("topic", nargs="?", default="", help="主题 / 实体名（可选）")
    p_mem_profile.add_argument("--as-of", default="", help="按日期快照查询 YYYY-MM-DD")
    p_mem_profile.add_argument("--include-candidate", action="store_true", help="包含候选状态条目")
    p_mem_profile.add_argument("--limit", type=int, default=30, help="返回条数上限")
    p_mem_profile.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_mem_profile.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_mem_profile.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_mem_profile.set_defaults(func=_cmd_memory_profile)

    p_graph = sub.add_parser("graph", help="记忆图谱侧车（SQLite 派生索引，可重建）")
    graph = p_graph.add_subparsers(dest="graph_command", required=True)
    p_graph_rebuild = graph.add_parser("rebuild", help="从 vault 全量重建记忆图谱")
    p_graph_rebuild.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_graph_rebuild.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_graph_rebuild.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_graph_rebuild.set_defaults(func=_cmd_graph_rebuild)

    p_graph_status = graph.add_parser("status", help="查看记忆图谱状态")
    p_graph_status.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_graph_status.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_graph_status.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_graph_status.set_defaults(func=_cmd_graph_status)

    p_seed = sub.add_parser("seed", help="导入内置种子规则包（幂等）")
    seed_sub = p_seed.add_subparsers(dest="seed_command", required=True)
    p_seed_import = seed_sub.add_parser("import", help="导入指定种子包到当前 vault")
    p_seed_import.add_argument("--pack", default=seeds.DEFAULT_PACK, help="种子包名，缺省 baseline")
    p_seed_import.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_seed_import.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_seed_import.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_seed_import.set_defaults(func=_cmd_seed_import)

    p_asset = sub.add_parser("asset", help="正式写入规则 / 踩坑 / 场景 / 个人档案（自动编号、去重、刷新图谱）")
    asset_sub = p_asset.add_subparsers(dest="asset_command", required=True)
    p_asset_add = asset_sub.add_parser("add", help="写入一条资产")
    p_asset_add.add_argument("kind", choices=list(assets.ASSET_WRITE_KINDS), help="资产类型")
    p_asset_add.add_argument("body", help="资产正文（一句可独立理解的陈述 / 复现步骤 / 场景说明）")
    p_asset_add.add_argument("--project", default="", help="所属项目（项目规则 / 踩坑 / 场景必填）")
    p_asset_add.add_argument("--title", default="", help="标题，缺省取正文前 40 字")
    p_asset_add.add_argument("--category", default="", help="分类（与个人档案 / 规则共用分类组）")
    p_asset_add.add_argument("--tags", default="", help="标签，逗号分隔")
    p_asset_add.add_argument("--aliases", default="", help="别名 / 常用说法，逗号分隔")
    p_asset_add.add_argument("--related", default="", help="关联的其他资产 ID，逗号分隔")
    p_asset_add.add_argument(
        "--status",
        choices=["confirmed", "inferred", "candidate", "deprecated"],
        default="confirmed",
        help="事实状态，缺省 confirmed",
    )
    p_asset_add.add_argument("--confidence", type=float, default=None, help="置信度 0~1（可选）")
    p_asset_add.add_argument("--scope", default="", help="适用范围，逗号分隔（可选）")
    p_asset_add.add_argument("--valid-from", default="", help="生效日期 YYYY-MM-DD")
    p_asset_add.add_argument("--valid-to", default="", help="失效日期 YYYY-MM-DD")
    p_asset_add.add_argument("--evidence", default="", help="证据来源 ID，逗号分隔")
    p_asset_add.add_argument("--evidence-notes", default="", help="证据摘要，逗号分隔")
    p_asset_add.add_argument("--supersedes", default="", help="被本条替代的资产 ID，逗号分隔")
    p_asset_add.add_argument("--source", default="manual", help="来源标记，缺省 manual")
    p_asset_add.add_argument("--asset-id", default="", help="显式指定资产 ID（可选）")
    p_asset_add.add_argument("--scenario", default="", help="踩坑对应的场景编号（如 S0001，踩坑必填）")
    p_asset_add.add_argument("--trigger-context", default="", help="场景触发上下文（场景类型可选）")
    p_asset_add.add_argument("--expected-behavior", default="", help="场景期望行为（场景类型可选）")
    p_asset_add.add_argument("--reason", default="", help="变更原因（与 --change-scenario 同时提供时自动写变更记录）")
    p_asset_add.add_argument("--change-scenario", default="", help="触发场景（与 --reason 同时提供时自动写变更记录）")
    p_asset_add.add_argument("--source-tool", default="", help="来源工具名（可选）")
    p_asset_add.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_asset_add.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_asset_add.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_asset_add.set_defaults(func=_cmd_asset_add)

    p_rule = sub.add_parser("rule", help="规则使用反馈与开发端预升维提交")
    rule_sub = p_rule.add_subparsers(dest="rule_command", required=True)
    p_rule_submit = rule_sub.add_parser("submit", help="开发端预升维提交候选规则 / 踩坑")
    p_rule_submit.add_argument("body", help="开发端升维后的正文")
    p_rule_submit.add_argument("--kind", choices=["rule", "gotcha"], default="rule", help="资产类型")
    p_rule_submit.add_argument("--project", required=True, help="所属项目（必填）")
    p_rule_submit.add_argument("--title", default="", help="标题（可选）")
    p_rule_submit.add_argument("--scope", default="", help="scope 假设，逗号分隔")
    p_rule_submit.add_argument("--scope-hypothesis", default="", help="为什么这样定 scope、何时扩大或收紧")
    p_rule_submit.add_argument("--evidence", default="", help="证据来源 ID，逗号分隔")
    p_rule_submit.add_argument("--evidence-notes", default="", help="证据摘要，逗号分隔")
    p_rule_submit.add_argument("--trigger-context", default="", help="踩坑/场景触发上下文")
    p_rule_submit.add_argument("--expected-behavior", default="", help="踩坑/场景期望行为")
    p_rule_submit.add_argument("--scenario", default="", help="已有场景编号（如 S0001）")
    p_rule_submit.add_argument("--confidence", type=float, default=None, help="置信度 0~1")
    p_rule_submit.add_argument(
        "--self-check",
        default="",
        help="开发端同轮自检 JSON 对象（generalizable/scope_fit/misleading_risk/confidence/verdict/reason）",
    )
    p_rule_submit.add_argument(
        "--behavior-test",
        default="",
        help="开发端子 agent 行为对照证据 JSON（method/isolation/probes）",
    )
    p_rule_submit.add_argument(
        "--trigger-event", default="user_correction", help="触发信号（error/corrected/gotcha 等）"
    )
    p_rule_submit.add_argument("--source", default="cli", help="来源标记，缺省 cli")
    p_rule_submit.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_rule_submit.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_rule_submit.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_rule_submit.set_defaults(func=_cmd_rule_submit)
    p_rule_fb = rule_sub.add_parser("feedback", help="记录规则 / 档案被应用、成功或失败等反馈")
    p_rule_fb.add_argument("asset_id", help="资产 ID（如 R001 或 demo/R001）")
    p_rule_fb.add_argument("event", choices=list(rule_events.FEEDBACK_EVENTS), help="反馈事件类型")
    p_rule_fb.add_argument("--project", default="", help="项目名（可选）")
    p_rule_fb.add_argument("--task-id", default="", help="任务标识（可选）")
    p_rule_fb.add_argument("--note", default="", help="简短备注，不要写对话原文或密钥")
    p_rule_fb.add_argument("--source", default="cli", help="来源标记，缺省 cli")
    p_rule_fb.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_rule_fb.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_rule_fb.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_rule_fb.set_defaults(func=_cmd_rule_feedback)

    p_audit = sub.add_parser("audit", help="审计资产健康度（孤岛 / 效果异常 / 过时 / 重复 / 证据）")
    p_audit.add_argument("--kind", default="", help="只看某类资产，逗号分隔：rule,gotcha,scenario,memory")
    p_audit.add_argument(
        "--status",
        choices=list(rule_health.HEALTH_VALUES),
        default="",
        help="只看某个健康状态",
    )
    p_audit.add_argument("--stale-days", type=int, default=30, help="有效期临近阈值（天）")
    p_audit.add_argument("--review-days", type=int, default=180, help="长期未更新阈值（天）")
    p_audit.add_argument("--orphan-days", type=int, default=30, help="使用孤岛阈值（天）")
    p_audit.add_argument("--limit", type=int, default=50, help="文本输出条数上限")
    p_audit.add_argument("--account", default="", help="账号名，缺省用当前激活账号")
    p_audit.add_argument("--local-root", default=None, help="vault 目录，缺省用 profile 记录")
    p_audit.add_argument("--json", action="store_true", help="以 JSON 输出")
    p_audit.set_defaults(func=_cmd_audit)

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
