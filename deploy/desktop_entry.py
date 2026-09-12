"""TeamHarness 桌面端入口（PyInstaller spec 入口）。

对应阶段5：Windows 托盘 GUI 完整版，打包为单 exe。

命令行参数：
    teamharness-desktop.exe [--host HOST] [--port PORT]
                            [--data-dir DIR]
                            [--no-browser]
                            [--headless]      # 无 GUI（CI/调试用）
                            [--mcp-stdio]    # MCP stdio server 模式
                            [--auto-connect]  # 自动接入本机 agent 软件
                            [--log-level LEVEL]

打包：
    pyinstaller deploy/desktop.spec --noconfirm --clean
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="teamharness-desktop",
        description="TeamHarness Windows 托盘 GUI（内嵌 FastAPI + All-in-One runtime）",
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8080, help="监听端口（默认 8080）")
    parser.add_argument(
        "--data-dir",
        default=None,
        help="数据目录（默认 ~/.teamharness/data）",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="不自动打开浏览器",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="无 GUI 模式（仅启动服务，无托盘，CI/调试用）",
    )
    parser.add_argument(
        "--mcp-stdio",
        action="store_true",
        help="MCP stdio server 模式（供 agent 软件通过 MCP 协议调用工具）",
    )
    parser.add_argument(
        "--auto-connect",
        action="store_true",
        help="自动探测本机 agent 软件并写入 MCP 配置（运行后退出）",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="日志级别",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    )

    # 标记 All-in-One 模式（DeployConfig 探测依据）
    import os
    os.environ["TEAMHARNESS_ALL_IN_ONE"] = "true"

    # --auto-connect：探测本机 agent 软件 + 写入 MCP 配置，运行后退出
    if args.auto_connect:
        from server.desktop.auto_connect import auto_connect_agents
        results = auto_connect_agents(
            server_url=f"http://{args.host}:{args.port}",
            exe_path=sys.executable,
        )
        for r in results:
            status = "OK" if r.ok else "SKIP"
            print(f"[{status}] {r.software_name}: {r.message}", file=sys.stderr)
        print(f"自动接入完成：{sum(1 for r in results if r.ok)} 成功 / {len(results)} 检测到", file=sys.stderr)
        return 0

    # --mcp-stdio：作为 MCP stdio server 启动（供 agent 软件通过 MCP 协议调用）
    if args.mcp_stdio:
        from server.mcp_server.__main__ import main as mcp_main
        mcp_main()
        return 0

    from server.desktop.runtime import DesktopRuntime, DesktopRuntimeConfig

    config = DesktopRuntimeConfig(
        host=args.host,
        port=args.port,
        data_dir=Path(args.data_dir) if args.data_dir else None,
        auto_open_browser=not args.no_browser,
    )

    if args.headless:
        # 无 GUI 模式：仅启动 runtime，阻塞主线程
        rt = DesktopRuntime(config)
        rt.start()
        print(
            f"TeamHarness 桌面端 headless 模式启动：http://{args.host}:{args.port}",
            file=sys.stderr,
        )
        print("按 Ctrl+C 退出", file=sys.stderr)
        try:
            import time
            while True:
                time.sleep(60)
        except KeyboardInterrupt:
            rt.stop()
        return 0

    from server.desktop.tray import TrayGUI

    gui = TrayGUI(config=config)
    gui.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
