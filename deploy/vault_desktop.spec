# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec：个人金库轻量 Windows 桌面程序（客户端 / 服务端双模式）
#
# 构建：
#   uv run --extra tray pyinstaller deploy/vault_desktop.spec --noconfirm --clean
# 产物：
#   dist/personal-vault/personal-vault.exe（无控制台窗口，按目录分发）
#   dist/personal-vault/harness.exe（控制台 CLI，供 PATH 中的 harness.cmd 调用）

import os

_project_root = os.path.abspath(os.path.join(SPECPATH, '..'))

a = Analysis(
    [os.path.join(SPECPATH, 'vault_desktop_entry.py')],
    pathex=[_project_root],
    binaries=[],
    datas=[],
    hiddenimports=[
        'server.vault.desktop',
        'server.vault.desktop_ui',
        'server.vault.cli',
        'server.vault.desktop_background',
        'server.vault.desktop_legacy',
        'server.vault.desktop_scheduler',
        'server.vault.desktop_tray',
        'server.vault.updater',
        'server.desktop.icon',
        'server.vault.service',
        'server.vault.entry_skill',
        'server.vault.skills',
        'server.vault.skill_versions',
        'server.vault.changes',
        'server.vault.failures',
        'server.vault.projects',
        'server.vault.request_review',
        'server.vault.mcp_setup',
        'server.mcp_server.server',
        'server.mcp_server.tools',
        'server.mcp_server.model_tools',
        'server.mcp_server.__main__',
        'server.vault.assets',
        'server.vault.rule_events',
        'server.vault.rule_health',
        'server.vault.bootstrap',
        'server.vault.materialize',
        'server.vault.sync',
        'server.vault.nightly',
        'server.vault.memory_consolidate',
        'server.vault.memory_graph',
        'server.distill_personal.llm_provider',
        'yaml',
        'tkinter',
        'tkinter.ttk',
        'tkinter.messagebox',
        'pystray',
        'pystray._win32',
        'pystray._base',
        'pystray._util',
        'pystray._util.win32',
        'PIL',
        'PIL.Image',
        'PIL.ImageDraw',
        'PIL.ImageFont',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'fastapi',
        'uvicorn',
        'sqlalchemy',
        'alembic',
        'qdrant_client',
        'pytest',
        'psycopg2',
        'pygit2',
        'numpy',
        'server.desktop.tray',
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='personal-vault',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
)

cli_exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='harness',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    cli_exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='personal-vault',
)