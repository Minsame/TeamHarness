"""git 调用的最小封装（clone / init / head）。

为什么单独写而不用 `server/client/git_sync.py`：
- `GitSync` 的前提是「仓库已存在」，负责 pull/rebase/push；bootstrap 需要的是
  把仓库**从无到有**地弄出来（clone 或 init），这是它没有覆盖的部分。
- 这里只做最少的事，不引入分支策略，避免两套同步逻辑同时演化。

Windows 注意：所有子进程都加 CREATE_NO_WINDOW，避免在托盘/后台进程里
拉起 git 时闪一下黑窗口（这是本项目在桌面端形态下的硬性体验要求）。
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

# Windows 下隐藏控制台窗口的创建标志；其它平台没有该常量，故用 0 兜底
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


class GitCommandError(RuntimeError):
    """git 命令失败。

    携带 stderr 摘要，方便 CLI 直接展示给人看，而不是抛一串 traceback。
    """

    def __init__(self, args: list[str], returncode: int, stderr: str) -> None:
        self.args_list = args
        self.returncode = returncode
        self.stderr = stderr.strip()
        super().__init__(f"git {' '.join(args)} 失败（exit={returncode}）：{self.stderr}")


def git_executable() -> str | None:
    """返回 git 可执行路径；未安装时返回 None。"""
    return shutil.which("git")


def has_git() -> bool:
    """本机是否装了 git。"""
    return git_executable() is not None


def git_env() -> dict[str, str]:
    """给 git 子进程准备非交互环境，避免后台任务卡在账号/主机指纹提示。"""
    env = os.environ.copy()
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.setdefault("GCM_INTERACTIVE", "never")
    if not env.get("GIT_SSH_COMMAND"):
        ssh = shutil.which("ssh")
        if not ssh and os.name == "nt":
            candidate = Path(r"C:\Windows\System32\OpenSSH\ssh.exe")
            if candidate.is_file():
                ssh = str(candidate)
        if ssh:
            exe = ssh.replace("\\", "/")
            if " " in exe:
                exe = f'"{exe}"'
            env["GIT_SSH_COMMAND"] = f"{exe} -o StrictHostKeyChecking=accept-new"
    return env


def run_git(
    args: list[str],
    *,
    cwd: Path | str | None = None,
    check: bool = False,
    timeout: int = 300,
) -> subprocess.CompletedProcess:
    """执行一条 git 命令。

    Args:
        args: 传给 git 的参数（不含 "git" 本身）。
        cwd: 工作目录；None 表示继承当前进程目录。
        check: 为 True 时失败抛 GitCommandError，否则由调用方判断 returncode。
        timeout: 超时秒数，防止 clone 卡死在网络上。

    Raises:
        GitCommandError: check=True 且返回码非零。
        FileNotFoundError: 本机没装 git。
    """
    exe = git_executable()
    if exe is None:
        raise FileNotFoundError("未找到 git 可执行文件，请先安装 Git 并加入 PATH")

    try:
        completed = subprocess.run(
            [exe, *args],
            cwd=str(cwd) if cwd is not None else None,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=git_env(),
            creationflags=_CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        message = f"git 操作超时（超过 {timeout} 秒），请检查网络或远端地址"
        if check:
            raise GitCommandError(args, 124, message) from None
        return subprocess.CompletedProcess([exe, *args], 124, "", message)
    if check and completed.returncode != 0:
        raise GitCommandError(args, completed.returncode, completed.stderr)
    return completed


def is_repo(path: Path | str) -> bool:
    """判断目录是否是 git 仓库。

    `.git` 可能是目录（普通仓库）也可能是文件（worktree / submodule），
    因此用 exists 而不是 is_dir。

    裸仓库（bare）没有 `.git`，而是根下直接有 HEAD 与 objects/；
    同步测试用本地裸仓库充当 origin，漏掉这一支会把远端判成「不是仓库」。
    """
    base = Path(path)
    if (base / ".git").exists():
        return True
    return (base / "HEAD").is_file() and (base / "objects").is_dir()


def init_repo(path: Path | str, *, branch: str = "main") -> Path:
    """在目录里初始化仓库（已初始化则原样返回，不重置分支）。"""
    base = Path(path)
    base.mkdir(parents=True, exist_ok=True)
    if is_repo(base):
        return base
    # -b 在 git 2.28+ 可用；老版本降级为 init 后用 symbolic-ref 改分支
    completed = run_git(["init", "-b", branch], cwd=base)
    if completed.returncode != 0:
        run_git(["init"], cwd=base, check=True)
        run_git(["symbolic-ref", "HEAD", f"refs/heads/{branch}"], cwd=base, check=True)
    return base


def clone_repo(
    url: str,
    dest: Path | str,
    *,
    partial: bool = True,
    timeout: int = 600,
) -> Path:
    """克隆 vault 仓库到目标目录。

    `partial=True` 使用 blobless 部分克隆：先拉提交图和目录树，文件内容按需取。
    对「历史很长、正文很大」的个人金库，首次 bootstrap 的速度差一个数量级，
    而检索（需要历史）仍然可用。
    """
    target = Path(dest)
    target.parent.mkdir(parents=True, exist_ok=True)

    # 目标已存在且非空时直接拒绝：宁可不做，也不能悄悄覆盖用户目录
    if target.exists() and any(target.iterdir()):
        raise GitCommandError(
            ["clone"],
            1,
            f"目标目录非空：{target}（请换一个 --local-root，或先清理该目录）",
        )

    args = ["clone"]
    if partial:
        args.extend(["--filter=blob:none"])
    args.extend([url, str(target)])
    run_git(args, check=True, timeout=timeout)
    return target


def head_sha(path: Path | str) -> str:
    """返回 HEAD 提交 SHA；空仓库（无提交）返回空字符串，不抛异常。

    目录还不存在或未初始化时直接返回空：预演阶段会调用本函数，
    没有这个短路会在 Windows 上抛 WinError 267（目录名称无效）。
    """
    if not is_repo(path):
        return ""
    completed = run_git(["rev-parse", "HEAD"], cwd=path)
    if completed.returncode != 0:
        return ""
    return completed.stdout.strip()


def ensure_identity(path: Path | str, *, allow_local_config: bool = True) -> bool:
    """确保仓库有可用的提交身份，否则 commit 会直接失败。

    优先用全局配置；全局缺失时写仓库级占位身份（个人金库不需要真实署名，
    Git 里留个能追溯的标记即可）。返回是否写入了本地配置。
    """
    name = run_git(["config", "user.name"], cwd=path)
    email = run_git(["config", "user.email"], cwd=path)
    if name.stdout.strip() and email.stdout.strip():
        return False
    if not allow_local_config:
        return False
    run_git(["config", "user.name", "harness"], cwd=path)
    run_git(["config", "user.email", "harness@local"], cwd=path)
    return True


# ---------------------------------------------------------------------------
# 同步原语（M2 新增）
#
# 这一组只提供「单个动作」，不编排顺序。真正的裁决规则（本机为准、脏则拒绝、
# 冲突留档）放在 sync.py 里，因为那属于业务策略；这里保持纯粹，方便单测直接
# 对着真实临时仓库验证，不必构造整个 vault。
# ---------------------------------------------------------------------------


def has_remote(path: Path | str, *, remote: str = "origin") -> bool:
    """是否配置了远端。

    没有远端的仓库（纯本地试用）不该走 sync 流程，但要能正常回答
    「你有远端吗」，所以这里返回布尔而不是抛异常。
    """
    if not is_repo(path):
        return False
    completed = run_git(["remote", "get-url", remote], cwd=path)
    return completed.returncode == 0 and bool(completed.stdout.strip())


def remote_url(path: Path | str, *, remote: str = "origin") -> str:
    """取远端地址；未配置时返回空串。用于日志与「我推到哪了」的提示。"""
    if not is_repo(path):
        return ""
    completed = run_git(["remote", "get-url", remote], cwd=path)
    if completed.returncode != 0:
        return ""
    return completed.stdout.strip()


def current_branch(path: Path | str) -> str:
    """当前分支名；空仓库尚未产生提交时 git 会返回 main，属预期。

    用 `symbolic-ref --short HEAD` 而不是 `rev-parse --abbrev-ref`：
    前者在没有提交时也能给出分支名，后者会报错。
    """
    if not is_repo(path):
        return ""
    completed = run_git(["symbolic-ref", "--short", "HEAD"], cwd=path)
    if completed.returncode != 0:
        return ""
    return completed.stdout.strip()


def worktree_changes(path: Path | str) -> list[str]:
    """工作区改动的 porcelain 行（含未跟踪文件）。

    用 `-z` 让 git 以 NUL 分隔、不转义路径：中文文件名与含空格的项目名
    在默认模式下会被加引号转义，直接比较会误判「没变」。
    `-uall` 把未跟踪目录展开到单个文件：否则整目录折叠成一条 `?? projects/`，
    按项目做出站开关过滤时无法定位到具体项目。
    """
    if not is_repo(path):
        return []
    completed = run_git(["status", "--porcelain", "-z", "-uall"], cwd=path)
    if completed.returncode != 0:
        return []
    raw = completed.stdout
    if not raw:
        return []
    return [item for item in raw.split("\0") if item.strip()]


def worktree_paths(path: Path | str) -> list[str]:
    """工作区改动的相对路径列表；去掉 porcelain 状态前缀并跳过重命名旧路径。"""
    paths: list[str] = []
    items = worktree_changes(path)
    index = 0
    while index < len(items):
        item = items[index]
        if len(item) > 3 and item[2] == " ":
            status, rel_path = item[:2], item[3:]
            paths.append(rel_path)
            if "R" in status or "C" in status:
                index += 1
        index += 1
    return sorted(set(paths))


def is_dirty(path: Path | str) -> bool:
    """工作区是否有未提交改动。

    这是 sync 的第一道闸：脏工作区里做 fetch + 合入，会把用户正在写的东西
    搅乱。宁可不做，也不自动 stash——stash 失败时用户会看到一堆冲突，
    比「拒绝执行」难解释得多。
    """
    return bool(worktree_changes(path))


def fetch(
    path: Path | str,
    *,
    remote: str = "origin",
    timeout: int = 300,
    error_out: list[str] | None = None,
) -> bool:
    """拉取远端引用，不合并。

    `--prune` 让远端已删除的分支同步消失，避免 manifest 指向不存在的 ref。
    返回是否成功；网络不通属常见情况（笔记本离线），调用方应能继续用本地。
    """
    if not is_repo(path):
        return False
    completed = run_git(["fetch", "--prune", remote], cwd=path, timeout=timeout)
    if completed.returncode != 0 and error_out is not None:
        error_out.append((completed.stderr or completed.stdout or "").strip())
    return completed.returncode == 0


def rev_parse(path: Path | str, ref: str) -> str:
    """把 ref 解析成 SHA；不存在返回空串（不抛异常，便于判断远端分支是否已存在）。"""
    if not is_repo(path):
        return ""
    completed = run_git(["rev-parse", "--verify", "--quiet", ref], cwd=path)
    if completed.returncode != 0:
        return ""
    return completed.stdout.strip()


def merge_base(path: Path | str, a: str, b: str) -> str:
    """两提交的最近公共祖先；无共同历史返回空串。

    空串是重要信号：说明远端是另一条独立历史（例如换机时各自 init 过），
    这种情况无法三点比较，只能整体倾向本机。
    """
    if not is_repo(path):
        return ""
    completed = run_git(["merge-base", a, b], cwd=path)
    if completed.returncode != 0:
        return ""
    return completed.stdout.strip()


def changed_paths(path: Path | str, base: str, target: str) -> list[str]:
    """base → target 之间改动过的相对路径集合。

    用于判断「哪些文件两侧都动过」：分别对 ours 与 theirs 求一次，
    取交集即为需要留档的冲突文件。
    """
    if not is_repo(path) or not base or not target:
        return []
    completed = run_git(["diff", "--name-only", "-z", base, target], cwd=path)
    if completed.returncode != 0:
        return []
    raw = completed.stdout
    if not raw:
        return []
    return [item for item in raw.split("\0") if item.strip()]


def changed_status(path: Path | str, base: str, target: str) -> dict[str, str]:
    """base → target 的变更状态表：{相对路径: "A"|"M"|"D"|"R"}。

    裁决需要区分「新增」和「删除」：远端删了而本地没动，该跟着删；
    远端删了而本地改过，则本机赢、保留文件。只看路径集合分不出这两种。
    """
    if not is_repo(path) or not base or not target:
        return {}
    completed = run_git(["diff", "--name-status", "--no-renames", "-z", base, target], cwd=path)
    if completed.returncode != 0:
        return {}

    # -z 模式下字段是 [status, path, status, path, ...]；
    # 重命名/复制会额外带一个原路径，需要消费两个 token 才不会错位。
    tokens = [item for item in completed.stdout.split("\0") if item]
    result: dict[str, str] = {}
    index = 0
    while index + 1 < len(tokens):
        status = tokens[index][:1]
        rel_path = tokens[index + 1]
        if status in ("R", "C"):
            index += 3
        else:
            index += 2
        # 状态字母取首字：R100 归一成 R，避免调用方还要解析相似度后缀
        result[rel_path] = status
    return result


def read_file_at(path: Path | str, ref: str, rel_path: str) -> str:
    """读取某提交里某个文件的内容；不存在返回空串。

    `theirs` 版本要整份留档时，直接从对象库读比 checkout 到临时目录再拷回来
    少一步磁盘操作，也避开了 Windows 上文件被占用的偶发失败。
    """
    if not is_repo(path):
        return ""
    completed = run_git(["show", f"{ref}:{rel_path}"], cwd=path)
    if completed.returncode != 0:
        return ""
    if not isinstance(completed.stdout, str):
        raise GitCommandError(
            ["show", f"{ref}:{rel_path}"], 0,
            f"git show 未返回文本输出（实际为 {type(completed.stdout).__name__}）",
        )
    return completed.stdout


def is_merging(path: Path | str) -> bool:
    """是否处于「已 merge 但未提交」的状态。

    必须单独判断：`git merge -s ours` 的策略决定工作区内容完全取本地，
    于是 `status` 看起来是干净的，`commit_all` 会误判「没有东西要提交」而跳过；
    结果 merge commit 没生成，HEAD 仍是分叉状态，push 直接被远端拒绝。
    """
    if not is_repo(path):
        return False
    completed = run_git(["rev-parse", "--verify", "--quiet", "MERGE_HEAD"], cwd=path)
    return completed.returncode == 0


def commit_all(
    path: Path | str,
    message: str,
    *,
    exclude_projects: set[str] | None = None,
) -> bool:
    """暂存全部改动并提交；无改动时返回 False（不算失败）。

    「没有东西要提交」是 sync 的正常分支（另一台机器刚推完、本机没动），
    不该当成错误让 CLI 返回非零。

    但处于 merge 中间态时必须强行提交：那一步的产物就是 merge commit 本身，
    内容可能和 HEAD 完全一致，靠「有无 diff」判断会漏掉。

    exclude_projects：关闭出站上传的项目名集合；这些项目目录下的改动不暂存。
    """
    if not is_repo(path):
        return False
    if not worktree_changes(path) and not is_merging(path):
        return False
    ensure_identity(path)
    run_git(["add", "-A"], cwd=path, check=True)
    if exclude_projects:
        for project in sorted(exclude_projects):
            run_git(["reset", "--", f"projects/{project}"], cwd=path)
    completed = run_git(["commit", "-m", message], cwd=path)
    return completed.returncode == 0


def push(
    path: Path | str,
    *,
    remote: str = "origin",
    branch: str = "",
    target_branch: str = "",
    set_upstream: bool = False,
    force_with_lease: bool = False,
    force: bool = False,
    timeout: int = 600,
    error_out: list[str] | None = None,
) -> bool:
    """推送到远端；分支未指定时用当前分支。

    指定 target_branch 时用 refspec `branch:target_branch` 推送到不同远端分支，
    此时不建立 upstream 跟踪；请求分支重推时可用 force_with_lease。
    """
    if not is_repo(path):
        return False
    local_branch = branch or current_branch(path)
    if not local_branch:
        return False
    dest_branch = target_branch or local_branch
    args = ["push"]
    if force:
        args.append("--force")
    elif force_with_lease:
        args.append("--force-with-lease")
    if dest_branch != local_branch:
        if set_upstream:
            return False
        dest = f"{local_branch}:{dest_branch}"
    else:
        dest = local_branch
        if set_upstream:
            args.append("-u")
    args.extend([remote, dest])
    completed = run_git(args, cwd=path, timeout=timeout)
    if completed.returncode != 0 and error_out is not None:
        error_out.append((completed.stderr or completed.stdout or "").strip())
    return completed.returncode == 0


def set_remote(path: Path | str, name: str, url: str) -> bool:
    """新增或更新远端地址（幂等）。"""
    if not is_repo(path) or not name or not url:
        return False
    existing = remote_url(path, remote=name)
    args = ["remote", "set-url", name, url] if existing else ["remote", "add", name, url]
    completed = run_git(args, cwd=path)
    return completed.returncode == 0


def reset_hard_to(path: Path | str, ref: str) -> bool:
    """把工作区硬切到指定提交。

    只在一个场景用：确认「本机已推完、远端领先」之后做快进。
    调用方必须先用 is_dirty 确认工作区干净，否则会丢改动。
    """
    if not is_repo(path) or is_dirty(path):
        return False
    completed = run_git(["reset", "--hard", ref], cwd=path)
    return completed.returncode == 0


__all__ = [
    "GitCommandError",
    "changed_paths",
    "changed_status",
    "clone_repo",
    "commit_all",
    "current_branch",
    "ensure_identity",
    "fetch",
    "git_env",
    "git_executable",
    "has_git",
    "has_remote",
    "head_sha",
    "init_repo",
    "is_dirty",
    "is_merging",
    "is_repo",
    "merge_base",
    "push",
    "read_file_at",
    "remote_url",
    "reset_hard_to",
    "rev_parse",
    "run_git",
    "set_remote",
    "worktree_changes",
]
