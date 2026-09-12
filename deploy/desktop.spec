# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec：TeamHarness 桌面端（Windows 托盘 GUI + 内嵌服务）
#
# 用法：
#   pip install pyinstaller pystray pillow
#   pyinstaller deploy/desktop.spec --noconfirm --clean
#
# 产物：
#   dist/teamharness-desktop.exe  （Windows 单 exe，包含前端 + 托盘 GUI）
#
# 设计要点：
# 1. 内嵌前端静态文件（frontend/）作为 datas，运行时挂载到 FastAPI
# 2. 内嵌 SQLite + sqlite-vec + libgit2 三件套（与 all_in_one.spec 一致）
# 3. windowed=True：无控制台窗口（系统托盘 GUI 不需要终端）
# 4. icon=deploy/teamharness.ico（按需添加图标）
# 5. 复用 server.app + All-in-One runtime（不重复打包逻辑）

block_cipher = None

# spec 内相对路径以 spec 所在目录（deploy/）解析；
# 用 SPECPATH 换算项目根，保证在任意 CWD 下执行均可构建。
import os

_project_root = os.path.abspath(os.path.join(SPECPATH, '..'))

# 运行时动态加载的 native DLL（PyInstaller 依赖分析收集不到，需显式打包）：
# - sqlite_vec/vec0.dll：conn.load_extension() 运行时加载
# - pygit2/git2.dll：_libgit2.pyd 延迟加载
_extra_binaries = []
try:
    import sqlite_vec
    _vec0 = sqlite_vec.loadable_path()  # 无扩展名（Windows 下实际文件为 vec0.dll）
    if not os.path.isfile(_vec0) and os.path.isfile(_vec0 + '.dll'):
        _vec0 = _vec0 + '.dll'
    if os.path.isfile(_vec0):
        _extra_binaries.append((_vec0, 'sqlite_vec'))
except Exception:
    pass
try:
    import pygit2
    _git2 = os.path.join(os.path.dirname(pygit2.__file__), 'git2.dll')
    if os.path.isfile(_git2):
        # 放 bundle 根目录：exe 所在目录必在 DLL 搜索路径中
        _extra_binaries.append((_git2, '.'))
except Exception:
    pass

a = Analysis(
    [os.path.join(SPECPATH, 'desktop_entry.py')],
    pathex=[_project_root],
    binaries=_extra_binaries,
    datas=[
        # 前端静态文件（Vue SPA：index.html + vendor/ + services/）
        (os.path.join(_project_root, 'frontend'), 'frontend'),
    ],
    hiddenimports=[
        # 桌面端依赖
        'pystray',
        'pystray._win32',
        'PIL',
        'PIL.Image',
        'PIL.ImageDraw',
        'PIL.ImageFont',
        # FastAPI / uvicorn
        'uvicorn.logging',
        'uvicorn.loops',
        'uvicorn.loops.auto',
        'uvicorn.protocols',
        'uvicorn.protocols.http.auto',
        'uvicorn.protocols.websockets.auto',
        'uvicorn.lifespan',
        'uvicorn.lifespan.on',
        # sqlite-vec native 扩展
        'sqlite_vec',
        # pygit2 + libgit2 绑定
        'pygit2',
        # FastAPI 静态文件服务
        'fastapi.staticfiles',
        'fastapi.responses',
        # 项目内模块（与 all_in_one.spec 对齐）
        'server.app',
        'server.deploy',
        'server.deploy.all_in_one',
        'server.deploy.config',
        'server.deploy.api_versioning',
        'server.deploy.schema_version',
        'server.deploy.backup',
        'server.deploy.migrations',
        'server.desktop',
        'server.desktop.tray',
        'server.desktop.runtime',
        'server.desktop.autostart',
        'server.desktop.icon',
        'server.desktop.auto_connect',
        'server.common.models',
        'server.infra_git',
        'server.infra_git.git_provider',
        'server.infra_git.webhook',
        'server.infra_git.index_manager',
        'server.infra_git.trae_adapter',
        'server.coding_adapters',
        'server.coding_adapters.fingerprints',
        'server.coding_adapters.registry',
        'server.mcp_server',
        'server.mcp_server.server',
        'server.mcp_server.tools',
        'server.mcp_server.transport_bridge',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # 排除桌面端不需要的依赖（PG/Qdrant 走 docker-compose 模式）
        'psycopg2',
        'pgvector',
        'qdrant_client',
        'alembic',
        'pytest',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='teamharness-desktop',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,                 # 用 UPX 压缩，减小体积
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,            # 系统托盘 GUI 不需要控制台窗口
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    # icon='deploy/teamharness.ico',  # 按需添加图标
)
