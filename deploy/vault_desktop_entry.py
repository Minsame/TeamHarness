"""个人金库桌面程序打包入口（PyInstaller spec 使用）。"""

from __future__ import annotations

from server.vault.desktop import main

if __name__ == "__main__":
    raise SystemExit(main())