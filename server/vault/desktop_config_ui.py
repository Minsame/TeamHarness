"""桌面端「基本配置」页与平台令牌输入区。

职责：构建基本配置表单、平台令牌遮罩输入/状态/清除，以及保存配置时联动保存令牌。
导出：build_config_tab、save_platform_tokens_from_ui、validate_tokens_from_ui。
依赖：tkinter、desktop、platform_tokens；不负责同步任务和配置后端校验。
"""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any

from server.vault import contribution, desktop, platform_tokens


def _token_field(parent: ttk.Frame, row: int, label: str, value: str) -> tk.StringVar:
    ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=5)
    var = tk.StringVar(value=value)
    ttk.Entry(parent, textvariable=var, width=64, show="*").grid(
        row=row, column=1, sticky="ew", pady=5, padx=(10, 0)
    )
    return var


def validate_tokens_from_ui(app: Any) -> None:
    if not hasattr(app, "gitee_token_var"):
        return
    platform_tokens.validate_platform_tokens(
        gitee_token=app.gitee_token_var.get(),
        github_token=app.github_token_var.get(),
    )


def _refresh_token_status(app: Any) -> None:
    var = getattr(app, "token_status_var", None)
    if var is None:
        return
    try:
        tokens = platform_tokens.read_platform_tokens()
    except desktop.DesktopError as exc:
        var.set(str(exc))
        return
    parts = [
        f"{platform_tokens.PLATFORM_TOKEN_LABELS[key]}{'已配置' if tokens.get(key) else '未配置'}"
        for key in platform_tokens.PLATFORM_TOKEN_KEYS
    ]
    var.set("平台令牌状态：" + "，".join(parts))


def save_platform_tokens_from_ui(app: Any) -> str:
    if not hasattr(app, "gitee_token_var"):
        return ""
    target = platform_tokens.save_platform_tokens(
        gitee_token=app.gitee_token_var.get(),
        github_token=app.github_token_var.get(),
    )
    _refresh_token_status(app)
    return "；平台令牌已保存" if target is not None else ""


def _clear_tokens(app: Any) -> None:
    if not messagebox.askyesno(
        "清除平台令牌",
        "将删除本机保存的平台令牌，并清除当前进程中的 GITEE_TOKEN / GITHUB_TOKEN。确定继续？",
    ):
        return
    try:
        removed = platform_tokens.clear_platform_tokens()
    except desktop.DesktopError as exc:
        message = f"平台令牌清除失败：{exc}"
        app._set_form_message(message, error=True)
        app._append_result(message)
        messagebox.showerror("平台令牌错误", str(exc))
        return
    for name in ("gitee_token_var", "github_token_var"):
        var = getattr(app, name, None)
        if var is not None:
            var.set("")
    _refresh_token_status(app)
    message = "平台令牌已清除" if removed else "本机未保存平台令牌，已清除当前进程令牌变量"
    app._set_form_message(message)
    app._append_result(message)


def build_config_tab(app: Any) -> None:
    from server.vault.desktop_ui import _Tooltip

    frame = app._add_tab("基本配置")
    frame.columnconfigure(1, weight=1)
    cfg = app.config or desktop.DesktopConfig()
    app.account_var = app._field(frame, 0, "本机档案名", cfg.account)
    app.vault_url_var = app._field(frame, 1, "Git 仓库地址", cfg.vault_url)
    app.local_root_var = app._field(frame, 2, "本机保存位置", cfg.local_root)
    app.remote_var = app._field(frame, 3, "Git 远端名", cfg.remote or "origin")
    app.softwares_var = app._field(frame, 4, "物化软件（留空自动探测）", ",".join(cfg.softwares))
    ttk.Label(frame, text="贡献方式").grid(row=5, column=0, sticky="w", pady=5)
    app.contribution_mode_var = tk.StringVar(value=cfg.contribution_mode or contribution.MODE_DIRECT)
    mode_row = ttk.Frame(frame)
    mode_row.grid(row=5, column=1, sticky="w", pady=5, padx=(10, 0))
    for idx, mode_key in enumerate(contribution.MODES):
        ttk.Radiobutton(
            mode_row, text=contribution.MODE_LABELS[mode_key], value=mode_key,
            variable=app.contribution_mode_var,
        ).pack(side="left", padx=(0 if idx == 0 else 18, 0))
    app.fork_url_var = app._field(frame, 6, "Fork 仓库地址（可选）", cfg.fork_url)
    app.contributor_account_var = app._field(frame, 7, "贡献者账号（可选）", cfg.contributor_account)
    try:
        tokens = platform_tokens.read_platform_tokens()
    except desktop.DesktopError:
        tokens = {key: "" for key in platform_tokens.PLATFORM_TOKEN_KEYS}
    app.gitee_token_var = _token_field(frame, 8, "Gitee 平台令牌", tokens.get("GITEE_TOKEN", ""))
    app.github_token_var = _token_field(frame, 9, "GitHub 平台令牌（可选）", tokens.get("GITHUB_TOKEN", ""))
    app.token_status_var = tk.StringVar(value="")
    ttk.Label(frame, textvariable=app.token_status_var, foreground="#5f6368").grid(
        row=10, column=0, columnspan=2, sticky="w", pady=(6, 0)
    )
    ttk.Label(
        frame,
        text=(
            f"平台令牌只保存在本机 {platform_tokens.platform_env_file()}（不写入金库），"
            "留空沿用已有；Gitee 私人令牌请在 Gitee 设置 → 安全设置 → 私人令牌生成。"
        ),
        foreground="#5f6368", wraplength=760, justify="left",
    ).grid(row=11, column=0, columnspan=2, sticky="w", pady=(4, 0))
    ttk.Label(
        frame, text="留空仓库地址可先在本机试用；本机保存位置留空则使用默认目录。", foreground="#5f6368"
    ).grid(row=13, column=0, columnspan=2, sticky="w", pady=(8, 0))
    buttons = ttk.Frame(frame)
    buttons.grid(row=12, column=0, columnspan=2, sticky="w", pady=(16, 0))
    app.save_button = app._action_button(buttons, "保存配置", app._on_save)
    app.save_button.pack(side="left")
    app.ssh_button = app._action_button(buttons, "SSH 公钥", app._on_show_ssh_key)
    app.ssh_button.pack(side="left", padx=(8, 0))
    _Tooltip(app.ssh_button, "查看或生成本机 SSH 公钥，复制后添加到代码托管平台账号")
    app.bootstrap_button = app._action_button(buttons, "初始化 / 拉取仓库", app._on_bootstrap)
    app.bootstrap_button.pack(side="left", padx=8)
    app.materialize_button = app._action_button(buttons, "物化到本机", app._on_materialize)
    app.materialize_button.pack(side="left")
    app.clear_token_button = app._action_button(buttons, "清除平台令牌", lambda: _clear_tokens(app))
    app.clear_token_button.pack(side="left", padx=(8, 0))
    app.form_message_var = tk.StringVar(value="")
    app.form_message_label = ttk.Label(
        frame, textvariable=app.form_message_var, foreground="#5f6368",
        wraplength=760, justify="left",
    )
    app.form_message_label.grid(row=14, column=0, columnspan=2, sticky="w", pady=(10, 0))
    _refresh_token_status(app)
