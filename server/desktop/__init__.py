"""TeamHarness 桌面端模块（Windows 托盘 GUI 完整版，阶段5）。

提供：
- 系统托盘图标 + 右键菜单（pystray + pillow）
- 内嵌 FastAPI + All-in-One runtime（uvicorn 后台线程）
- 开机自启动管理（Windows 注册表）
- 本地 Web UI 同源部署（FastAPI 挂载 frontend/）

打包：
    pyinstaller deploy/desktop.spec --noconfirm --clean
启动：
    teamharness-desktop.exe            # 启动托盘 GUI
    teamharness-desktop.exe --headless # 仅启动服务，无 GUI（CI/调试用）
"""
