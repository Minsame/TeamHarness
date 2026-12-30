"""个人金库桌面程序打包入口（PyInstaller spec 使用）。

`personal-vault.exe` 启动桌面界面；`personal-vault.exe --mcp` 作为 stdio MCP 入口启动。
"""

from __future__ import annotations

import sys


def _run() -> int:
    if "--mcp" in sys.argv[1:]:
        from server.mcp_server.__main__ import main as mcp_main

        mcp_main()
        return 0
    from server.vault.desktop import main

    return int(main())


if __name__ == "__main__":
    raise SystemExit(_run())