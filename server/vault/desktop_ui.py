"""个人金库轻量桌面界面（tkinter，标准库，无控制台依赖）。"""

from __future__ import annotations

import copy
import json
import queue
import threading
import tkinter as tk
import traceback
from tkinter import messagebox, ttk
from typing import Any, Callable

from server.vault import contribution, desktop, rule_health, service, updater
from server.vault.desktop_background import DesktopBackground


class _Tooltip:
    def __init__(self, widget: tk.Widget, text: str) -> None:
        self.widget = widget
        self.text = text
        self.tip: tk.Toplevel | None = None
        widget.bind("<Enter>", self._show)
        widget.bind("<Leave>", self._hide)

    def _show(self, _event: Any = None) -> None:
        if self.tip is not None:
            return
        x = self.widget.winfo_rootx() + 10
        y = self.widget.winfo_rooty() + 24
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        self.tip.wm_geometry(f"+{x}+{y}")
        label = tk.Label(
            self.tip,
            text=self.text,
            justify="left",
            background="#fffbe6",
            relief="solid",
            borderwidth=1,
            padx=8,
            pady=6,
            wraplength=360,
        )
        label.pack()

    def _hide(self, _event: Any = None) -> None:
        if self.tip is not None:
            self.tip.destroy()
            self.tip = None


