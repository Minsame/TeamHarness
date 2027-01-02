"""vault 同步编排：预演 → 提交 → fetch → 三向裁决 → 推送。

设计前提（与第 4 节一致）：**本机磁盘是写时权威**。同步不是实时一致性协议，
而是间歇的批量搬运；因此这里的裁决一律倾向本地，远端只在「本地没动过」时
才被接受。

为什么不做三方文本合并：规则文件是断言式短句，git 的合并能在语法上成功、
却在语义上产出一条谁都没写过的规则。这种「静默错误规则」比一次明确冲突
危险得多。所以两侧都改时一律本机赢，远端整份落到 sync-conflicts/ 供人事后看。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from server.vault import git_ops, sync_config
from server.vault.layout import CONFIG_DIR, VAULT_CONFIG_FILENAME, repair_core_files

# 冲突留档目录（相对 vault 根）。它属于本地审计材料，不该随仓库传播，
# 所以 layout 会把它写进 .gitignore。
CONFLICT_DIRNAME = "sync-conflicts"

# 同步日志（相对 vault 根），只追加不轮转：个人量级一年也就几十 KB
SYNC_LOG_RELPATH = ".teamharness/sync.log"

# 判断「远端是否真的动过」时用到的状态字母
_DELETED = "D"


@dataclass
class SyncStep:
    """单步结果，供 CLI 逐行打印。"""

    name: str
    ok: bool
    detail: str = ""


@dataclass
class SyncPlan:
    """预演结果：这次同步会发生什么，先讲清楚再动手。

    存在的意义是提前暴露分叉：三天没同步、两边各改一堆，直接合会大面积
    撞车；先把重叠数量报出来，人看到数字大就知道该先看一眼。
    """

    can_proceed: bool = False
    reason: str = ""
    has_remote: bool = False
    branch: str = ""
    local_sha: str = ""
    remote_sha: str = ""
    base_sha: str = ""
    local_changes: dict[str, str] = field(default_factory=dict)
    remote_changes: dict[str, str] = field(default_factory=dict)
    overlapping: list[str] = field(default_factory=list)
    dirty: list[str] = field(default_factory=list)
    same: bool = False

    @property
    def remote_only(self) -> list[str]:
        """只有远端改过的文件——这些可以安全接受，不会盖掉本地工作。"""
        return [p for p in self.remote_changes if p not in self.local_changes]

    @property
    def local_only(self) -> list[str]:
        """只有本地改过的文件——保持不动，已在本地提交里。"""
        return [p for p in self.local_changes if p not in self.remote_changes]

    def to_dict(self) -> dict:
        return {
            "can_proceed": self.can_proceed,
            "reason": self.reason,
            "has_remote": self.has_remote,
            "branch": self.branch,
            "local_sha": self.local_sha,
            "remote_sha": self.remote_sha,
            "base_sha": self.base_sha,
            "local_changes": self.local_changes,
            "remote_changes": self.remote_changes,
            "overlapping": self.overlapping,
            "dirty": self.dirty,
            "same": self.same,
        }


@dataclass
class SyncResult:
    """同步结果。"""

    ok: bool = False
    dry_run: bool = False
    plan: SyncPlan | None = None
    steps: list[SyncStep] = field(default_factory=list)
    committed: bool = False
    pushed: bool = False
    fast_forwarded: bool = False
    # 从远端取过来的文件（本地未改动）
    taken_from_remote: list[str] = field(default_factory=list)
    # 两侧都改、最终保留本机版本的文件
    kept_local: list[str] = field(default_factory=list)
    # 落进 sync-conflicts/<时间戳>/ 的远端版本文档
    archived: list[str] = field(default_factory=list)
    # 被项目开关排除、未随本次出站提交的本机改动
    skipped_upload: list[str] = field(default_factory=list)
    # 本次关闭出站上传的项目
    disabled_projects: list[str] = field(default_factory=list)
    # 冲突留档目录（绝对路径），CLI 直接展示给人
    conflict_dir: str = ""
    message: str = ""
    push_remote: str = ""
    push_branch: str = ""

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "dry_run": self.dry_run,
            "committed": self.committed,
            "pushed": self.pushed,
            "fast_forwarded": self.fast_forwarded,
            "taken_from_remote": self.taken_from_remote,
            "kept_local": self.kept_local,
            "archived": self.archived,
            "skipped_upload": self.skipped_upload,
            "disabled_projects": self.disabled_projects,
            "conflict_dir": self.conflict_dir,
            "message": self.message,
            "push_remote": self.push_remote,
            "push_branch": self.push_branch,
            "steps": [{"name": s.name, "ok": s.ok, "detail": s.detail} for s in self.steps],
            "plan": self.plan.to_dict() if self.plan else None,
        }


def _remote_ref(remote: str, branch: str) -> str:
    """远端跟踪引用的完整名，如 origin/main。"""
    return f"{remote}/{branch}"


def _timestamp() -> str:
    """冲突目录名用时间戳。

    刻意不用冒号：Windows 下 `:` 是非法文件名字符，`2026-12-14T15:30` 直接建目录会失败。
    """
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _write_text(target: Path, content: str) -> None:
    """按 UTF-8 + LF 写文件。

    必须显式 newline="\n"：Python 在 Windows 上默认把 \n 转成 \r\n，
    而 git show 读出来的是 \n 文本；一转一换会让整份文件在 git 眼里全变了，
    下一次 diff 直接爆出几千行假改动。
    """
    if not isinstance(content, str):
        # 必须先校验再 open("w")：否则内容异常时会先截断原文件再抛错，造成数据丢失。
        raise TypeError(f"写入 {target} 的内容必须是字符串，实际为 {type(content).__name__}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)


def _git_error_detail(errors: list[str]) -> str:
    """把 git stderr 压成适合展示给用户的一行原因。"""
    if not errors:
        return ""
    lines = [line.strip() for line in errors[-1].splitlines() if line.strip()]
    if not lines:
        return ""
    # 首行通常是 fatal / Permission denied 关键原因，尾部是补充说明
    if len(lines) <= 3:
        parts = lines
    else:
        parts = [lines[0], *lines[-2:]]
    return "；".join(parts)[:300]


def _with_git_error(prefix: str, err: str) -> str:
    return f"{prefix}：{err}" if err else prefix


def _push_with_error(
    base: Path,
    *,
    remote: str,
    branch: str = "",
    target_branch: str = "",
    set_upstream: bool = False,
    force: bool = False,
    result: SyncResult | None = None,
) -> tuple[bool, str]:
    dest_branch = target_branch or branch
    if result is not None and dest_branch not in ("main", "master"):
        merged, detail = _reconcile_diverged_target(base, remote, dest_branch, result)
        if not merged:
            return False, detail or "请求分支历史合并失败"
    errors: list[str] = []
    kwargs = {
        "remote": remote,
        "branch": branch,
        "set_upstream": set_upstream,
        "error_out": errors,
    }
    if target_branch and target_branch != branch:
        kwargs["target_branch"] = target_branch
    if force:
        kwargs["force"] = True
    pushed = git_ops.push(base, **kwargs)
    return pushed, _git_error_detail(errors)


def _reconcile_diverged_target(
    base: Path,
    remote: str,
    target_branch: str,
    result: SyncResult,
) -> tuple[bool, str]:
    """把领先/分叉的远端请求分支历史并进本地，避免 non-fast-forward 拒绝。

    请求分支可能留着旧客户端提交，而本地 main 已被重置或快进到别的历史。
    不能强推覆盖远端提交；这里按与 main 相同的规则做逐文件三向裁决：
    远端独有改动取远端，双方都改保留本地并留档，再用 -s ours 记入第二父提交。
    """
    target_ref = _remote_ref(remote, target_branch)
    target_sha = git_ops.rev_parse(base, target_ref)
    head_sha = git_ops.head_sha(base)
    if not target_sha or not head_sha or target_sha == head_sha:
        return True, ""
    if _is_ancestor(base, target_sha, head_sha):
        return True, ""
    base_sha = git_ops.merge_base(base, head_sha, target_sha)
    conflict_dir = Path(result.conflict_dir) if result.conflict_dir else (
        base / CONFLICT_DIRNAME / _timestamp()
    )
    if not base_sha:
        archived = _archive_whole_tree(base, target_sha, conflict_dir)
        result.conflict_dir = str(conflict_dir)
        result.archived.append("<请求分支整棵树>")
        merged = _merge_history_keep_local(base, target_sha, unrelated=True)
        detail = f"无共同历史，远端请求分支 {archived} 个文件已留档"
    else:
        result.conflict_dir = str(conflict_dir)
        local_changes = git_ops.changed_status(base, base_sha, head_sha)
        target_changes = git_ops.changed_status(base, base_sha, target_sha)
        for rel_path, status in target_changes.items():
            if rel_path in local_changes:
                _keep_local_target_change(
                    base, target_sha, rel_path, status, conflict_dir, result
                )
            else:
                _apply_target_change(base, target_sha, rel_path, status, result)
        merged = _merge_history_keep_local(base, target_sha)
        detail = f"已合并远端请求分支 {target_sha[:8]} 的历史与独有改动"
    if not merged:
        return False, f"合并远端请求分支 {target_sha[:8]} 历史失败"
    if not _commit_merged_target(base, target_sha, result.disabled_projects):
        return False, f"提交请求分支 {target_sha[:8]} 合并结果失败"
    result.committed = True
    result.steps.append(SyncStep("合并请求分支", True, detail))
    return True, ""


def _keep_local_target_change(
    base: Path,
    target_sha: str,
    rel_path: str,
    status: str,
    conflict_dir: Path,
    result: SyncResult,
) -> None:
    result.kept_local.append(rel_path)
    if status == _DELETED:
        conflict_dir.mkdir(parents=True, exist_ok=True)
        _write_text(
            conflict_dir / f"{rel_path}.remote-deleted",
            "远端请求分支已删除此文件，本机改动被保留。\n",
        )
        result.archived.append(rel_path)
    elif not _same_content(base / rel_path, target_sha, base, rel_path):
        if _archive_remote_version(base, target_sha, rel_path, conflict_dir):
            result.archived.append(rel_path)


def _apply_target_change(
    base: Path, target_sha: str, rel_path: str, status: str, result: SyncResult
) -> None:
    if status == _DELETED:
        target = base / rel_path
        if target.exists():
            target.unlink()
    else:
        content = git_ops.read_file_at(base, target_sha, rel_path)
        if not isinstance(content, str):
            raise git_ops.GitCommandError(
                ["show", f"{target_sha}:{rel_path}"], 0,
                "读取目标文件内容失败：git show 未返回文本",
            )
        _write_text(base / rel_path, content)
    result.taken_from_remote.append(rel_path)


def _is_ancestor(base: Path, ancestor: str, descendant: str) -> bool:
    completed = git_ops.run_git(
        ["merge-base", "--is-ancestor", ancestor, descendant], cwd=base
    )
    return completed.returncode == 0


def _same_content(
    local_path: Path, remote_ref: str, base: Path, rel_path: str
) -> bool:
    remote_text = git_ops.read_file_at(base, remote_ref, rel_path)
    if not remote_text or not local_path.is_file():
        return False
    return local_path.read_text(encoding="utf-8") == remote_text


def _commit_merged_target(base: Path, remote_sha: str, disabled: list[str]) -> bool:
    return git_ops.commit_all(
        base,
        f"harness sync: 合并请求分支历史 {remote_sha[:8]}",
        exclude_projects=disabled,
    )


def build_plan(
    root: Path | str,
    *,
    remote: str = "origin",
    branch: str = "",
    timeout: int = 300,
) -> SyncPlan:
    """预演一次同步：只读，不改任何东西。

    会执行 fetch（读远端），这是预演唯一的外部副作用，且不影响工作区。
    """
    base = Path(root)
    plan = SyncPlan()

    if not git_ops.is_repo(base):
        plan.reason = f"不是 Git 仓库：{base}"
        return plan

    plan.branch = branch or git_ops.current_branch(base) or "main"

    if not git_ops.has_remote(base, remote=remote):
        plan.reason = f"没有配置远端 {remote}（本地仓库，无需同步）"
        return plan
    plan.has_remote = True

    fetch_errors: list[str] = []
    if not git_ops.fetch(base, remote=remote, timeout=timeout, error_out=fetch_errors):
        detail = _git_error_detail(fetch_errors)
        plan.reason = _with_git_error(
            "fetch 失败（网络不通或远端不可达），本次跳过远端比对", detail
        )
        return plan

    plan.local_sha = git_ops.head_sha(base)
    local_branch = git_ops.current_branch(base) or "main"
    if branch:
        plan.branch = branch
    else:
        # 客户端本地分支名可能是 master/任意名，但远端主基线是 main：
        # 必须按远端 main/master 比对与合并，否则远端明明有 main 也会被当成空仓库。
        chosen = ""
        for candidate in ("main", "master"):
            if git_ops.rev_parse(base, _remote_ref(remote, candidate)):
                chosen = candidate
                break
        plan.branch = chosen or local_branch
    plan.remote_sha = git_ops.rev_parse(base, _remote_ref(remote, plan.branch))
    plan.dirty = git_ops.worktree_changes(base)

    # 本地还没有任何提交、远端也没有：空仓库，交给调用方决定是否 init
    if not plan.local_sha and not plan.remote_sha:
        plan.can_proceed = True
        plan.same = True
        plan.reason = "本地与远端均为空仓库"
        return plan

    # 本地为空、远端有：直接以远端为起点
    if not plan.local_sha:
        plan.can_proceed = True
        plan.remote_changes = {"*": "A"}
        plan.reason = "本地无提交，将以远端为起点"
        return plan

    # 远端为空、本地有：只需推送
    if not plan.remote_sha:
        plan.can_proceed = True
        plan.local_changes = {"*": "A"}
        plan.reason = "远端为空仓库，将推送本地提交"
        return plan

    if plan.local_sha == plan.remote_sha:
        plan.can_proceed = True
        plan.same = True
        plan.reason = "本地与远端已一致"
        return plan

    plan.base_sha = git_ops.merge_base(base, plan.local_sha, plan.remote_sha)
    if not plan.base_sha:
        # 两条互不相干的历史（换机时各自 init 过）。此时无法三点比较，
        # 保守处理：整棵树的远端版本都视为「可能冲突」，全部留档不覆盖。
        plan.can_proceed = True
        plan.reason = "本地与远端无共同历史，将保留本机版本并把远端整体留档"
        plan.remote_changes = {"*": "M"}
        return plan

    plan.local_changes = git_ops.changed_status(base, plan.base_sha, plan.local_sha)
    plan.remote_changes = git_ops.changed_status(base, plan.base_sha, plan.remote_sha)
    # 远端可能只有不改变树的提交（例如服务端空合并提交），此时仍需让客户端快进
    if not plan.local_changes and not plan.remote_changes and plan.base_sha == plan.local_sha:
        plan.remote_changes = {"*": "M"}
    plan.overlapping = sorted(set(plan.local_changes) & set(plan.remote_changes))
    plan.can_proceed = True
    plan.reason = "预演完成"
    return plan


def _archive_remote_version(
    base: Path,
    remote_ref: str,
    rel_path: str,
    conflict_dir: Path,
) -> bool:
    """把远端某文件的完整内容存进冲突留档目录。

    直接从对象库读（git show）而不是 checkout 到别处再拷：少一步磁盘操作，
    也避开了 Windows 上「文件被编辑器占用」导致复制失败的偶发问题。
    """
    content = git_ops.read_file_at(base, remote_ref, rel_path)
    if not content:
        return False
    _write_text(conflict_dir / rel_path, content)
    return True


def _write_sync_log(base: Path, line: str) -> None:
    """追加一行同步日志。失败不影响主流程——日志丢了可以再跑一次。"""
    try:
        log_path = base / SYNC_LOG_RELPATH
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(line.rstrip("\n") + "\n")
    except OSError:
        pass


def _refresh_plan_diffs(base: Path, plan: SyncPlan) -> None:
    """提交之后重算三点关系。

    build_plan 是在提交**前**跑的，它可能因为「两边一致」提前返回而根本没算
    base_sha。提交改变了 HEAD 之后，三点关系全变了，不重算就会掉进
    「无共同历史」分支：把远端整棵树当成分叉历史留档，还多出一条不必要的
    unrelated merge——结果虽然仍是本机赢，但留档内容错、日志误导。
    """
    plan.local_sha = git_ops.head_sha(base)

    # 本地或远端任一侧没有提交时，三点比较无从谈起，交给调用方的空仓库分支处理
    if not plan.local_sha or not plan.remote_sha:
        return

    if plan.local_sha == plan.remote_sha:
        plan.same = True
        plan.base_sha = ""
        plan.local_changes = {}
        plan.remote_changes = {}
        plan.overlapping = []
        return

    plan.same = False
    plan.base_sha = git_ops.merge_base(base, plan.local_sha, plan.remote_sha)
    if not plan.base_sha:
        # 真的没有共同祖先（换机时各自 init 过），远端整体视为待留档
        plan.local_changes = {}
        plan.remote_changes = {"*": "M"}
        plan.overlapping = []
        return

    plan.local_changes = git_ops.changed_status(base, plan.base_sha, plan.local_sha)
    plan.remote_changes = git_ops.changed_status(base, plan.base_sha, plan.remote_sha)
    if not plan.local_changes and not plan.remote_changes and plan.base_sha == plan.local_sha:
        plan.remote_changes = {"*": "M"}
    plan.overlapping = sorted(set(plan.local_changes) & set(plan.remote_changes))


def _split_excluded(
    changes: list[str], disabled: set[str]
) -> tuple[list[str], list[str]]:
    """把 porcelain 改动按项目开关分成（可上传，被排除）两组。"""
    allowed: list[str] = []
    excluded: list[str] = []
    for line in changes:
        rel = line[3:].split(" -> ", 1)[0].strip()
        if not rel:
            continue
        if sync_config.is_upload_disabled(rel, disabled):
            excluded.append(rel)
        else:
            allowed.append(rel)
    return allowed, excluded


def sync(
    root: Path | str,
    *,
    remote: str = "origin",
    branch: str = "",
    dry_run: bool = False,
    auto_commit: bool = True,
    commit_message: str = "",
    push_enabled: bool = True,
    timeout: int = 300,
    push_remote: str = "",
    push_branch: str = "",
    allow_protected: bool = False,
) -> SyncResult:
    """执行一次同步。

    Args:
        root: vault 仓库根目录。
        remote: 拉取与默认推送的远端名，默认 origin。
        branch: 分支，空则取当前分支。
        dry_run: 只预演，不提交、不写文件、不推送。
        auto_commit: 同步前先把本地改动提交成一个 commit。
            个人金库的「收尾同步」就是这个语义；关掉它则要求工作区干净。
        commit_message: 自定义提交信息，空则自动生成。
        push_enabled: 允许推送。关掉用于「只拉不推」的场合。
        timeout: git 网络操作超时秒数。
        push_remote: 推送目标远端，空则同 remote（例如 Fork 流程的 fork）。
        push_branch: 推送目标分支，空则同 branch（例如 requests/<device_id>）。
        allow_protected: 仅服务端合并回推 main 时显式允许；客户端默认拒绝推送 main/master。

    Returns:
        SyncResult，其中 ok 表示整条链路是否成功。
    """
    base = Path(root)
    result = SyncResult(dry_run=dry_run)
    if not dry_run and (base / CONFIG_DIR / VAULT_CONFIG_FILENAME).is_file():
        repaired = repair_core_files(base)
        if repaired:
            result.steps.append(
                SyncStep("核心引导", True, "已自动修复/升级：" + "、".join(repaired))
            )
    disabled = sync_config.disabled_projects(base)
    result.disabled_projects = sorted(disabled)

    # --- 第 1 步：预演 ---
    plan = build_plan(base, remote=remote, branch=branch, timeout=timeout)
    result.plan = plan
    result.steps.append(SyncStep("预演", plan.can_proceed, plan.reason))
    if not plan.can_proceed:
        result.message = plan.reason
        return result

    local_branch = git_ops.current_branch(base) or "main"
    target_remote = push_remote or remote
    target_branch = push_branch or local_branch
    # 只在真会推送时拦截；预演与 push_enabled=False 不触发受保护分支保护
    if (
        push_enabled
        and not dry_run
        and target_branch in ("main", "master")
        and not allow_protected
    ):
        message = (
            f"拒绝推送受保护分支 {target_remote}/{target_branch}：客户端只推请求分支，"
            "受保护分支只允许服务端审查合并后推送"
        )
        result.steps.append(SyncStep("推送", False, message))
        result.message = message
        return result
    custom_target = target_branch != local_branch
    result.push_remote = target_remote
    result.push_branch = target_branch

    # --- 第 2 步：提交本地改动 ---
    # 先排除本机产物再提交，否则首个同步就会把 sync.log 带进历史，传给对方机器
    if not dry_run:
        _ensure_local_exclude(base)

    dirty_now = git_ops.worktree_changes(base)
    allowed_now, excluded_now = _split_excluded(dirty_now, disabled)
    result.skipped_upload.extend(excluded_now)
    if dirty_now and not auto_commit:
        # 显式关掉自动提交时，脏工作区一律拒绝：后续要 checkout 远端文件，
        # 在脏工作区上做这个会直接覆盖用户正在写的东西。
        result.steps.append(
            SyncStep("提交", False, f"工作区有 {len(dirty_now)} 项未提交改动，已拒绝继续")
        )
        result.message = "工作区不干净；请先提交，或允许自动提交"
        return result

    if dirty_now:
        if dry_run:
            result.steps.append(
                SyncStep("提交", True, f"[预演] 将提交 {len(allowed_now)} 项改动，"
                                       f"排除 {len(excluded_now)} 项私有项目改动")
            )
        else:
            message = commit_message or f"harness sync {_timestamp()}"
            committed = git_ops.commit_all(
                base, message, exclude_projects=disabled
            )
            result.committed = committed
            result.steps.append(
                SyncStep(
                    "提交",
                    True,
                    f"已提交 {len(allowed_now)} 项改动" if committed else "无改动",
                )
            )
    else:
        result.steps.append(SyncStep("提交", True, "工作区干净，无需提交"))

    # 提交改变了 HEAD，三点关系必须重算，否则后续裁决全部基于过期快照
    if not dry_run:
        _refresh_plan_diffs(base, plan)

    # 外部请求分支：本地 HEAD 已在该请求分支上时无需重复推送
    if not dry_run and custom_target and target_remote != remote:
        git_ops.fetch(base, remote=target_remote, error_out=[])
    if not dry_run and custom_target:
        target_sha = git_ops.rev_parse(base, f"refs/remotes/{target_remote}/{target_branch}")
        if target_sha and target_sha == git_ops.head_sha(base) and not plan.remote_changes:
            result.ok = True
            result.pushed = False
            result.message = "请求分支已是最新，无需重复推送"
            result.steps.append(SyncStep("推送", True, f"{target_remote}/{target_branch} 已包含本地提交"))
            return result

    # --- 第 3 步：一致则短路径返回 ---
    # 只能用「提交后重新取的 local_sha」和 remote_sha 比较，不能看 plan.same：
    # 那个标志是提交**前**算的。首次同步时两边都空（same=True），提交之后
    # 本地已经有提交了，再用旧标志就会把「有一整个提交没推」误判成「已是最新」。
    if plan.local_sha == plan.remote_sha:
        result.ok = True
        result.message = "已是最新，无需同步"
        result.steps.append(SyncStep("比对", True, "本地与远端一致"))
        return result

    # --- 第 4 步：远端为空 → 直接推 ---
    if not plan.remote_sha:
        if dry_run:
            result.steps.append(SyncStep("推送", True, "[预演] 将推送本地提交到空远端"))
            result.ok = True
            result.message = "预演完成"
            return result
        if not push_enabled:
            result.ok = True
            result.message = "远端为空但未启用推送"
            return result
        pushed, push_err = _push_with_error(
            base,
            remote=target_remote,
            branch=local_branch,
            target_branch=target_branch,
            set_upstream=not custom_target,
            result=result,
        )
        result.pushed = pushed
        result.steps.append(
            SyncStep("推送", pushed, "已推送到空远端" if pushed else _with_git_error("推送失败", push_err))
        )
        result.ok = pushed
        result.message = "已推送" if pushed else _with_git_error("推送失败", push_err)
        _write_sync_log(base, f"{_timestamp()} push-empty ok={pushed}")
        return result

    # --- 第 5 步：本地为空 → 以远端为起点 ---
    if not plan.local_sha:
        if dry_run:
            result.steps.append(SyncStep("初始化", True, "[预演] 将以远端 HEAD 为起点"))
            result.ok = True
            return result
        fast_forwarded = git_ops.reset_hard_to(base, plan.remote_sha)
        result.fast_forwarded = fast_forwarded
        result.steps.append(
            SyncStep("初始化", fast_forwarded, "已切到远端 HEAD" if fast_forwarded else "切失败")
        )
        result.ok = fast_forwarded
        return result

    # --- 第 6 步：无共同历史 → 本机整体优先，远端整体留档 ---
    conflict_ts = _timestamp()
    conflict_dir = base / CONFLICT_DIRNAME / conflict_ts
    result.conflict_dir = str(conflict_dir)

    if not plan.base_sha:
        if dry_run:
            result.steps.append(
                SyncStep("裁决", True, f"[预演] 无共同历史，将把 {plan.remote_sha[:8]} 整体留档")
            )
            result.ok = True
            result.message = "预演完成"
            return result
        archived_count = _archive_whole_tree(base, plan.remote_sha, conflict_dir)
        result.archived.append("<整棵树>")
        result.steps.append(
            SyncStep("裁决", True, f"无共同历史，远端 {archived_count} 个文件已留档，保留本机版本")
        )
        # 历史必须先合并，否则 push 会被 non-fast-forward 拒绝；
        # 内容取本地（-s ours），远端已整份留档，不会丢东西
        merged_history = _merge_history_keep_local(base, plan.remote_sha, unrelated=True)
        result.steps.append(
            SyncStep("合并历史", merged_history, "已记录远端为第二父提交" if merged_history else "合并失败")
        )
        _ensure_local_exclude(base)
        commit_all_ok = git_ops.commit_all(
            base,
            f"harness sync: 分叉历史合并 {plan.remote_sha[:8]}",
            exclude_projects=disabled,
        )
        result.committed = result.committed or commit_all_ok
        _write_sync_log(
            base,
            f"{conflict_ts} divergent local={plan.local_sha[:8]} remote={plan.remote_sha[:8]} "
            f"archived={archived_count}",
        )
        if push_enabled:
            pushed, push_err = _push_with_error(
                base, remote=target_remote, branch=local_branch,
                target_branch=target_branch, result=result,
            )
            result.pushed = pushed
            result.steps.append(
                SyncStep(
                    "推送",
                    pushed,
                    "已推送（含合并提交）" if pushed else _with_git_error("推送失败", push_err),
                )
            )
            result.ok = pushed
            result.message = (
                "已完成：保留本机版本，远端版本留档"
                if pushed
                else _with_git_error("合并历史成功但推送失败", push_err)
            )
        else:
            result.ok = True
            result.message = "已完成：保留本机版本，远端版本留档"
        return result

    # --- 第 7 步：只在本地领先 → 直接推 ---
    if not plan.remote_changes:
        if dry_run:
            result.steps.append(SyncStep("推送", True, "[预演] 将推送本地领先的提交"))
            result.ok = True
            result.message = "预演完成"
            return result
        if not push_enabled:
            result.steps.append(SyncStep("推送", True, "仅本地领先，已跳过推送"))
            result.ok = True
            result.message = "仅本地领先，未推送"
            return result
        pushed, push_err = _push_with_error(
            base, remote=target_remote, branch=local_branch,
            target_branch=target_branch, result=result,
        )
        result.pushed = pushed
        result.steps.append(
            SyncStep("推送", pushed, "已推送" if pushed else _with_git_error("推送失败", push_err))
        )
        result.ok = pushed
        result.message = "已推送" if pushed else _with_git_error("推送失败", push_err)
        _write_sync_log(base, f"{conflict_ts} push-only ok={pushed}")
        return result

    # --- 第 8 步：只在远端领先 → 快进 ---
    if not plan.local_changes:
        if dry_run:
            result.steps.append(
                SyncStep("快进", True, f"[预演] 将快进到远端 {plan.remote_sha[:8]}")
            )
            result.ok = True
            result.message = "预演完成"
            return result
        fast_forwarded = git_ops.reset_hard_to(base, plan.remote_sha)
        result.fast_forwarded = fast_forwarded
        result.steps.append(
            SyncStep("快进", fast_forwarded, f"已快进到 {plan.remote_sha[:8]}" if fast_forwarded else "快进失败")
        )
        result.ok = fast_forwarded
        result.message = "已快进到远端版本" if fast_forwarded else "快进失败"
        _write_sync_log(base, f"{conflict_ts} fast-forward sha={plan.remote_sha[:8]} ok={fast_forwarded}")
        return result

    # --- 第 9 步：真正分叉 → 逐文件三向裁决 ---

    # 先把远端历史并进来（内容仍取本地）。没有这一步，后面的 push 会被
    # 远端以 non-fast-forward 拒绝——文件合了、历史没合，git 层面仍是分叉。
    if not dry_run:
        merged_history = _merge_history_keep_local(base, plan.remote_sha)
        result.steps.append(
            SyncStep(
                "合并历史",
                merged_history,
                f"已记录远端 {plan.remote_sha[:8]} 为第二父提交" if merged_history else "合并历史失败",
            )
        )
        _ensure_local_exclude(base)

    for rel_path, remote_status in plan.remote_changes.items():
        local_status = plan.local_changes.get(rel_path)

        if local_status is None:
            # 本地没动过 → 接受远端，不会盖掉任何本地工作
            if remote_status == _DELETED:
                if not dry_run:
                    target = base / rel_path
                    if target.exists():
                        target.unlink()
                result.taken_from_remote.append(rel_path)
                continue

            if dry_run:
                result.taken_from_remote.append(rel_path)
                continue

            content = git_ops.read_file_at(base, plan.remote_sha, rel_path)
            if content:
                _write_text(base / rel_path, content)
                result.taken_from_remote.append(rel_path)
            continue

        # 两侧都改过 → 本机赢。远端版本整份留档，本机文件一个字节都不动。
        result.kept_local.append(rel_path)
        if dry_run:
            result.archived.append(rel_path)
            continue
        if remote_status != _DELETED:
            if _archive_remote_version(base, plan.remote_sha, rel_path, conflict_dir):
                result.archived.append(rel_path)
        else:
            # 远端删、本地改：远端意图记一笔，但文件留着
            _write_text(conflict_dir / f"{rel_path}.remote-deleted", "远端已删除此文件，本机改动被保留。\n")
            result.archived.append(rel_path)

    result.steps.append(
        SyncStep(
            "裁决",
            True,
            f"接受远端 {len(result.taken_from_remote)} 项，保留本机 {len(result.kept_local)} 项，"
            f"留档 {len(result.archived)} 项",
        )
    )

    if dry_run:
        result.ok = True
        result.message = "预演完成，未改动任何文件"
        return result

    # 合入产生的改动需要一个提交来收口
    merge_commit = git_ops.commit_all(
        base,
        f"harness sync: 合入远端 {plan.remote_sha[:8]}",
        exclude_projects=disabled,
    )
    result.committed = result.committed or merge_commit
    if result.taken_from_remote:
        result.steps.append(
            SyncStep("提交", merge_commit, f"合入 {len(result.taken_from_remote)} 项远端改动")
        )

    if push_enabled:
        pushed, push_err = _push_with_error(
            base, remote=target_remote, branch=local_branch,
            target_branch=target_branch, result=result,
        )
        result.pushed = pushed
        result.steps.append(
            SyncStep("推送", pushed, "已推送" if pushed else _with_git_error("推送失败", push_err))
        )
        result.ok = pushed
        result.message = (
            "同步完成" if pushed else _with_git_error("合入成功但推送失败", push_err)
        )
    else:
        result.ok = True
        result.message = "已合入远端改动（未推送）"

    _write_sync_log(
        base,
        f"{conflict_ts} merge local={plan.local_sha[:8]} remote={plan.remote_sha[:8]} "
        f"taken={len(result.taken_from_remote)} kept={len(result.kept_local)} "
        f"archived={len(result.archived)} pushed={result.pushed}",
    )
    return result


def _ensure_local_exclude(base: Path) -> None:
    """把本机产物写进 `.git/info/exclude`。

    用 info/exclude 而不是仓库根的 .gitignore：后者是仓库资产、会跟着同步走，
    改它等于改用户文件；而这里列的东西纯属本机——冲突留档是审计材料、
    同步日志是运行记录，都不该传播给对方机器；派生缓存与 distilled 下的
    审计/备份/草稿子目录也一并兜底，但保留 distilled/manifest.json 可同步，
    因为它是夜间批计划、另一台机器需要拉取。

    漏了这一步的后果很实际：`git add -A` 会把它们顺手带进提交，
    另一台机器同步时就凭空多出几个「远端改动」。
    """
    git_dir = git_ops.run_git(["rev-parse", "--git-dir"], cwd=base)
    if git_dir.returncode != 0:
        return
    git_path = Path(git_dir.stdout.strip())
    if not git_path.is_absolute():
        git_path = base / git_path

    info_dir = git_path / "info"
    info_dir.mkdir(parents=True, exist_ok=True)
    exclude = info_dir / "exclude"

    existing = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
    patterns = [
        f"{CONFLICT_DIRNAME}/",
        SYNC_LOG_RELPATH,
        ".harness-cache/",
        "distilled/*/",
    ]
    missing = [p for p in patterns if p not in existing]
    if not missing:
        return

    separator = "" if not existing or existing.endswith("\n") else "\n"
    try:
        with open(exclude, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(separator + "\n".join(missing) + "\n")
    except OSError:
        pass


def _merge_history_keep_local(base: Path, remote_sha: str, *, unrelated: bool = False) -> bool:
    """把远端历史并进来，但内容一律保留本地。

    这里用 `-s ours` 策略而不是普通的递归合并：普通合并会对同一个文件做行级
    文本合并，产出「谁都没写过」的规则——本方案明令禁止（见模块说明）。
    `-s ours` 的语义正是「记下远端是第二父提交，内容完全取本地」，之后再由
    `sync` 逐文件决定哪些远端改动该接受。

    不做这一步的话，本地与远端是真分叉，`git push` 会被远端以
    non-fast-forward 直接拒掉。
    """
    args = ["merge", "--no-commit", "-s", "ours"]
    if unrelated:
        # 两条互不相干的历史（换机时各自 init 过）需要显式放行。
        # 必须追加在 `-s ours` 之后：插到 `-s` 和它的参数之间会让
        # `-s` 吃到 `--allow-unrelated-histories`，命令直接报错。
        args.append("--allow-unrelated-histories")
    args.append(remote_sha)
    completed = git_ops.run_git(args, cwd=base)
    return completed.returncode == 0


def _archive_whole_tree(base: Path, ref: str, conflict_dir: Path) -> int:
    """把某提交的整棵树导出到留档目录，返回文件数。

    只在「本地与远端无共同历史」时用：这种情况下没有可用的基准做三点比较，
    与其猜，不如把远端整体存一份让人自己看。
    """
    completed = git_ops.run_git(["ls-tree", "-r", "--name-only", "-z", ref], cwd=base)
    if completed.returncode != 0:
        return 0

    count = 0
    for rel_path in completed.stdout.split("\0"):
        rel_path = rel_path.strip()
        if not rel_path:
            continue
        content = git_ops.read_file_at(base, ref, rel_path)
        if content:
            _write_text(conflict_dir / rel_path, content)
            count += 1
    return count


__all__ = [
    "CONFLICT_DIRNAME",
    "SYNC_LOG_RELPATH",
    "SyncPlan",
    "SyncResult",
    "SyncStep",
    "build_plan",
    "sync",
]