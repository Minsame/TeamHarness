"""个人金库轻量桌面界面（tkinter，标准库，无控制台依赖）。"""

from __future__ import annotations

import json
import queue
import threading
import tkinter as tk
import traceback
from tkinter import messagebox, ttk
from typing import Any, Callable

from server.vault import desktop, rule_health, service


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
    def __init__(self, root: tk.Tk, config: desktop.DesktopConfig | None = None) -> None:
        self.root = root
        self.config = config
        self.mode = config.mode if config else ""
        self.root.title("个人金库")
        self.root.geometry("920x680")
        self.root.minsize(760, 560)
        self._busy = False
        self._action_buttons: list[ttk.Button] = []
        self._container = ttk.Frame(self.root, padding=12)
        self._container.pack(fill="both", expand=True)
        if config is None:
            self._show_mode_chooser()
        else:
            self._show_main()

    def _clear(self) -> None:
        self._action_buttons = []
        for child in self._container.winfo_children():
            child.destroy()

    # ------------------------------------------------------------------
    # 首次启动 / 切换模式
    # ------------------------------------------------------------------
    def _show_mode_chooser(self) -> None:
        self._clear()
        frame = ttk.Frame(self._container)
        frame.pack(expand=True)
        ttk.Label(frame, text="选择使用方式", font=("", 16, "bold")).pack(pady=(0, 6))
        ttk.Label(
            frame,
            text="先选择这台电脑在金库里承担的角色，后续可以随时返回修改。",
            foreground="#5f6368",
        ).pack(pady=(0, 18))
        self.mode_var = tk.StringVar(value=self.mode or desktop.MODE_CLIENT)

        client_frame = ttk.LabelFrame(frame, text="本机使用")
        client_frame.pack(fill="x", pady=6)
        ttk.Radiobutton(
            client_frame,
            text="我在自己电脑上使用",
            value=desktop.MODE_CLIENT,
            variable=self.mode_var,
        ).pack(anchor="w", padx=12, pady=(10, 0))
        ttk.Label(
            client_frame,
            text="只把规则、经验和技能物化到本机编码工具；不配置模型，也不执行夜间整理。",
            foreground="#5f6368",
            wraplength=620,
        ).pack(anchor="w", padx=32, pady=(2, 10))

        server_frame = ttk.LabelFrame(frame, text="常开整理")
        server_frame.pack(fill="x", pady=6)
        ttk.Radiobutton(
            server_frame,
            text="这台机器常开，负责夜间整理",
            value=desktop.MODE_SERVER,
            variable=self.mode_var,
        ).pack(anchor="w", padx=12, pady=(10, 0))
        ttk.Label(
            server_frame,
            text="负责夜间提炼、合并规则和个人画像，并在配置模型接口后回推结果。",
            foreground="#5f6368",
            wraplength=620,
        ).pack(anchor="w", padx=32, pady=(2, 10))

        ttk.Button(frame, text="继续", command=self._choose_mode).pack(pady=(22, 0))

    def _choose_mode(self) -> None:
        mode = self.mode_var.get()
        if mode not in desktop.MODES:
            return
        base = self.config or desktop.DesktopConfig()
        base.mode = mode
        if not base.account.strip():
            base.account = desktop.default_account()
        if mode == desktop.MODE_SERVER:
            if not base.nightly_at:
                base.nightly_at = service.DEFAULT_NIGHTLY_AT
            if not base.env_file:
                base.env_file = str(desktop.default_env_file())
        self.config = base
        self.mode = mode
        self._show_main()

    def _back_to_modes(self) -> None:
        self._collect_config(silent=True)
        self.mode = ""
        self._show_mode_chooser()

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
        ttk.Button(top, text="返回模式选择", command=self._back_to_modes).pack(side="right")
        help_label = tk.Label(top, text="?", foreground="#1f5fbf", cursor="question_arrow")
        help_label.pack(side="right", padx=8)
        _Tooltip(
            help_label,
            "客户端只负责同步、物化到本机 coding 工具和查看状态；"
            "服务端还负责模型配置与每日夜间整理。账号是本机档案标识（默认取电脑名），"
            "不是 Git 账号或密码。配置保存在本机用户目录。",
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
        ttk.Label(frame, text="留空仓库地址可先在本机试用；本机保存位置留空则使用默认目录。", foreground="#5f6368").grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(8, 0)
        )
        buttons = ttk.Frame(frame)
        buttons.grid(row=5, column=0, columnspan=2, sticky="w", pady=(16, 0))
        self.save_button = self._action_button(buttons, "保存配置", self._on_save)
        self.save_button.pack(side="left")
        self.ssh_button = self._action_button(buttons, "SSH 公钥", self._on_show_ssh_key)
        self.ssh_button.pack(side="left", padx=(8, 0))
        _Tooltip(self.ssh_button, "查看或生成本机 SSH 公钥，复制后添加到代码托管平台账号")
        self.bootstrap_button = self._action_button(buttons, "初始化 / 拉取仓库", self._on_bootstrap)
        self.bootstrap_button.pack(side="left", padx=8)
        self.materialize_button = self._action_button(buttons, "物化到本机", self._on_materialize)
        self.materialize_button.pack(side="left")

    def _build_schedule_tab(self) -> None:
        frame = self._add_tab("同步与计划")
        cfg = self.config or desktop.DesktopConfig()
        self.sync_enabled_var = tk.BooleanVar(value=cfg.sync_enabled)
        ttk.Checkbutton(frame, text="登录时自动同步", variable=self.sync_enabled_var).pack(anchor="w", pady=4)
        self.nightly_enabled_var: tk.BooleanVar | None = None
        self.nightly_at_var: tk.StringVar | None = None
        if cfg.mode == desktop.MODE_SERVER:
            row = ttk.Frame(frame)
            row.pack(anchor="w", pady=4)
            self.nightly_enabled_var = tk.BooleanVar(value=cfg.nightly_enabled)
            ttk.Checkbutton(row, text="每日夜间整理", variable=self.nightly_enabled_var).pack(side="left")
            ttk.Label(row, text="时间").pack(side="left", padx=(16, 6))
            self.nightly_at_var = tk.StringVar(value=cfg.nightly_at or service.DEFAULT_NIGHTLY_AT)
            ttk.Entry(row, textvariable=self.nightly_at_var, width=8).pack(side="left")

        buttons = ttk.Frame(frame)
        buttons.pack(anchor="w", pady=(16, 0))
        self._action_button(buttons, "保存配置", self._on_save).pack(side="left")
        self._action_button(buttons, "立即同步", self._on_sync).pack(side="left", padx=8)
        self._action_button(buttons, "安装计划任务", self._on_install_schedule).pack(side="left")
        self._action_button(buttons, "卸载计划任务", self._on_uninstall_schedule).pack(side="left", padx=8)
        if cfg.mode == desktop.MODE_SERVER:
            self._action_button(buttons, "立即夜间整理", self._on_nightly).pack(side="left")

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
        self.ready_frame = ttk.Frame(frame)
        self.ready_frame.pack(fill="x", pady=(10, 0))
        sub = ttk.Notebook(frame)
        sub.pack(fill="both", expand=True, pady=(10, 0))
        self.log_box = self._readonly_tab(sub, "服务日志")
        self.conflict_box = self._readonly_tab(sub, "冲突留档")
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
        elif action == "install":
            self._on_install_schedule()
        elif action == "sync":
            self._on_sync()
        elif action == "nightly":
            self._on_nightly()
        elif action == "materialize":
            self._on_materialize()
        elif action == "conflicts":
            self._conflict_sub.select(1)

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

    def _save_config_internal(self) -> desktop.DesktopConfig | None:
        cfg = self._collect_config()
        if cfg is None:
            return None
        try:
            saved = desktop.save_config(cfg)
        except desktop.DesktopError as exc:
            messagebox.showerror("配置错误", str(exc))
            return None
        self.config = saved
        self._append_result(f"配置已保存：{desktop.config_path()}")
        return saved

    def _on_save(self) -> None:
        previous_url = self.config.vault_url if self.config else ""
        cfg = self._save_config_internal()
        if cfg is not None:
            first_ssh_url = desktop.is_ssh_url(cfg.vault_url) and cfg.vault_url != previous_url
            self._ensure_ssh_for_url(cfg.vault_url, show_existing=first_ssh_url)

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
        except desktop.DesktopError as exc:
            messagebox.showerror("模型配置错误", str(exc))
            return
        self._append_result(f"模型配置已保存：{target}")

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
            if not ok:
                messagebox.showerror(f"{label}失败", summary)
                if "SSH 公钥未通过认证" in summary:
                    cfg = self._collect_config(silent=True)
                    self._show_ssh_key_dialog(None, cfg.vault_url if cfg else "")
            return
        message, trace = payload
        self._append_result(f"{label}：失败\n{message}\n\n{trace}")
        messagebox.showerror(f"{label}失败", str(message))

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

    def _on_install_schedule(self) -> None:
        cfg = self._save_config_internal()
        if cfg is None:
            return
        self._run_async("安装计划任务", lambda: desktop.install_schedules(cfg))

    def _on_uninstall_schedule(self) -> None:
        self._run_async("卸载计划任务", lambda: desktop.uninstall_schedules())

    def _on_nightly(self) -> None:
        cfg = self._save_config_internal()
        if cfg is None:
            return
        self._run_async("立即夜间整理", lambda: desktop.nightly_now(cfg))

    def _refresh_status(self) -> None:
        cfg = None
        try:
            cfg = desktop.load_config()
        except desktop.DesktopError:
            cfg = self.config
        try:
            snapshot = desktop.status_snapshot(cfg, query_tasks=True)
        except Exception as exc:  # noqa: BLE001
            self._append_result(f"状态读取失败：{type(exc).__name__}: {exc}")
            return
        self._refresh_readiness(snapshot)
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
    root = tk.Tk()
    try:
        config = desktop.load_config()
    except desktop.DesktopError as exc:
        messagebox.showerror("配置读取失败", str(exc))
        config = None
    DesktopApp(root, config=config)
    root.mainloop()
    return 0


__all__ = ["DesktopApp", "run_desktop"]