class DesktopApp:
    def __init__(
        self,
        root: tk.Tk,
        config: desktop.DesktopConfig | None = None,
        *,
        enable_background: bool = False,
    ) -> None:
        self.root = root
        self.config = config
        self.mode = config.mode if config else ""
        self._enable_background = bool(enable_background)
        self._scheduler_queue: queue.Queue[dict[str, Any]] = queue.Queue()
        self._background = DesktopBackground(
            root,
            enabled=self._enable_background,
            get_config=lambda: self.config,
            result_queue=self._scheduler_queue,
            actions={"sync": self._on_sync, "nightly": self._on_nightly},
            on_tray_unavailable=lambda: messagebox.showinfo(
                "隐藏到托盘", "当前环境托盘不可用；关闭窗口将直接退出并停止后台任务。"
            ),
        )
        self.root.title("个人金库")
        self.root.geometry("920x680")
        self.root.minsize(760, 560)
        self._busy = False
        self._action_buttons: list[ttk.Button] = []
        self._container = ttk.Frame(self.root, padding=12)
        self._container.pack(fill="both", expand=True)
        self._main_config = copy.deepcopy(config) if config is not None else None
        self._wizard_from_main = False
        self._wizard_step = 1
        self._wizard_busy = False
        if config is None or not config.onboarding_completed:
            self._prepare_wizard_state()
            self._show_onboarding()
        else:
            self._show_main()
        if self._enable_background:
            self.root.after(300, self._poll_background_queue)

    def _clear(self) -> None:
        self._action_buttons = []
        if hasattr(self, "result_box"):
            del self.result_box
        for child in self._container.winfo_children():
            child.destroy()

    # ------------------------------------------------------------------
    # 首次启动引导
    # ------------------------------------------------------------------
    def _prepare_wizard_state(self) -> None:
        base = copy.deepcopy(self.config)
        if base is None:
            base = desktop.DesktopConfig(mode=desktop.MODE_CLIENT)
        if base.mode not in desktop.MODES:
            base.mode = desktop.MODE_CLIENT
        if not base.account.strip():
            base.account = desktop.default_account()
        self._wizard_base = base
        self._wizard_bootstrapped = False
        self._wizard_status_text = ""
        self.wizard_mode_var = tk.StringVar(value=base.mode)
        self.wizard_account_var = tk.StringVar(value=base.account)
        self.wizard_url_var = tk.StringVar(value=base.vault_url)
        self.wizard_local_root_var = tk.StringVar(value=base.local_root)
        self.wizard_contribution_var = tk.StringVar(
            value=base.contribution_mode or contribution.MODE_DIRECT
        )
        self.wizard_fork_url_var = tk.StringVar(value=base.fork_url)
        self.wizard_contributor_var = tk.StringVar(value=base.contributor_account)
        self.wizard_status_var = tk.StringVar(value="")

    def _show_onboarding(self) -> None:
        self._clear()
        top = ttk.Frame(self._container)
        top.pack(fill="x", pady=(0, 4))
        ttk.Label(
            top,
            text=f"首次使用引导 · 第 {self._wizard_step} 步，共 4 步",
            font=("", 12, "bold"),
        ).pack(side="left")
        help_label = tk.Label(top, text="?", foreground="#1f5fbf", cursor="question_arrow")
        help_label.pack(side="right")
        _Tooltip(
            help_label,
            "客户端：同步规则与经验并物化到本机编码工具；服务端：常开，夜间提炼规则、"
            "合并经验并在配置模型后回推。SSH 仓库会自动准备本机公钥，需复制到代码托管平台账号；"
            "初始化失败可以先跳过，到主界面再处理。",
        )
        if self._wizard_from_main:
            ttk.Button(top, text="返回主界面", command=self._wizard_cancel).pack(
                side="right", padx=(0, 8)
            )
        body = ttk.Frame(self._container, padding=(4, 8))
        body.pack(fill="both", expand=True)
        builders = {
            1: self._wizard_step_mode,
            2: self._wizard_step_config,
            3: self._wizard_step_init,
            4: self._wizard_step_done,
        }
        builders[self._wizard_step](body)

    def _wizard_step_mode(self, body: ttk.Frame) -> None:
        ttk.Label(body, text="选择使用方式", font=("", 16, "bold")).pack(anchor="w", pady=(0, 12))
        client_frame = ttk.LabelFrame(body, text="本机使用（客户端）")
        client_frame.pack(fill="x", pady=6)
        ttk.Radiobutton(
            client_frame,
            text="我在自己电脑上使用",
            value=desktop.MODE_CLIENT,
            variable=self.wizard_mode_var,
        ).pack(anchor="w", padx=12, pady=10)
        server_frame = ttk.LabelFrame(body, text="常开整理（服务端）")
        server_frame.pack(fill="x", pady=6)
        ttk.Radiobutton(
            server_frame,
            text="这台机器常开，负责夜间整理",
            value=desktop.MODE_SERVER,
            variable=self.wizard_mode_var,
        ).pack(anchor="w", padx=12, pady=10)
        buttons = ttk.Frame(body)
        buttons.pack(fill="x", pady=(18, 0))
        ttk.Button(buttons, text="稍后设置", command=self._wizard_skip).pack(side="left")
        ttk.Button(buttons, text="下一步", command=self._wizard_mode_next).pack(side="right")

    def _wizard_field(self, parent: ttk.Frame, row: int, label: str, var: tk.StringVar) -> None:
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=6)
        ttk.Entry(parent, textvariable=var, width=64).grid(
            row=row, column=1, sticky="ew", pady=6, padx=(10, 0)
        )

    def _wizard_step_config(self, body: ttk.Frame) -> None:
        ttk.Label(body, text="配置金库", font=("", 16, "bold")).pack(anchor="w", pady=(0, 12))
        form = ttk.Frame(body)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        self._wizard_field(form, 0, "本机档案名", self.wizard_account_var)
        self._wizard_field(form, 1, "Git 仓库地址", self.wizard_url_var)
        self._wizard_field(form, 2, "本机保存位置", self.wizard_local_root_var)
        mode_row = ttk.Frame(form)
        mode_row.grid(row=3, column=1, sticky="w", pady=6, padx=(10, 0))
        for idx, mode_key in enumerate(contribution.MODES):
            ttk.Radiobutton(
                mode_row, text=contribution.MODE_LABELS[mode_key], value=mode_key,
                variable=self.wizard_contribution_var,
            ).pack(side="left", padx=(0 if idx == 0 else 18, 0))
        ttk.Label(form, text="贡献方式").grid(row=3, column=0, sticky="w", pady=6)
        self._wizard_field(form, 4, "Fork 仓库地址（可选）", self.wizard_fork_url_var)
        self._wizard_field(form, 5, "贡献者账号（可选）", self.wizard_contributor_var)
        buttons = ttk.Frame(body)
        buttons.pack(fill="x", pady=(18, 0))
        ttk.Button(buttons, text="上一步", command=self._wizard_prev).pack(side="left")
        ttk.Button(buttons, text="SSH 公钥", command=self._wizard_show_ssh_key).pack(
            side="left", padx=(8, 0)
        )
        ttk.Button(buttons, text="下一步", command=self._wizard_config_next).pack(side="right")

    def _wizard_step_init(self, body: ttk.Frame) -> None:
        ttk.Label(body, text="初始化金库", font=("", 16, "bold")).pack(anchor="w", pady=(0, 12))
        target = self.wizard_url_var.get().strip() or "仅本机（未填写远端仓库）"
        ttk.Label(body, text=f"仓库：{target}", wraplength=760, justify="left").pack(anchor="w")
        self.wizard_status_var.set(self._wizard_status_text)
        ttk.Label(
            body,
            textvariable=self.wizard_status_var,
            wraplength=760,
            justify="left",
            foreground="#1f5fbf" if self._wizard_bootstrapped else "#374151",
        ).pack(anchor="w", pady=(12, 0))
        buttons = ttk.Frame(body)
        buttons.pack(fill="x", pady=(18, 0))
        ttk.Button(buttons, text="上一步", command=self._wizard_prev).pack(side="left")
        if self._wizard_bootstrapped:
            ttk.Button(buttons, text="下一步", command=self._wizard_step_next).pack(side="right")
        else:
            ttk.Button(buttons, text="开始初始化", command=self._wizard_bootstrap).pack(side="right")
            ttk.Button(buttons, text="跳过，稍后处理", command=self._wizard_skip_bootstrap).pack(
                side="right", padx=(0, 8)
            )
        account = self.wizard_account_var.get().strip() or desktop.default_account()
        local_root = self.wizard_local_root_var.get().strip() or desktop.default_local_root(account)
        ttk.Label(
            body,
            text=f"初始化目标：{local_root}",
            foreground="#5f6368",
            wraplength=760,
            justify="left",
        ).pack(anchor="w", pady=(12, 0))

    def _wizard_step_done(self, body: ttk.Frame) -> None:
        ttk.Label(body, text="完成引导", font=("", 16, "bold")).pack(anchor="w", pady=(0, 12))
        cfg = self.config or self._wizard_base
        rows = (
            ("使用方式", desktop.MODE_LABELS.get(cfg.mode, cfg.mode)),
            ("本机档案名", cfg.account),
            ("Git 仓库地址", cfg.vault_url or "仅本机"),
            ("本机保存位置", cfg.local_root or desktop.default_local_root(cfg.account)),
            ("贡献方式", contribution.MODE_LABELS.get(cfg.contribution_mode, cfg.contribution_mode)),
            ("初始化", "已完成" if self._wizard_bootstrapped else "稍后处理"),
            ("后台调度", "程序运行时生效"),
        )
        if cfg.contribution_mode == contribution.MODE_FORK:
            rows = (*rows[:5], ("Fork 信息", cfg.fork_url or cfg.contributor_account or ""), *rows[5:])
        summary = ttk.Frame(body)
        summary.pack(fill="x")
        for row, (label, value) in enumerate(rows):
            ttk.Label(summary, text=label, width=12).grid(row=row, column=0, sticky="w", pady=4)
            ttk.Label(summary, text=value, wraplength=620, justify="left").grid(
                row=row, column=1, sticky="w", pady=4
            )
        ttk.Label(
            body,
            text="后台同步和夜间整理由本程序运行时执行，不会注册 Windows 计划任务；"
            "隐藏到托盘可继续运行，关闭窗口或托盘退出即停止。",
            foreground="#5f6368",
            wraplength=760,
            justify="left",
        ).pack(anchor="w", pady=(14, 0))
        buttons = ttk.Frame(body)
        buttons.pack(fill="x", pady=(18, 0))
        ttk.Button(buttons, text="上一步", command=self._wizard_prev).pack(side="left")
        ttk.Button(buttons, text="完成并进入主界面", command=self._wizard_finish).pack(side="right")

    def _wizard_prev(self) -> None:
        if self._wizard_busy:
            messagebox.showinfo("请稍候", "初始化正在执行，请等待完成")
            return
        if self._wizard_step > 1:
            self._wizard_step -= 1
            self._show_onboarding()

    def _wizard_step_next(self) -> None:
        if self._wizard_step < 4:
            self._wizard_step += 1
            self._show_onboarding()

    def _wizard_mode_next(self) -> None:
        if self.wizard_mode_var.get() not in desktop.MODES:
            messagebox.showerror("配置错误", "请选择使用方式")
            return
        self._wizard_step = 2
        self._show_onboarding()

    def _wizard_config_next(self) -> None:
        try:
            cfg = self._wizard_build_config(completed=False)
            if not self._wizard_from_main:
                cfg = desktop.save_config(cfg)
        except desktop.DesktopError as exc:
            messagebox.showerror("配置错误", str(exc))
            return
        self.config = cfg
        self.mode = cfg.mode
        if not self._ensure_ssh_for_url(cfg.vault_url, show_existing=False):
            return
        self._wizard_bootstrapped = False
        self._wizard_step = 3
        self._show_onboarding()

    def _wizard_build_config(self, *, completed: bool) -> desktop.DesktopConfig:
        mode = self.wizard_mode_var.get()
        if mode not in desktop.MODES:
            raise desktop.DesktopError("请选择使用方式")
        cfg = copy.deepcopy(self._wizard_base)
        cfg.mode = mode
        cfg.account = self.wizard_account_var.get().strip()
        if not cfg.account:
            raise desktop.DesktopError("本机档案名不能为空")
        cfg.vault_url = self.wizard_url_var.get().strip()
        cfg.local_root = self.wizard_local_root_var.get().strip()
        cfg.contribution_mode = self.wizard_contribution_var.get().strip() or contribution.MODE_DIRECT
        cfg.fork_url = self.wizard_fork_url_var.get().strip()
        cfg.contributor_account = self.wizard_contributor_var.get().strip()
        if mode == desktop.MODE_SERVER:
            if not cfg.nightly_at:
                cfg.nightly_at = service.DEFAULT_NIGHTLY_AT
            if not cfg.env_file:
                cfg.env_file = str(desktop.default_env_file())
        cfg.onboarding_completed = completed
        return cfg

    def _wizard_show_ssh_key(self) -> None:
        info = desktop.ensure_ssh_key()
        if not info.get("ok"):
            messagebox.showerror("SSH 密钥不可用", str(info.get("message") or "SSH 密钥不可用"))
            return
        self._show_ssh_key_dialog(info, self.wizard_url_var.get().strip())

    def _wizard_bootstrap(self) -> None:
        if self._wizard_busy:
            return
        try:
            cfg = self._wizard_build_config(completed=False)
        except desktop.DesktopError as exc:
            self._wizard_status_text = f"配置错误：{exc}"
            self._show_onboarding()
            return
        self.config = cfg
        self.mode = cfg.mode
        self._wizard_busy = True
        self._wizard_status_text = "正在初始化…"
        self._wizard_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._show_onboarding()
        threading.Thread(
            target=self._wizard_bootstrap_worker, args=(cfg,), daemon=True
        ).start()
        self.root.after(100, self._poll_wizard_bootstrap)

    def _wizard_bootstrap_worker(self, cfg: desktop.DesktopConfig) -> None:
        try:
            self._wizard_queue.put(("ok", desktop.bootstrap_from_config(cfg)))
        except Exception as exc:  # noqa: BLE001 - 引导界面需要展示失败原因
            detail = str(exc).strip() or type(exc).__name__
            if not isinstance(exc, desktop.DesktopError):
                detail = f"{type(exc).__name__}: {detail}"
            self._wizard_queue.put(("err", detail))

    def _poll_wizard_bootstrap(self) -> None:
        try:
            kind, payload = self._wizard_queue.get_nowait()
        except queue.Empty:
            self.root.after(100, self._poll_wizard_bootstrap)
            return
        self._wizard_busy = False
        if kind == "err":
            self._wizard_status_text = f"初始化失败：{payload}（可重试，或先跳过稍后处理）"
        else:
            ok, summary = desktop.summarize_result(payload)
            self._wizard_bootstrapped = ok
            self._wizard_status_text = (
                f"初始化成功：{summary}"
                if ok
                else f"初始化失败：{summary}（可重试，或先跳过稍后处理）"
            )
        if self._wizard_step == 3:
            self._show_onboarding()

    def _wizard_skip_bootstrap(self) -> None:
        if self._wizard_busy:
            messagebox.showinfo("请稍候", "初始化正在执行，请等待完成")
            return
        self._wizard_step = 4
        self._show_onboarding()

    def _wizard_finish(self) -> None:
        try:
            cfg = self._wizard_build_config(completed=True)
            cfg = desktop.save_config(cfg)
        except desktop.DesktopError as exc:
            messagebox.showerror("配置错误", str(exc))
            return
        self.config = cfg
        self.mode = cfg.mode
        self._main_config = copy.deepcopy(cfg)
        self._wizard_from_main = False
        self._show_main()
        cleanup_note = ""
        try:
            cleaned = desktop.cleanup_legacy_schedules()
            if cleaned.get("removed"):
                cleanup_note = f"；已清理旧版计划任务（{'、'.join(cleaned['removed'])}）"
            elif not cleaned.get("ok"):
                cleanup_note = "；旧版计划任务清理失败，可在“同步与计划”重试"
        except Exception as exc:  # noqa: BLE001 - 清理旧任务失败不应阻断完成引导
            cleanup_note = f"；旧版计划任务清理异常：{exc}"
        self._append_result("首次引导已完成" + cleanup_note)

    def _wizard_skip(self) -> None:
        if self._wizard_from_main:
            self._wizard_cancel()
            return
        try:
            cfg = desktop.save_config(self._wizard_build_config(completed=False))
        except desktop.DesktopError as exc:
            messagebox.showerror("配置错误", str(exc))
            return
        self.config = cfg
        self.mode = cfg.mode
        self._show_main()
        self._append_result("已跳过首次引导，可随时点击顶部“使用引导”重新打开")

    def _wizard_cancel(self) -> None:
        if self._wizard_busy:
            messagebox.showinfo("请稍候", "初始化正在执行，请等待完成")
            return
        self.config = copy.deepcopy(self._main_config)
        self.mode = self.config.mode if self.config else ""
        self._wizard_from_main = False
        self._show_main()

    # ------------------------------------------------------------------
    # 主界面
    # ------------------------------------------------------------------
    def _show_main(self) -> None:
        self._clear()
        cfg = self.config or desktop.DesktopConfig(mode=self.mode)
        self.config = cfg
        self.mode = cfg.mode
        top = ttk.Frame(self._container)
        top.pack(fill="x", pady=(0, 8))
        ttk.Label(
            top,
            text=f"个人金库 · {desktop.MODE_LABELS.get(cfg.mode, '')}模式",
            font=("", 14, "bold"),
        ).pack(side="left")
        ttk.Button(top, text="使用引导", command=self._open_onboarding_from_main).pack(side="right")
        ttk.Button(top, text="隐藏到托盘", command=self._on_hide_to_tray).pack(
            side="right", padx=(0, 8)
        )
        help_label = tk.Label(top, text="?", foreground="#1f5fbf", cursor="question_arrow")
        help_label.pack(side="right", padx=8)
        _Tooltip(
            help_label,
            "客户端只负责同步、物化到本机 coding 工具和查看状态；"
            "服务端还负责模型配置与每日夜间整理。后台同步和夜间整理只在本程序运行时执行，"
            "关闭窗口或托盘退出即停止；账号是本机档案标识（默认取电脑名），不是 Git 账号或密码。",
        )

        self.notebook = ttk.Notebook(self._container)
        self.notebook.pack(fill="both", expand=True)

        self._build_config_tab()
        self._build_schedule_tab()
        if cfg.mode == desktop.MODE_SERVER:
            self._build_model_tab()
        self._build_status_tab()

        self.result_box = tk.Text(self._container, height=7, wrap="word")
        self.result_box.pack(fill="x", pady=(8, 0))
        self.result_box.insert("1.0", "就绪")
        self.result_box.configure(state="disabled")
        self._restart_background()

    def _open_onboarding_from_main(self) -> None:
        self._main_config = copy.deepcopy(self.config)
        self._wizard_from_main = True
        self._wizard_step = 1
        self._prepare_wizard_state()
        self._show_onboarding()

    def _add_tab(self, title: str) -> ttk.Frame:
        frame = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(frame, text=title)
        return frame

    def _action_button(
        self, parent: tk.Widget, text: str, command: Callable[[], None]
    ) -> ttk.Button:
        button = ttk.Button(parent, text=text, command=command)
        self._action_buttons.append(button)
        return button

    def _set_actions_enabled(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        for button in self._action_buttons:
            try:
                button.configure(state=state)
            except tk.TclError:
                pass

    def _field(self, parent: ttk.Frame, row: int, label: str, value: str) -> tk.StringVar:
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=5)
        var = tk.StringVar(value=value)
        ttk.Entry(parent, textvariable=var, width=64).grid(row=row, column=1, sticky="ew", pady=5, padx=(10, 0))
        return var

    def _build_config_tab(self) -> None:
        frame = self._add_tab("基本配置")
        frame.columnconfigure(1, weight=1)
        cfg = self.config or desktop.DesktopConfig()
        self.account_var = self._field(frame, 0, "本机档案名", cfg.account)
        self.vault_url_var = self._field(frame, 1, "Git 仓库地址", cfg.vault_url)
        self.local_root_var = self._field(frame, 2, "本机保存位置", cfg.local_root)
        self.remote_var = self._field(frame, 3, "Git 远端名", cfg.remote or "origin")
        self.softwares_var = self._field(frame, 4, "物化软件（留空自动探测）", ",".join(cfg.softwares))
        ttk.Label(frame, text="贡献方式").grid(row=5, column=0, sticky="w", pady=5)
        self.contribution_mode_var = tk.StringVar(
            value=cfg.contribution_mode or contribution.MODE_DIRECT
        )
        mode_row = ttk.Frame(frame)
        mode_row.grid(row=5, column=1, sticky="w", pady=5, padx=(10, 0))
        for idx, mode_key in enumerate(contribution.MODES):
            ttk.Radiobutton(
                mode_row, text=contribution.MODE_LABELS[mode_key], value=mode_key,
                variable=self.contribution_mode_var,
            ).pack(side="left", padx=(0 if idx == 0 else 18, 0))
        self.fork_url_var = self._field(frame, 6, "Fork 仓库地址（可选）", cfg.fork_url)
        self.contributor_account_var = self._field(frame, 7, "贡献者账号（可选）", cfg.contributor_account)
        ttk.Label(frame, text="留空仓库地址可先在本机试用；本机保存位置留空则使用默认目录。", foreground="#5f6368").grid(
            row=9, column=0, columnspan=2, sticky="w", pady=(8, 0)
        )
        buttons = ttk.Frame(frame)
        buttons.grid(row=8, column=0, columnspan=2, sticky="w", pady=(16, 0))
        self.save_button = self._action_button(buttons, "保存配置", self._on_save)
        self.save_button.pack(side="left")
        self.ssh_button = self._action_button(buttons, "SSH 公钥", self._on_show_ssh_key)
        self.ssh_button.pack(side="left", padx=(8, 0))
        _Tooltip(self.ssh_button, "查看或生成本机 SSH 公钥，复制后添加到代码托管平台账号")
        self.bootstrap_button = self._action_button(buttons, "初始化 / 拉取仓库", self._on_bootstrap)
        self.bootstrap_button.pack(side="left", padx=8)
        self.materialize_button = self._action_button(buttons, "物化到本机", self._on_materialize)
        self.materialize_button.pack(side="left")
        self.form_message_var = tk.StringVar(value="")
        self.form_message_label = ttk.Label(
            frame, textvariable=self.form_message_var, foreground="#5f6368",
            wraplength=760, justify="left",
        )
        self.form_message_label.grid(row=10, column=0, columnspan=2, sticky="w", pady=(10, 0))

    def _build_schedule_tab(self) -> None:
        frame = self._add_tab("同步与计划")
        cfg = self.config or desktop.DesktopConfig()
        self.sync_enabled_var = tk.BooleanVar(value=cfg.sync_enabled)
        ttk.Checkbutton(frame, text="启动时自动同步", variable=self.sync_enabled_var).pack(anchor="w", pady=4)
        self.nightly_enabled_var: tk.BooleanVar | None = None
        self.nightly_at_var: tk.StringVar | None = None
        if cfg.mode == desktop.MODE_SERVER:
            row = ttk.Frame(frame)
            row.pack(anchor="w", pady=4)
            self.nightly_enabled_var = tk.BooleanVar(value=cfg.nightly_enabled)
            ttk.Checkbutton(
                row, text="应用运行期间每日夜间整理", variable=self.nightly_enabled_var
            ).pack(side="left")
            ttk.Label(row, text="时间").pack(side="left", padx=(16, 6))
            self.nightly_at_var = tk.StringVar(value=cfg.nightly_at or service.DEFAULT_NIGHTLY_AT)
            ttk.Entry(row, textvariable=self.nightly_at_var, width=8).pack(side="left")

        self.schedule_status_var = tk.StringVar(value="")
        self.schedule_status_label = ttk.Label(
            frame,
            textvariable=self.schedule_status_var,
            foreground="#1f5fbf",
            wraplength=760,
            justify="left",
        )
        self.schedule_status_label.pack(anchor="w", pady=(10, 0))
        ttk.Label(
            frame,
            text="后台任务由本程序运行时执行；隐藏到托盘可继续运行，关闭窗口或托盘退出即停止，不注册系统计划任务。",
            foreground="#5f6368",
            wraplength=760,
            justify="left",
        ).pack(anchor="w", pady=(4, 0))
        buttons = ttk.Frame(frame)
        buttons.pack(anchor="w", pady=(16, 0))
        self._action_button(buttons, "保存配置", self._on_save).pack(side="left")
        self._action_button(buttons, "立即同步", self._on_sync).pack(side="left", padx=8)
        self._action_button(buttons, "清理旧版计划任务", self._on_cleanup_legacy_schedules).pack(side="left")
        if cfg.mode == desktop.MODE_SERVER:
            self._action_button(buttons, "立即夜间整理", self._on_nightly).pack(side="left", padx=8)
        self._update_scheduler_display()

    def _build_model_tab(self) -> None:
        frame = self._add_tab("模型配置")
        frame.columnconfigure(1, weight=1)
        frame.columnconfigure(2, weight=1)
        values = desktop.read_model_config(self.config)
        preset = desktop.model_preset(values.get("LLM_PROVIDER") or "openai")
        self.provider_var = tk.StringVar(value=preset["label"])
        ttk.Label(frame, text="模型供应商").grid(row=0, column=0, sticky="w", pady=5)
        self.provider_combo = ttk.Combobox(
            frame,
            textvariable=self.provider_var,
            values=[item["label"] for item in desktop.MODEL_PRESETS],
            state="readonly",
            width=26,
        )
        self.provider_combo.bind("<<ComboboxSelected>>", lambda _: self._on_preset_changed())
        self.provider_combo.grid(row=0, column=1, sticky="w", pady=5, padx=(10, 0))
        self.preset_hint_var = tk.StringVar(value=preset["hint"])
        ttk.Label(frame, textvariable=self.preset_hint_var, foreground="#5f6368", wraplength=260).grid(
            row=0, column=2, sticky="w", padx=(12, 0)
        )
        self.base_url_var = self._field(frame, 1, "接口地址", values.get("LLM_BASE_URL", ""))
        ttk.Label(frame, text="API 密钥").grid(row=2, column=0, sticky="w", pady=5)
        self.api_key_var = tk.StringVar(value=values.get("LLM_API_KEY", ""))
        ttk.Entry(frame, textvariable=self.api_key_var, show="*", width=64).grid(
            row=2, column=1, sticky="ew", pady=5, padx=(10, 0)
        )
        self.model_var = self._field(frame, 3, "模型名", values.get("LLM_MODEL", ""))
        self.preset_hint_var.set(preset["hint"])

        buttons = ttk.Frame(frame)
        buttons.grid(row=4, column=0, columnspan=2, sticky="w", pady=(16, 0))
        self._action_button(buttons, "保存模型配置", self._on_save_model).pack(side="left")
        self.test_model_button = self._action_button(buttons, "测试连接", self._on_test_model)
        self.test_model_button.pack(side="left", padx=(8, 0))
        ttk.Label(
            frame,
            text="未配置模型时，夜间整理只做确定性预筛；测试连接会发起一次最小请求。",
            foreground="#5f6368",
        ).grid(row=5, column=0, columnspan=2, sticky="w", pady=(10, 0))
        self.model_message_var = tk.StringVar(value="")
        self.model_message_label = ttk.Label(
            frame, textvariable=self.model_message_var, foreground="#5f6368",
            wraplength=760, justify="left",
        )
        self.model_message_label.grid(row=6, column=0, columnspan=2, sticky="w", pady=(8, 0))

    def _on_preset_changed(self) -> None:
        preset = desktop.model_preset_for_label(self.provider_var.get())
        self.preset_hint_var.set(preset["hint"])
        self.base_url_var.set(preset["base_url"])
        self.model_var.set(preset["model"])

    def _provider_value(self) -> str:
        return desktop.model_preset_for_label(self.provider_var.get())["provider"]

    def _build_status_tab(self) -> None:
        frame = self._add_tab("状态与日志")
        top = ttk.Frame(frame)
        top.pack(fill="x")
        ttk.Button(top, text="刷新状态", command=self._refresh_status).pack(side="left")
        ttk.Button(top, text="运行健康审计", command=self._run_audit).pack(side="left", padx=8)
        self._action_button(top, "回传技能修改", self._on_harvest_skills).pack(side="left")
        self.ready_frame = ttk.Frame(frame)
        self.ready_frame.pack(fill="x", pady=(10, 0))
        sub = ttk.Notebook(frame)
        sub.pack(fill="both", expand=True, pady=(10, 0))
        self.log_box = self._readonly_tab(sub, "服务日志")
        self.conflict_box = self._readonly_tab(sub, "冲突留档")
        self.failure_box = self._readonly_tab(sub, "失败收件箱")
        self.audit_box = self._readonly_tab(sub, "资产审计")
        self._conflict_sub = sub
        self._refresh_status()

    def _refresh_readiness(self, snapshot: dict[str, Any]) -> None:
        for child in self.ready_frame.winfo_children():
            child.destroy()
        checks = desktop.readiness_checks(self.config, snapshot)
        level_colors = {"ok": "#16a34a", "warn": "#d97706", "error": "#dc2626"}
        level_text = {"ok": "正常", "warn": "注意", "error": "异常"}
        for check in checks:
            row = ttk.Frame(self.ready_frame)
            row.pack(fill="x", pady=3)
            status = ttk.Label(row, text=level_text[check["level"]], width=6, foreground="#fff")
            status.pack(side="left", padx=(0, 10))
            status.configure(background=level_colors[check["level"]])
            body = ttk.Frame(row)
            body.pack(side="left", fill="x", expand=True)
            ttk.Label(body, text=check["title"], font=("", 10, "bold")).pack(anchor="w")
            ttk.Label(body, text=check["detail"], foreground="#5f6368", wraplength=620).pack(anchor="w")
            if check.get("action"):
                self._action_button(row, check["action_label"], lambda action=check["action"]: self._run_readiness_action(action)).pack(
                    side="right"
                )

    def _run_readiness_action(self, action: str) -> None:
        if action == "bootstrap":
            self._on_bootstrap()
        elif action == "ssh":
            self._on_show_ssh_key()
        elif action == "model":
            self.notebook.select(2)
        elif action == "sync":
            self._on_sync()
        elif action == "nightly":
            self._on_nightly()
        elif action == "materialize":
            self._on_materialize()
        elif action == "conflicts":
            self._conflict_sub.select(1)
        elif action == "failures":
            self._conflict_sub.select(2)
        elif action == "harvest":
            self._on_harvest_skills()

    @staticmethod
    def _readonly_tab(notebook: ttk.Notebook, title: str) -> tk.Text:
        frame = ttk.Frame(notebook, padding=6)
        notebook.add(frame, text=title)
        box = tk.Text(frame, wrap="word")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=box.yview)
        box.configure(yscrollcommand=scroll.set, state="disabled")
        box.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        return box

    @staticmethod
    def _set_text(box: tk.Text, text: str) -> None:
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("1.0", text)
        box.configure(state="disabled")

    def _collect_config(self, *, silent: bool = False) -> desktop.DesktopConfig | None:
        cfg = self.config or desktop.DesktopConfig(mode=self.mode)
        if hasattr(self, "account_var"):
            cfg.account = self.account_var.get().strip()
            cfg.vault_url = self.vault_url_var.get().strip()
            cfg.local_root = self.local_root_var.get().strip()
            cfg.remote = self.remote_var.get().strip() or "origin"
            cfg.softwares = [
                item.strip() for item in self.softwares_var.get().split(",") if item.strip()
            ]
            if hasattr(self, "contribution_mode_var"):
                cfg.contribution_mode = self.contribution_mode_var.get().strip() or contribution.MODE_DIRECT
                cfg.fork_url = self.fork_url_var.get().strip()
                cfg.contributor_account = self.contributor_account_var.get().strip()
        if hasattr(self, "sync_enabled_var"):
            cfg.sync_enabled = bool(self.sync_enabled_var.get())
        if cfg.mode == desktop.MODE_SERVER:
            if self.nightly_enabled_var is not None:
                cfg.nightly_enabled = bool(self.nightly_enabled_var.get())
            if self.nightly_at_var is not None:
                cfg.nightly_at = self.nightly_at_var.get().strip() or service.DEFAULT_NIGHTLY_AT
            if not cfg.env_file:
                cfg.env_file = str(desktop.default_env_file())
        self.config = cfg
        if silent:
            return cfg
        return cfg

    def _set_form_message(self, text: str, *, error: bool = False, model: bool = False) -> None:
        var = getattr(self, "model_message_var" if model else "form_message_var", None)
        label = getattr(self, "model_message_label" if model else "form_message_label", None)
        if var is not None:
            var.set(text)
        if label is not None:
            label.configure(foreground="#dc2626" if error else "#15803d")

    def _save_config_internal(self) -> desktop.DesktopConfig | None:
        cfg = self._collect_config()
        if cfg is None:
            return None
        if not cfg.account.strip():
            message = "本机档案名不能为空"
            self._set_form_message(message, error=True)
            self._append_result(f"配置保存失败：{message}")
            messagebox.showerror("配置错误", message)
            return None
        try:
            saved = desktop.save_config(cfg)
        except (desktop.DesktopError, ValueError) as exc:
            message = f"配置保存失败：{exc}"
            self._set_form_message(message, error=True)
            self._append_result(message)
            messagebox.showerror("配置错误", str(exc))
            return None
        self.config = saved
        message = f"配置已保存：{desktop.config_path()}"
        self._set_form_message(message)
        self._append_result(message)
        return saved

    def _on_save(self) -> None:
        previous_url = self.config.vault_url if self.config else ""
        cfg = self._save_config_internal()
        if cfg is not None:
            first_ssh_url = desktop.is_ssh_url(cfg.vault_url) and cfg.vault_url != previous_url
            self._ensure_ssh_for_url(cfg.vault_url, show_existing=first_ssh_url)
            self._restart_background()

    def _ensure_ssh_for_url(self, url: str, *, show_existing: bool = False) -> bool:
        if not desktop.is_ssh_url(url):
            return True
        info = desktop.ensure_ssh_key()
        if not info.get("ok"):
            messagebox.showerror("SSH 密钥不可用", str(info.get("message") or "SSH 密钥不可用"))
            return False
        if info.get("created") or show_existing:
            self._show_ssh_key_dialog(info, url)
        else:
            self._append_result(
                f"SSH 公钥已就绪：{info.get('public_key_path')}"
                "（首次使用请点击“SSH 公钥”复制并添加到代码托管平台账号）"
            )
        return True

    def _on_show_ssh_key(self) -> None:
        cfg = self._collect_config(silent=True)
        self._show_ssh_key_dialog(None, cfg.vault_url if cfg else "")

    def _show_ssh_key_dialog(self, info: dict[str, Any] | None = None, url: str = "") -> None:
        info = info or desktop.ensure_ssh_key()
        if not info.get("ok"):
            messagebox.showerror("SSH 密钥不可用", str(info.get("message") or "SSH 密钥不可用"))
            return
        win = tk.Toplevel(self.root)
        win.title("SSH 公钥")
        width, height = 720, 320
        self.root.update_idletasks()
        x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - width) // 2)
        y = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - height) // 2)
        win.geometry(f"{width}x{height}+{x}+{y}")
        win.transient(self.root)
        win.bind("<Escape>", lambda _event: win.destroy())
        ttk.Label(
            win,
            text=desktop.ssh_add_instruction(url),
            wraplength=680,
            justify="left",
        ).pack(anchor="w", padx=12, pady=(12, 8))
        box = tk.Text(win, height=4, wrap="char")
        box.insert("1.0", str(info.get("public_key") or ""))
        box.configure(state="disabled")
        box.pack(fill="x", padx=12)
        status = tk.StringVar(value=f"公钥文件：{info.get('public_key_path')}")

        def copy_key() -> None:
            self.root.clipboard_clear()
            self.root.clipboard_append(str(info.get("public_key") or ""))
            self.root.update_idletasks()
            status.set("已复制到剪贴板")

        buttons = ttk.Frame(win)
        buttons.pack(anchor="w", padx=12, pady=10)
        ttk.Button(buttons, text="复制公钥", command=copy_key).pack(side="left")
        ttk.Button(buttons, text="关闭", command=win.destroy).pack(side="left", padx=8)
        ttk.Label(win, textvariable=status, wraplength=680, justify="left").pack(
            anchor="w", padx=12, pady=(0, 12)
        )
        win.grab_set()

    def _on_save_model(self) -> None:
        cfg = self._save_config_internal()
        if cfg is None:
            return
        try:
            target = desktop.save_model_config(
                cfg,
                provider=self._provider_value(),
                base_url=self.base_url_var.get(),
                api_key=self.api_key_var.get(),
                model=self.model_var.get(),
            )
            desktop.save_config(cfg)
        except (desktop.DesktopError, ValueError) as exc:
            message = f"模型配置保存失败：{exc}"
            self._set_form_message(message, error=True, model=True)
            self._append_result(message)
            messagebox.showerror("模型配置错误", str(exc))
            return
        message = f"模型配置已保存：{target}"
        self._set_form_message(message, model=True)
        self._append_result(message)

    def _on_test_model(self) -> None:
        cfg = self._collect_config()
        if cfg is None:
            return
        self._run_async(
            "测试模型连接",
            lambda: desktop.test_model_connection(
                cfg,
                provider=self._provider_value(),
                base_url=self.base_url_var.get(),
                api_key=self.api_key_var.get(),
                model=self.model_var.get(),
            ),
        )

    def _append_result(self, text: str) -> None:
        if not hasattr(self, "result_box"):
            return
        self.result_box.configure(state="normal")
        self.result_box.insert("end", ("\n" if self.result_box.get("1.0", "end").strip() else "") + text)
        self.result_box.see("end")
        self.result_box.configure(state="disabled")

    def _finish_task(self, kind: str, label: str, payload: Any) -> None:
        if kind == "ok":
            ok, summary = desktop.summarize_result(payload)
            status = "成功" if ok else "失败"
            self._append_result(
                f"{label}：{status}\n{summary}\n\n明细：\n{self._format_result(payload)}"
            )
            if label == "初始化 / 拉取仓库" and ok:
                self._restart_background()
            if not ok:
                if hasattr(self, "failure_box"):
                    self._set_text(
                        self.failure_box,
                        f"{label}失败（已持久化到失败收件箱/服务日志，模型下次读取上下文时会看到并修复）\n"
                        f"{summary}",
                    )
                if "SSH 公钥未通过认证" in summary:
                    cfg = self._collect_config(silent=True)
                    self._show_ssh_key_dialog(None, cfg.vault_url if cfg else "")
            return
        message, trace = payload
        self._append_result(f"{label}：失败\n{message}\n\n{trace}")
        if hasattr(self, "failure_box"):
            self._set_text(
                self.failure_box,
                f"{label}失败（错误已保留，模型下次读取上下文时会看到并修复；不会阻断其他操作）\n"
                f"原因：{message}\n\n{trace}",
            )

    def _run_async(self, label: str, fn: Callable[[], Any]) -> None:
        if self._busy:
            messagebox.showinfo("请稍候", "当前有任务正在执行")
            return
        self._busy = True
        self._set_actions_enabled(False)
        self._append_result(f"{label}：执行中…")
        results: queue.Queue[tuple[str, Any]] = queue.Queue()

        def worker() -> None:
            try:
                results.put(("ok", fn()))
            except Exception as exc:  # noqa: BLE001 - 界面要把错误显示出来
                detail = str(exc).strip()
                if not detail:
                    detail = type(exc).__name__
                elif not isinstance(exc, desktop.DesktopError):
                    detail = f"{type(exc).__name__}: {detail}"
                results.put(("err", (detail, traceback.format_exc())))

        threading.Thread(target=worker, daemon=True).start()

        def poll() -> None:
            try:
                kind, payload = results.get_nowait()
            except queue.Empty:
                self.root.after(100, poll)
                return
            self._busy = False
            self._set_actions_enabled(True)
            self._finish_task(kind, label, payload)
            self.root.after(30, self._refresh_status)

        self.root.after(100, poll)

    @staticmethod
    def _format_result(payload: Any) -> str:
        if isinstance(payload, str):
            return payload
        try:
            return json.dumps(payload, ensure_ascii=False, indent=2)
        except TypeError:
            return str(payload)

    def _on_bootstrap(self) -> None:
        cfg = self._save_config_internal()
        if cfg is None:
            return
        if not self._ensure_ssh_for_url(cfg.vault_url, show_existing=False):
            return
        self._run_async(
            "初始化 / 拉取仓库",
            lambda: desktop.bootstrap_from_config(cfg),
        )

    def _on_materialize(self) -> None:
        cfg = self._save_config_internal()
        if cfg is None:
            return
        self._run_async("物化到本机", lambda: desktop.materialize_from_config(cfg))

    def _on_sync(self) -> None:
        cfg = self._save_config_internal()
        if cfg is None:
            return
        self._run_async("立即同步", lambda: desktop.sync_now(cfg))

    def _on_cleanup_legacy_schedules(self) -> None:
        self._run_async("清理旧版计划任务", desktop.cleanup_legacy_schedules)

    def _on_nightly(self) -> None:
        cfg = self._save_config_internal()
        if cfg is None:
            return
        self._run_async("立即夜间整理", lambda: desktop.nightly_now(cfg))

    def _restart_background(self) -> None:
        self._background.restart()
        self._update_scheduler_display()

    def _update_scheduler_display(self) -> None:
        if not hasattr(self, "schedule_status_var"):
            return
        status = self._background.snapshot()
        last_error = str(status.get("last_error") or "").strip()
        if status.get("running"):
            text = "后台调度：运行中（关闭窗口或托盘退出将停止）"
            label = str(status.get("next_run_label") or "").strip()
            if label:
                text += f"；下次夜间整理：{label}"
            if last_error:
                text += f"；最近失败：{last_error}"
                self._background.set_tooltip(f"个人金库 - 后台任务失败：{last_error}")
            else:
                self._background.set_tooltip("个人金库 - 后台调度运行中")
        else:
            text = "后台调度：未启动（完成引导并初始化金库后随程序启动）"
            if last_error:
                text += f"；最近失败：{last_error}"
            self._background.set_tooltip("个人金库")
        self.schedule_status_label.configure(
            foreground="#dc2626" if last_error else "#1f5fbf"
        )
        self.schedule_status_var.set(text)

    def _on_hide_to_tray(self) -> None:
        self._background.hide_to_tray()

    def _poll_background_queue(self) -> None:
        if self._background.closed:
            return
        while True:
            try:
                payload = self._scheduler_queue.get_nowait()
            except queue.Empty:
                break
            if payload.get("kind") == "update":
                label = "后台自动更新"
            elif payload.get("kind") == "nightly":
                label = "后台夜间整理"
            else:
                label = "后台同步"
            ok, summary = desktop.summarize_result(payload)
            self._append_result(f"{label}：{'成功' if ok else '失败'}\n{summary}")
            if payload.get("kind") == "update" and payload.get("status") == "restarting":
                self._background.shutdown()
                return
        self._update_scheduler_display()
        if not self._background.closed:
            try:
                self.root.after(500, self._poll_background_queue)
            except tk.TclError:
                pass

    def shutdown(self) -> None:
        """完全退出：停止应用内调度与托盘并关闭窗口。"""
        self._background.shutdown()

    def _refresh_status(self) -> None:
        cfg = None
        try:
            cfg = desktop.load_config()
        except desktop.DesktopError:
            cfg = self.config
        if cfg is None:
            cfg = self.config
        try:
            snapshot = desktop.status_snapshot(cfg, query_tasks=False)
            snapshot["scheduler"] = self._background.snapshot()
        except Exception as exc:  # noqa: BLE001
            self._append_result(f"状态读取失败：{type(exc).__name__}: {exc}")
            return
        self._refresh_readiness(snapshot)
        self._update_scheduler_display()
        self._set_text(self.log_box, snapshot.get("log_tail") or "（暂无日志）")
        conflicts = snapshot.get("conflicts") or []
        if conflicts:
            lines = []
            for item in conflicts:
                lines.append(f"{item['name']}：{item['path']}")
                for name in item.get("files") or []:
                    lines.append(f"  - {name}")
            self._set_text(self.conflict_box, "\n".join(lines))
        else:
            self._set_text(self.conflict_box, "（暂无冲突留档）")
        failure_listing = snapshot.get("failures") or {}
        failure_items = failure_listing.get("items") or []
        if failure_items:
            lines = [
                f"未解决 {failure_listing.get('open_total', len(failure_items))} 条；"
                "错误已持久化，模型下次读取上下文会自动看到并修复，修完用 harness error resolve 编号 或 MCP error_resolve 关闭。"
            ]
            for item in failure_items:
                lines.append(
                    f"\n[{item.get('id')}] {item.get('category')} {item.get('source')}/{item.get('operation')}"
                    f"（次数 {item.get('count', 1)}）\n  {item.get('message', '')}"
                )
                for action in item.get("next_actions") or []:
                    lines.append(f"  → {action}")
            self._set_text(self.failure_box, "\n".join(lines))
        else:
            self._set_text(self.failure_box, "（失败收件箱为空）")

    def _on_harvest_skills(self) -> None:
        cfg = self.config or self._collect_config(silent=True)
        if cfg is None:
            messagebox.showerror("无法回传", "请先完成配置并保存")
            return
        try:
            snapshot = desktop.status_snapshot(cfg, query_tasks=False)
            pending = (snapshot.get("pending_skill_changes") or {}).get("pending") or []
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("无法回传", f"读取待回传技能失败：{type(exc).__name__}: {exc}")
            return
        if not pending:
            messagebox.showinfo("无需回传", "未发现工具侧技能修改")
            return
        win = tk.Toplevel(self.root)
        win.title("回传工具侧技能修改")
        win.transient(self.root)
        win.bind("<Escape>", lambda _event: win.destroy())
        can_harvest = True
        lines = ["以下原因和场景来自模型修改 skill 时自动记录的便签，客户端只负责读取和回传，无需手动填写。"]
        for item in pending:
            name = item.get("name") or "未命名技能"
            tool = item.get("tool") or ""
            note = item.get("note") or {}
            if item.get("conflicts"):
                lines.append(f"\n{name}（{tool}）：存在金库/工具双改冲突，回传时只归档到 sync-conflicts，不覆盖金库。")
            elif note.get("complete"):
                lines.append(
                    f"\n{name}（{tool}）\n  原因：{note.get('reason')}\n  场景：{note.get('scenario')}"
                    f"\n  便签：{item.get('note_path', '')}"
                )
            else:
                can_harvest = False
                detail = note.get("error") or "缺少 reason/scenario"
                lines.append(
                    f"\n{name}（{tool}）：模型尚未记录修改原因/场景（{detail}）。"
                    f"\n  请让模型调用 skill_record_change 或 harness skill note 补记；便签位置：{item.get('note_path', '')}"
                )
        ttk.Label(win, text="\n".join(lines), wraplength=620, justify="left").pack(
            anchor="w", padx=14, pady=(12, 8)
        )
        buttons = ttk.Frame(win)
        buttons.pack(anchor="w", padx=14, pady=10)
        ttk.Button(buttons, text="关闭", command=win.destroy).pack(side="left")
        harvest_button = ttk.Button(
            buttons,
            text="开始回传",
            command=lambda: (win.destroy(), self._run_async(
                "回传技能修改", lambda: desktop.harvest_skill_changes(cfg)
            )),
        )
        harvest_button.pack(side="left", padx=8)
        if not can_harvest:
            harvest_button.state(["disabled"])
        win.grab_set()
        win.update_idletasks()
        x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - win.winfo_width()) // 2)
        y = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - win.winfo_height()) // 2)
        win.geometry(f"+{x}+{y}")

    def _run_audit(self) -> None:
        cfg = self._collect_config()
        if cfg is None:
            return
        root = desktop.vault_root_of(cfg)
        if not root.is_dir():
            messagebox.showerror("审计失败", f"vault 目录不存在：{root}")
            return
        try:
            report = rule_health.audit_vault(root)
            text = rule_health.render_audit_report(report, limit=100)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("审计失败", f"{type(exc).__name__}: {exc}")
            return
        self._set_text(self.audit_box, text)


