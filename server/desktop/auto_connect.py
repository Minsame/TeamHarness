"""自动探测本机 agent 软件并写入 MCP 配置。

启动 exe 时自动扫描本机已安装的 AI coding 软件（trae / claude_code / cursor / windsurf），
为每个检测到的软件写入 MCP server 配置，指向本地 exe 的 `--mcp-stdio` 模式。

工作流程：
1. 调用 CodingSoftwareRegistry.discover_installed() 探测本机软件
2. 对每个有 mcp_config 的软件，生成 MCP server 配置入口
3. 读取目标配置文件（存在则合并，不存在则新建）
4. 写入合并后的配置（幂等：重复运行不产生副作用）

幂等性保证：
- 只修改 mcpServers["teamharness"] 键，不触碰其他 MCP server 配置
- 已存在且配置相同时跳过写入
"""

from __future__ import annotations

import json
import logging
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from server.coding_adapters.fingerprints import SOFTWARE_FINGERPRINTS, resolve_path
from server.coding_adapters.registry import CodingSoftwareRegistry

logger = logging.getLogger(__name__)

# MCP server 配置中的标识名
MCP_SERVER_KEY = "teamharness"


@dataclass
class ConnectResult:
    """单个软件的接入结果。"""

    software_name: str  # 软件标识（trae/claude_code/cursor/windsurf）
    ok: bool  # 是否成功写入配置
    message: str  # 结果描述
    config_path: str = ""  # 写入的配置文件路径
    skipped: bool = False  # 是否跳过（无 mcp_config 或已存在相同配置）


@dataclass
class AutoConnectConfig:
    """自动接入参数。"""

    server_url: str = "http://127.0.0.1:8080"
    exe_path: str = ""  # exe 路径（sys.executable 或 python -m）
    api_key: str = ""  # API Key（可选，用户可后续在 web UI 填入）
    repo_root: str = ""  # 本地工作目录（默认 ~/.teamharness）


def _resolve_exe_command(exe_path: str) -> tuple[str, list[str]]:
    """解析 MCP server 启动命令。

    PyInstaller 打包后 sys.executable 是 exe 路径，直接用 exe --mcp-stdio。
    开发模式下 sys.executable 是 python 解释器，用 python -m server.mcp_server。

    Returns:
        (command, args) 元组
    """
    if not exe_path:
        exe_path = sys.executable

    # 判断是否是 PyInstaller 打包的 exe（frozen）
    if getattr(sys, "frozen", False):
        return exe_path, ["--mcp-stdio"]

    # 开发模式：python -m server.mcp_server
    return exe_path, ["-m", "server.mcp_server"]


def generate_mcp_entry(config: AutoConnectConfig) -> dict:
    """生成单个 MCP server 配置入口。

    Returns:
        {"command": ..., "args": [...], "env": {...}}
    """
    command, args = _resolve_exe_command(config.exe_path)
    repo_root = config.repo_root or str(
        Path.home() / ".teamharness"
    )

    entry: dict = {
        "command": command,
        "args": args,
        "env": {
            "TEAMHARNESS_SERVER_URL": config.server_url,
            "TEAMHARNESS_REPO_ROOT": repo_root,
        },
    }
    if config.api_key:
        entry["env"]["TEAMHARNESS_API_KEY"] = config.api_key
    return entry


def _merge_mcp_config(
    existing: dict,
    server_key: str,
    entry: dict,
) -> tuple[dict, bool]:
    """将 MCP server 入口合并到已有配置中。

    Returns:
        (merged_config, changed) — changed=False 表示配置未变（幂等跳过）
    """
    merged = dict(existing)
    if "mcpServers" not in merged or not isinstance(merged["mcpServers"], dict):
        merged["mcpServers"] = {}

    existing_entry = merged["mcpServers"].get(server_key)
    if existing_entry == entry:
        return merged, False  # 配置完全一致，无需写入

    merged["mcpServers"][server_key] = entry
    return merged, True


def _write_json_config(
    config_path: Path,
    server_key: str,
    entry: dict,
) -> tuple[bool, str]:
    """读取-合并-写入 JSON MCP 配置文件。

    Returns:
        (written, message) — written=True 表示已写入或已存在一致配置
    """
    # 确保父目录存在
    config_path.parent.mkdir(parents=True, exist_ok=True)

    # 读取已有配置
    existing: dict = {}
    if config_path.is_file():
        try:
            raw = config_path.read_text(encoding="utf-8")
            existing = json.loads(raw) if raw.strip() else {}
            if not isinstance(existing, dict):
                existing = {}
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("读取 %s 失败，将覆盖: %s", config_path, exc)
            existing = {}

    # 合并
    merged, changed = _merge_mcp_config(existing, server_key, entry)

    if not changed:
        return True, f"配置已存在且一致，跳过写入: {config_path}"

    # 写入
    try:
        content = json.dumps(merged, indent=2, ensure_ascii=False)
        # 用 UTF8Encoding(False) 避免 BOM
        config_path.write_text(content + "\n", encoding="utf-8")
        return True, f"配置已写入: {config_path}"
    except OSError as exc:
        return False, f"写入失败: {exc}"


def auto_connect_agents(
    *,
    server_url: str = "http://127.0.0.1:8080",
    exe_path: str = "",
    api_key: str = "",
    repo_root: str = "",
) -> list[ConnectResult]:
    """自动探测本机 agent 软件并写入 MCP 配置。

    Args:
        server_url: TeamHarness 服务端 URL
        exe_path: MCP server 启动命令路径（默认 sys.executable）
        api_key: API Key（可选）
        repo_root: 本地工作目录（默认 ~/.teamharness）

    Returns:
        每个检测到的软件的接入结果列表
    """
    config = AutoConnectConfig(
        server_url=server_url,
        exe_path=exe_path,
        api_key=api_key,
        repo_root=repo_root,
    )

    entry = generate_mcp_entry(config)
    registry = CodingSoftwareRegistry()
    installed = registry.discover_installed()

    results: list[ConnectResult] = []

    for sw in installed:
        fp = SOFTWARE_FINGERPRINTS.get(sw.name, {})
        mcp_config = fp.get("mcp_config")

        if not mcp_config:
            results.append(ConnectResult(
                software_name=sw.name,
                ok=False,
                skipped=True,
                message=f"不支持 MCP 协议，跳过",
            ))
            continue

        config_path_str = mcp_config["config_path"]
        config_path = resolve_path(config_path_str)
        server_key = mcp_config.get("server_key", MCP_SERVER_KEY)

        ok, message = _write_json_config(config_path, server_key, entry)
        results.append(ConnectResult(
            software_name=sw.name,
            ok=ok,
            message=message,
            config_path=str(config_path),
            skipped=ok and not config_path.is_file(),
        ))

    return results


__all__ = [
    "AutoConnectConfig",
    "ConnectResult",
    "auto_connect_agents",
    "generate_mcp_entry",
    "MCP_SERVER_KEY",
]
