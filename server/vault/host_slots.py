"""宿主私有 skill 槽位登记册。

金库在 `.teamharness/hosts.yaml` 登记「某开发软件保留自己的专有 skill、不被公库
同名件覆盖」的槽位。物化公库 skill 到该软件时，命中私有槽位且宿主侧已存在专有
版本，则跳过；宿主侧缺失时仍回退物化公库件。

职责：只读取并解析登记册，提供槽位判定；不负责复制、安装或改写宿主目录。
登记册缺失 / 损坏时按「无私有槽位」处理，公库照常物化，不因一份坏配置阻断同步。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from server.vault.layout import CONFIG_DIR

CONFIG_FILENAME = "hosts.yaml"


def _config_path(root: Path) -> Path:
    return Path(root) / CONFIG_DIR / CONFIG_FILENAME


def _normalize_slots(raw: Any) -> dict[str, str]:
    """把单条 host 的 slots 解析成 `{slot: vault_source}`；非法条目跳过。"""
    slots: dict[str, str] = {}
    if not isinstance(raw, list):
        return slots
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        slot = str(entry.get("slot") or "").strip()
        if not slot:
            continue
        source = str(entry.get("vault_source") or "").strip()
        slots[slot] = source
    return slots


def load_private_slots(root: Path | str) -> dict[str, dict[str, str]]:
    """读取全部私有槽位：`{host: {slot: vault_source}}`。

    缺文件、非映射、YAML 损坏或字段类型异常时返回空映射，公库兜底。
    """
    path = _config_path(Path(root))
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    if not isinstance(data, dict):
        return {}

    result: dict[str, dict[str, str]] = {}
    hosts = data.get("hosts")
    if not isinstance(hosts, list):
        return result
    for entry in hosts:
        if not isinstance(entry, dict):
            continue
        host = str(entry.get("host") or "").strip()
        if not host:
            continue
        slots = _normalize_slots(entry.get("slots"))
        if slots:
            result[host] = slots
    return result


def lookup_slot(root: Path | str, host: str, slot: str) -> str | None:
    """返回登记槽位对应的公库位置（仅血缘标注）；未登记返回 None。"""
    host = str(host or "").strip()
    slot = str(slot or "").strip()
    if not host or not slot:
        return None
    slots = load_private_slots(root).get(host)
    if not slots:
        return None
    return slots.get(slot)


__all__ = [
    "CONFIG_FILENAME",
    "load_private_slots",
    "lookup_slot",
]
