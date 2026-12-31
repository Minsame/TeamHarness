"""个人金库桌面程序打包入口（PyInstaller spec 使用）。

`personal-vault.exe` 启动桌面界面；带 CLI 参数或 `--help` 时转发到通用 CLI；
`personal-vault.exe --mcp` 作为 stdio MCP 入口启动；`harness.exe` 始终作为控制台 CLI。
"""

from __future__ import annotations

import sys
from pathlib import Path

_DESKTOP_FLAGS = ("--run-service", "--headless-status")


def _attach_parent_console() -> None:
    """窗口化 exe 从命令行调用 CLI 时附着父控制台，否则 --help 输出不可见。"""
    if sys.platform != "win32" or (sys.stdout is not None and sys.stderr is not None):
        return
    try:
        import ctypes

        if not ctypes.windll.kernel32.AttachConsole(-1):
            return
        sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
        sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
        sys.stdin = open("CONIN$", "r", encoding="utf-8", errors="replace")
    except OSError:
        return


def _desktop_startup() -> None:
    """桌面启动前维护 CLI 入口，并自动修复已有仓库中缺失/为空的 vault 核心引导文件。"""
    from server.vault import desktop, service, updater
    from server.vault.git_ops import is_repo
    from server.vault.layout import repair_core_files

    try:
        shim = updater.ensure_cli_shim()
        if shim.get("path_error"):
            service._append_log(f"[startup] cli_path_failed {shim['path_error']}")
    except Exception as exc:  # noqa: BLE001 - 入口维护失败不能阻止桌面启动
        service._append_log(f"[startup] cli_shim_failed {exc}")
    try:
        config = desktop.load_config()
        if config is not None:
            root = desktop.vault_root_of(config)
            if is_repo(root):
                repaired = repair_core_files(root)
                if repaired:
                    service._append_log(f"[startup] repaired_core_files {','.join(repaired)}")
    except Exception as exc:  # noqa: BLE001 - 文档修复失败不能阻止桌面启动
        service._append_log(f"[startup] repair_core_files_failed {exc}")


def _run(argv: list[str] | None = None, executable: str | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    name = Path(executable or sys.executable).stem.lower()
    if "--mcp" in args:
        from server.mcp_server.__main__ import main as mcp_main

        mcp_main()
        return 0
    if name == "harness" or (args and args[0] not in _DESKTOP_FLAGS):
        _attach_parent_console()
        if args and args[0] == "--version":
            from server.vault.updater import APP_VERSION

            print(APP_VERSION)
            return 0
        from server.vault.cli import main as cli_main

        try:
            return int(cli_main(args) or 0)
        except SystemExit as exc:
            code = exc.code
            return int(code) if isinstance(code, int) else (0 if code is None else 1)
    from server.vault.desktop import main as desktop_main

    _desktop_startup()
    return int(desktop_main(args))


if __name__ == "__main__":
    raise SystemExit(_run())
