"""MCP 接入辅助：生成/合并各编码软件的 MCP 配置片段，并检查状态。

职责：把 `teamharness` MCP 入口的命令、参数与实时 `HARNESS_VAULT_ROOT` 写入
支持 JSON MCP 配置的软件；对不支持的软件返回明确原因。
不负责：启动 MCP 进程（由宿主软件拉起）、安装 mcp 依赖。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from server.coding_adapters.fingerprints import SOFTWARE_FINGERPRINTS, resolve_path

SERVER_KEY = "teamharness"


def build_server_entry(root: Path | str, *, command: str = "", args: list[str] | None = None) -> dict[str, Any]:
    """生成单个 MCP server 条目：默认用当前 Python 的 `-m server.mcp_server`。"""
    vault = str(Path(root).expanduser().resolve())
    if args is None:
        args = ["--mcp"] if getattr(sys, "frozen", False) else ["-m", "server.mcp_server"]
    return {
        "command": command or sys.executable,
        "args": list(args),
        "env": {"HARNESS_VAULT_ROOT": vault},
    }


def render_mcp_config(root: Path | str, *, command: str = "", args: list[str] | None = None) -> dict[str, Any]:
    """生成标准 `mcpServers` 配置片段（不写盘）。"""
    return {"mcpServers": {SERVER_KEY: build_server_entry(root, command=command, args=args)}}


def _config_path(software: str) -> tuple[Path | None, str]:
    fingerprint = SOFTWARE_FINGERPRINTS.get(software)
    if not fingerprint:
        raise ValueError(f"未知编码软件：{software!r}")
    meta = fingerprint.get("mcp_config")
    if not isinstance(meta, dict):
        return None, f"{software} 不支持自动写入 MCP 配置（请手动在软件设置中添加）"
    return resolve_path(str(meta.get("config_path") or "")), ""


def setup_mcp(
    root: Path | str,
    software: str,
    *,
    command: str = "",
    args: list[str] | None = None,
) -> dict[str, Any]:
    """把 teamharness 条目合并进指定软件的 JSON MCP 配置（保留其它 server）。"""
    path, reason = _config_path(software)
    if path is None:
        return {"ok": False, "software": software, "path": "", "reason": reason}
    data: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"读取 MCP 配置失败：{path}（{exc}）") from exc
        if isinstance(loaded, dict):
            data = loaded
    servers = data.get("mcpServers") if isinstance(data.get("mcpServers"), dict) else {}
    servers[SERVER_KEY] = build_server_entry(root, command=command, args=args)
    data["mcpServers"] = servers
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return {
        "ok": True,
        "software": software,
        "path": str(path),
        "server": servers[SERVER_KEY],
        "action": "written",
    }


def mcp_status(root: Path | str) -> dict[str, Any]:
    """检查各已知软件的 MCP 配置是否指向当前金库。"""
    vault = str(Path(root).expanduser().resolve())
    items: list[dict[str, Any]] = []
    for software, fingerprint in sorted(SOFTWARE_FINGERPRINTS.items()):
        meta = fingerprint.get("mcp_config")
        if not isinstance(meta, dict):
            items.append({"software": software, "state": "unsupported", "path": ""})
            continue
        path = resolve_path(str(meta.get("config_path") or ""))
        if not path.is_file():
            items.append({"software": software, "state": "missing", "path": str(path)})
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            items.append({"software": software, "state": "invalid", "path": str(path)})
            continue
        entry = ((data.get("mcpServers") or {}).get(SERVER_KEY) if isinstance(data, dict) else None)
        if not isinstance(entry, dict):
            items.append({"software": software, "state": "missing", "path": str(path)})
            continue
        env = entry.get("env") if isinstance(entry.get("env"), dict) else {}
        state = "ok" if str(env.get("HARNESS_VAULT_ROOT") or "") == vault else "drift"
        items.append({"software": software, "state": state, "path": str(path)})
    return {"ok": True, "vault_root": vault, "softwares": items, "env_override": os.environ.get("HARNESS_VAULT_ROOT", "")}


__all__ = ["SERVER_KEY", "build_server_entry", "mcp_status", "render_mcp_config", "setup_mcp"]