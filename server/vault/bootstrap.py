"""换机 / 换账号的一条命令入口：bootstrap。

流程固定六步，每一步都可单独成功或失败，失败即中止后续步骤并回报原因：

1. profile：确保账号在本机的 profile 存在，并激活该账号（换账号即切目录）
2. workspace：把 vault 弄到本机（已有则复用，有 URL 则部分克隆，无 URL 则本地初始化）
3. layout：补齐仓库骨架（只创建缺的，不动已有正文）
4. detect：探测本机装了哪些 coding 软件
5. materialize：把 harness 物化到各软件记忆目录
6. context：生成上下文快照（本体背景 + 各项目续接简报），供 agent 开场直接读；
   MCP 的 get_context 与 CLI 的 context / inject 读的是同一份本地数据

为什么快照写在机关目录而不是仓库里：它是**这台机器**的产物（含本机路径、软件清单），
写进仓库会被带到下一台机器上，造成误导；而它又必须跨会话可读，所以落在 profile 目录。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from server.vault.git_ops import (
    GitCommandError,
    clone_repo,
    ensure_identity,
    head_sha,
    init_repo,
    is_repo,
)
from server.vault.layout import ensure_layout, vault_summary
from server.vault.materialize import MaterializeReport, detect_softwares, materialize
from server.vault.paths import account_slug
from server.vault.profile import Profile, ensure_profile, set_active_account
from server.vault.resume import build_resume, render_resume

# 上下文快照文件名（放在 profile 目录内）
CONTEXT_FILENAME = "context.md"

# 注入时 MEMORY.md 的截断长度：常驻上下文必须短，超长会挤占模型的可用窗口
_IDENTITY_MAX_CHARS = 3000

# 快照里最多给几个项目生成续接简报（项目多时只取目录序靠前的）
_CONTEXT_PROJECT_LIMIT = 5

# 每个项目续接简报里带多少条相关规则
_CONTEXT_TOP_K = 5


class WorkspaceError(RuntimeError):
    """工作区准备失败（目录冲突、克隆失败等），CLI 直接展示其消息。"""


@dataclass
class Step:
    """单个步骤的执行结果。"""

    name: str
    ok: bool
    detail: str = ""


@dataclass
class BootstrapResult:
    """bootstrap 汇总。"""

    account: str = ""
    device_id: str = ""
    local_root: str = ""
    steps: list[Step] = field(default_factory=list)
    materialize_report: MaterializeReport | None = None
    context_text: str = ""
    context_path: str = ""
    summary: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """全部步骤成功才算成功。"""
        return bool(self.steps) and all(step.ok for step in self.steps)

    def failed_step(self) -> Step | None:
        """返回第一个失败步骤（CLI 用它决定退出码与提示）。"""
        for step in self.steps:
            if not step.ok:
                return step
        return None

    def to_dict(self) -> dict[str, Any]:
        """结构化输出。"""
        return {
            "account": self.account,
            "device_id": self.device_id,
            "local_root": self.local_root,
            "ok": self.ok,
            "steps": [{"name": s.name, "ok": s.ok, "detail": s.detail} for s in self.steps],
            "materialize": self.materialize_report.to_dict() if self.materialize_report else None,
            "context_path": self.context_path,
            "summary": self.summary,
        }


def default_local_root(account: str) -> Path:
    """账号默认的 vault 落盘位置。

    放在用户主目录下的独立目录，而不是藏进机关目录：
    vault 是用户会自己 `cd` 进去看、自己 `git log` 的东西，必须可见。
    多账号时按账号名分子目录，避免两个账号抢同一个仓库。
    """
    return Path.home() / "harness-vaults" / account_slug(account)


def _prepare_workspace(root: Path, vault_url: str, *, dry_run: bool) -> Step:
    """准备 vault 工作区：复用 / 克隆 / 初始化 三选一。"""
    if is_repo(root):
        sha = head_sha(root)
        detail = f"复用已有仓库（HEAD {sha[:8] or '空仓库'}）：{root}"
        return Step("workspace", True, detail)

    # 目录已存在且有内容但不是仓库：拒绝执行，绝不替用户删东西
    if root.exists() and any(root.iterdir()):
        return Step(
            "workspace",
            False,
            f"目录非空且不是 Git 仓库：{root}；请换 --local-root，或确认后手动清理该目录",
        )

    if dry_run:
        what = "克隆" if vault_url else "初始化"
        return Step("workspace", True, f"[预演] 将{what}到 {root}")

    try:
        if vault_url:
            clone_repo(vault_url, root)
            return Step("workspace", True, f"已克隆 {vault_url} → {root}")
        init_repo(root)
        ensure_identity(root)
        return Step("workspace", True, f"已本地初始化仓库（尚未配置远端）：{root}")
    except (GitCommandError, FileNotFoundError) as exc:
        return Step("workspace", False, str(exc))


def build_context(
    root: Path,
    *,
    account: str,
    device_id: str,
    summary: dict[str, Any] | None = None,
) -> str:
    """生成上下文快照正文。

    设计取向：只放「agent 开场必须知道」的东西（我是谁、有哪些项目、上次停在哪），
    不放具体规则正文——规则由召回按需取，塞进快照等于把上下文窗口提前耗尽。
    """
    data = summary if summary is not None else vault_summary(root)
    lines: list[str] = [
        "# 上下文快照",
        "",
        f"- 账号：{account}",
        f"- 设备：{device_id}",
        f"- 仓库：{root}",
        f"- HEAD：{head_sha(root)[:8] or '空仓库'}",
        f"- 生成时间：见文件时间（本文件每次 bootstrap 重写）",
        "",
    ]

    identity_path = root / "MEMORY.md"
    if identity_path.is_file():
        try:
            identity = identity_path.read_text(encoding="utf-8").strip()
        except OSError:
            identity = ""
        if identity:
            # 快照里已经有「本体背景」这一节标题，去掉原文件的同名 H1，避免出现两层重复标题
            body_lines = identity.splitlines()
            if body_lines and body_lines[0].lstrip().startswith("# "):
                body_lines = body_lines[1:]
            identity = "\n".join(body_lines).lstrip()
            if len(identity) > _IDENTITY_MAX_CHARS:
                identity = identity[:_IDENTITY_MAX_CHARS] + "\n\n（已截断，完整内容见仓库 MEMORY.md）"
            lines.extend(["## 本体背景（来自 MEMORY.md）", "", identity, ""])

    projects = data.get("projects") or []
    lines.append("## 项目")
    if projects:
        for name in projects:
            lines.append(f"- {name}")
    else:
        lines.append("- （暂无项目目录；新项目请放在 projects/<项目名>/ 并在 INDEX.md 登记）")
    lines.append("")

    # 续接简报放在快照里：换机后第一句话就带着上次进度，不需要人复述
    for name in projects[:_CONTEXT_PROJECT_LIMIT]:
        try:
            brief = build_resume(root, project=name, top_k=_CONTEXT_TOP_K)
        except (OSError, ValueError):
            continue
        lines.append(render_resume(brief, heading_level=2).rstrip())
        lines.append("")

    latest = data.get("latest_conversations") or []
    lines.append("## 最近会话")
    if latest:
        for rel in latest:
            lines.append(f"- {rel}")
    else:
        lines.append("- （暂无会话记录；M2 的采集器接入后会自动出现在这里）")
    lines.append("")

    harness = data.get("harness") or {}
    if harness:
        tally = "，".join(f"{k} {v}" for k, v in harness.items())
        lines.extend(["## harness 资产", f"- {tally}（合计 {data.get('harness_total', 0)}）", ""])

    return "\n".join(lines)


def _write_context(path: Path, text: str) -> None:
    """写上下文快照（原子替换）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".md.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def bootstrap(
    account: str,
    *,
    vault_url: str = "",
    local_root: Path | str | None = None,
    device_id: str = "",
    force: bool = False,
    dry_run: bool = False,
    softwares: Iterable[str] | None = None,
    skip_materialize: bool = False,
) -> BootstrapResult:
    """一条命令恢复某账号在本机的全部上下文。

    Args:
        account: 账号名（原样保存；目录名会做安全折叠）。
        vault_url: 远端仓库地址；为空表示本地初始化一个新仓库。
        local_root: 本机落盘位置；None 用 `default_local_root(account)`。
        device_id: 仅测试或迁移时显式指定；正常情况由 profile 生成并复用。
        force: 透传给物化阶段，允许覆盖本机内容不同的文件。
        dry_run: 预演：不写文件、不建仓库、不物化。
        softwares: 显式指定要物化的软件，None 表示按探测结果。
        skip_materialize: 只做准备与快照，不写各软件目录（用于排障）。

    Returns:
        BootstrapResult：逐步结果 + 物化明细 + 快照路径。
    """
    result = BootstrapResult(account=account.strip())

    if not result.account:
        result.steps.append(Step("profile", False, "账号名为空，无法 bootstrap"))
        return result

    # --- 1. profile -------------------------------------------------------
    if dry_run:
        profile = Profile(account=result.account, device_id=device_id or "(预演未生成)")
        result.steps.append(Step("profile", True, f"[预演] 将创建/复用账号 profile：{result.account}"))
    else:
        try:
            profile = ensure_profile(
                result.account,
                vault_url=vault_url,
                local_root=str(local_root) if local_root else "",
                device_id=device_id,
            )
            set_active_account(result.account)
            result.steps.append(
                Step("profile", True, f"账号 {profile.account}，device_id={profile.device_id}")
            )
        except (OSError, ValueError) as exc:
            result.steps.append(Step("profile", False, f"创建 profile 失败：{exc}"))
            return result

    result.device_id = profile.device_id
    root = Path(local_root) if local_root else Path(profile.local_root or default_local_root(result.account))
    result.local_root = str(root)

    # --- 2. workspace -----------------------------------------------------
    # 命令行没给仓库地址时回落到 login 时记进 profile 的那个。
    # 少了这一步，「login --vault-url ... 然后 bootstrap」会静默建出一个
    # 没有远端的本地仓库——用户以为连上了，实际同步永远无事可做。
    effective_url = vault_url or profile.vault_url
    step = _prepare_workspace(root, effective_url, dry_run=dry_run)
    result.steps.append(step)
    if not step.ok:
        return result

    # 记录 vault 路径回 profile，供下次 status / sync 直接复用
    if not dry_run and profile.local_root != str(root):
        profile.local_root = str(root)
        from server.vault.profile import save_profile

        save_profile(profile)

    # --- 3. layout --------------------------------------------------------
    if dry_run:
        result.steps.append(Step("layout", True, f"[预演] 将补齐骨架目录与默认文件：{root}"))
    else:
        try:
            layout = ensure_layout(root, account=result.account)
            detail = (
                f"新增 {len(layout.created_dirs)} 个目录、{len(layout.created_files)} 个文件"
                f"，跳过 {len(layout.skipped_files)} 个已存在文件"
            )
            result.steps.append(Step("layout", True, detail))
        except (OSError, ValueError) as exc:
            result.steps.append(Step("layout", False, f"初始化骨架失败：{exc}"))
            return result

    # --- 4. detect --------------------------------------------------------
    if dry_run:
        found = []
        result.steps.append(Step("detect", True, "[预演] 跳过软件探测"))
    else:
        found = detect_softwares()
        result.steps.append(
            Step("detect", True, "本机软件：" + ("、".join(found) if found else "（未探测到已知软件）"))
        )

    # --- 5. entry skill（TH 运行时刷新带实时路径的全局入口 Skill） -------------
    if dry_run:
        result.steps.append(Step("entry", True, "[预演] 跳过全局入口 Skill 刷新"))
    else:
        try:
            from server.vault.entry_skill import write_entry_skill

            entry = write_entry_skill(root)
            targets = [item["target"] for item in entry["actions"]]
            detail = f"写入 {entry['written']} 处" + ("：" + "、".join(targets) if targets else "（未探测到全局技能目录）")
            result.steps.append(Step("entry", True, detail))
        except OSError as exc:
            result.steps.append(Step("entry", False, f"刷新全局入口 Skill 失败：{exc}"))

    # --- 6. materialize ---------------------------------------------------
    if skip_materialize:
        result.steps.append(Step("materialize", True, "已按参数跳过物化"))
    elif dry_run:
        result.steps.append(Step("materialize", True, "[预演] 跳过物化"))
    else:
        targets = list(softwares) if softwares is not None else found
        report = materialize(
            root,
            account=result.account,
            softwares=targets,
            force=force,
            dry_run=False,
        )
        result.materialize_report = report
        counts = report.counts()
        detail = (
            f"写入 {counts.get('copied', 0)}、跳过 {counts.get('skipped', 0)}、"
            f"冲突 {counts.get('conflict', 0)}、失败 {counts.get('error', 0)}"
        )
        if report.notes:
            detail += "；" + "；".join(report.notes)
        if report.errors:
            detail += "；" + "；".join(report.errors[:3])
        result.steps.append(Step("materialize", report.ok, detail))
        if not report.ok:
            return result

    # --- 7. context -------------------------------------------------------
    summary = vault_summary(root)
    result.summary = summary
    text = build_context(root, account=result.account, device_id=result.device_id, summary=summary)
    result.context_text = text

    if dry_run:
        result.steps.append(Step("context", True, "[预演] 未写上下文快照"))
        return result

    try:
        from server.vault.paths import profile_dir

        context_path = profile_dir(result.account) / CONTEXT_FILENAME
        _write_context(context_path, text)
        result.context_path = str(context_path)
        result.steps.append(Step("context", True, f"已写上下文快照：{context_path}"))
    except OSError as exc:
        result.steps.append(Step("context", False, f"写上下文快照失败：{exc}"))

    return result


__all__ = [
    "BootstrapResult",
    "CONTEXT_FILENAME",
    "Step",
    "WorkspaceError",
    "bootstrap",
    "build_context",
    "default_local_root",
]