def run_desktop() -> int:
    updater.reconcile_startup()
    root = tk.Tk()
    try:
        style = ttk.Style(root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure(".", background="#eef3fb", foreground="#162033")
        style.configure("TFrame", background="#eef3fb")
        style.configure("TLabel", background="#eef3fb", foreground="#162033")
        style.configure("TNotebook", background="#eef3fb", borderwidth=0)
        style.configure("TNotebook.Tab", padding=(14, 8), background="#dfe8f5", foreground="#334155")
        style.map("TNotebook.Tab", background=[("selected", "#ffffff")], foreground=[("selected", "#0f172a")])
        style.configure("TButton", padding=(10, 6), borderwidth=0, background="#e2ebfa", foreground="#162033")
        style.map("TButton", background=[("active", "#cdddf6"), ("disabled", "#edf1f7")])
        style.configure("TCheckbutton", background="#eef3fb")
        style.configure("TRadiobutton", background="#eef3fb")
        root.configure(background="#eef3fb")
    except tk.TclError:
        pass
    try:
        config = desktop.load_config()
    except desktop.DesktopError as exc:
        messagebox.showerror("配置读取失败", str(exc))
        config = None
    app = DesktopApp(root, config=config, enable_background=True)
    root.protocol("WM_DELETE_WINDOW", app.shutdown)
    try:
        root.mainloop()
    finally:
        app.shutdown()
    return 0


__all__ = ["DesktopApp", "run_desktop"]