"""规则资产使用事件与效果反馈。

存储分两层：
- 本机明细：`.harness-cache/usage/events.jsonl`（不随 Git 同步，可含备注 / 任务号）
- 跨设备汇总：`usage/<device_id>.jsonl`（随 vault 同步，只保留事件必要字段，不含对话原文）

事件模型：
- `surfaced`：上下文 / 检索把资产展示给模型时自动记录（只记 ID，不记提问原文）
- `applied` / `success` / `failed` / `misleading` / `not_applicable` / `corrected` /
  `conflict` / `trigger_miss` / `scenario_pass` / `scenario_fail`：由模型或人反馈

每条事件带唯一 `eid`，合并本地明细与同步汇总时按 `eid` 去重，避免本机事件重复计数。
"""

from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

USAGE_DIR_RELPATH = ".harness-cache/usage"
LOCAL_LOG_FILENAME = "events.jsonl"
SYNCED_USAGE_DIRNAME = "usage"

EVENT_SURFACED = "surfaced"
EVENT_APPLIED = "applied"
EVENT_SUCCESS = "success"
EVENT_FAILED = "failed"
EVENT_MISLEADING = "misleading"
EVENT_NOT_APPLICABLE = "not_applicable"
EVENT_CORRECTED = "corrected"
EVENT_CONFLICT = "conflict"
EVENT_TRIGGER_MISS = "trigger_miss"
EVENT_SCENARIO_PASS = "scenario_pass"
EVENT_SCENARIO_FAIL = "scenario_fail"

EVENT_TYPES: tuple[str, ...] = (
    EVENT_SURFACED,
    EVENT_APPLIED,
    EVENT_SUCCESS,
    EVENT_FAILED,
    EVENT_MISLEADING,
    EVENT_NOT_APPLICABLE,
    EVENT_CORRECTED,
    EVENT_CONFLICT,
    EVENT_TRIGGER_MISS,
    EVENT_SCENARIO_PASS,
    EVENT_SCENARIO_FAIL,
)
FEEDBACK_EVENTS: tuple[str, ...] = tuple(
    event for event in EVENT_TYPES if event != EVENT_SURFACED
)

ASSET_EVENT_KINDS = ("memory", "rule", "gotcha", "scenario")

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.\-/]+$")
_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_NOTE_MAX_CHARS = 240
_TASK_ID_MAX_CHARS = 80
_PROJECT_MAX_CHARS = 80
_WRITE_LOCK = threading.Lock()


class RuleEventError(ValueError):
    """事件参数或存储写入不合法。"""


def local_log_path(root: Path | str) -> Path:
    return Path(root) / USAGE_DIR_RELPATH / LOCAL_LOG_FILENAME


def synced_usage_dir(root: Path | str) -> Path:
    return Path(root) / SYNCED_USAGE_DIRNAME


def synced_log_path(root: Path | str, device_id: str) -> Path:
    return synced_usage_dir(root) / f"{device_id}.jsonl"


def _validated_asset_id(asset_id: str) -> str:
    value = str(asset_id or "").strip().lstrip("/")
    if not value:
        raise RuleEventError("asset_id 不能为空")
    if len(value) > 96 or not _SAFE_ID_RE.match(value):
        raise RuleEventError(f"asset_id 含有非法字符：{asset_id!r}")
    return value


def _device_id_from_profile(root: Path) -> str:
    try:
        from server.vault.profile import get_active_account, load_profile
        from server.vault.bootstrap import default_local_root

        account = get_active_account()
        if not account:
            return ""
        profile = load_profile(account)
        if profile is None or not profile.device_id:
            return ""
        configured = Path(profile.local_root) if profile.local_root else default_local_root(account)
        if configured.resolve() == Path(root).resolve():
            return profile.device_id
    except Exception:  # noqa: BLE001 - profile 不可用时退回本机稳定文件 ID
        return ""
    return ""


def read_device_id_for_vault(root: Path | str) -> str:
    """只读解析本机设备 ID：不走文件创建，读路径不产生副作用。"""
    base = Path(root)
    profile_id = _device_id_from_profile(base)
    if profile_id and _DEVICE_ID_RE.match(profile_id):
        return profile_id
    path = base / USAGE_DIR_RELPATH / "device_id"
    if path.is_file():
        try:
            saved = path.read_text(encoding="utf-8").strip()
        except OSError:
            saved = ""
        if saved and _DEVICE_ID_RE.match(saved):
            return saved
    return ""


def device_id_for_vault(root: Path | str) -> str:
    """解析本机写同步事件用的设备 ID。

    优先使用匹配当前 vault 的账号 profile.device_id（跨机稳定、与同步日志一致）；
    直接指定临时 / 未登录目录时，在 `.harness-cache/device_id` 里生成并复用本机 ID。
    """
    base = Path(root)
    existing = read_device_id_for_vault(base)
    if existing:
        return existing
    path = base / USAGE_DIR_RELPATH / "device_id"
    generated = "local-" + uuid.uuid4().hex[:10]
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(generated + "\n")
    return generated


def candidate_visible_locally(status: str, origin_device: str, *, device_id: str) -> bool:
    """候选资产可见性：本机提交的候选本机可见，跨端默认隐藏；旧的无来源候选保持可见。"""
    if str(status or "").strip().lower() != "candidate":
        return True
    origin = str(origin_device or "").strip()
    if not origin:
        return True
    return bool(device_id) and origin == device_id


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(payload, ensure_ascii=False, sort_keys=False)
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(line + "\n")


def _compact_event(event: dict[str, Any]) -> dict[str, Any]:
    # 同步出去的是紧凑事件：不带备注 / 任务号 / 提问原文，避免把对话内容带进 Git
    keys = ("eid", "ts", "asset_id", "event", "project", "source")
    return {key: event.get(key, "") for key in keys}


def record_event(
    root: Path | str,
    asset_id: str,
    event: str,
    *,
    project: str = "",
    task_id: str = "",
    note: str = "",
    source: str = "manual",
    ts: str = "",
    device_id: str = "",
    sync: bool = True,
) -> dict[str, Any]:
    """记录一条资产使用事件；写本地明细，并按需写跨设备紧凑汇总。"""
    normalized_id = _validated_asset_id(asset_id)
    event_name = str(event or "").strip().lower()
    if event_name not in EVENT_TYPES:
        raise RuleEventError(
            f"未知事件类型：{event!r}，可选：{' / '.join(EVENT_TYPES)}"
        )
    base = Path(root)
    stamp = (ts or "").strip() or _now_iso()
    clean_project = str(project or "").strip()[:_PROJECT_MAX_CHARS]
    clean_task = str(task_id or "").strip()[:_TASK_ID_MAX_CHARS]
    clean_source = str(source or "manual").strip()[:40] or "manual"
    clean_note = " ".join(str(note or "").split())[:_NOTE_MAX_CHARS]
    payload: dict[str, Any] = {
        "eid": uuid.uuid4().hex[:16],
        "ts": stamp,
        "asset_id": normalized_id,
        "event": event_name,
        "project": clean_project,
        "task_id": clean_task,
        "source": clean_source,
        "note": clean_note,
    }
    resolved_device = "" if not sync else (device_id or device_id_for_vault(base))
    if resolved_device and not _DEVICE_ID_RE.match(resolved_device):
        raise RuleEventError(f"device_id 不合法：{resolved_device!r}")

    with _WRITE_LOCK:
        _append_jsonl(local_log_path(base), payload)
        if sync:
            _append_jsonl(synced_log_path(base, resolved_device), _compact_event(payload))

    result = dict(payload)
    if resolved_device:
        result["device_id"] = resolved_device
    return result


def record_surfaced(
    root: Path | str,
    asset_ids: Iterable[str],
    *,
    project: str = "",
    source: str = "context",
    device_id: str = "",
    sync: bool = True,
) -> int:
    """批量记录 `surfaced`；同一批内重复 ID 只记一次，返回实际写入条数。"""
    unique: list[str] = []
    for raw in asset_ids:
        try:
            normalized = _validated_asset_id(str(raw))
        except RuleEventError:
            continue
        if normalized not in unique:
            unique.append(normalized)
    if not unique:
        return 0
    count = 0
    for asset_id in unique:
        record_event(
            root,
            asset_id,
            EVENT_SURFACED,
            project=project,
            source=source,
            device_id=device_id,
            sync=sync,
        )
        count += 1
    return count


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    items: list[dict[str, Any]] = []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            items.append(data)
    return items


def _event_key(event: dict[str, Any]) -> str:
    eid = str(event.get("eid") or "").strip()
    if eid:
        return f"eid:{eid}"
    return "|".join(
        str(event.get(key) or "")
        for key in ("ts", "asset_id", "event", "project", "source")
    )


def list_events(
    root: Path | str,
    *,
    asset_id: str = "",
    event: str = "",
    source: str = "",
    since: str = "",
    limit: int = 0,
    include_synced: bool = True,
) -> list[dict[str, Any]]:
    """列出事件（本地明细 + 其他设备的同步汇总），按 eid 去重、按时间升序。

    `limit > 0` 时返回最近的 limit 条（仍按时间升序排列）。
    """
    base = Path(root)
    merged: dict[str, dict[str, Any]] = {}
    for item in _read_jsonl(local_log_path(base)):
        normalized = _normalize_stored(item, source_file="local")
        merged[_event_key(normalized)] = normalized
    if include_synced and synced_usage_dir(base).is_dir():
        for path in sorted(synced_usage_dir(base).glob("*.jsonl")):
            device = path.stem
            for item in _read_jsonl(path):
                normalized = _normalize_stored(item, source_file=f"sync:{device}")
                key = _event_key(normalized)
                if key not in merged:
                    merged[key] = normalized

    wanted_asset = str(asset_id or "").strip().lstrip("/")
    wanted_event = str(event or "").strip().lower()
    wanted_source = str(source or "").strip()
    wanted_since = str(since or "").strip()
    result: list[dict[str, Any]] = []
    for item in merged.values():
        if wanted_asset and item.get("asset_id") != wanted_asset:
            continue
        if wanted_event and item.get("event") != wanted_event:
            continue
        if wanted_source and item.get("source") != wanted_source:
            continue
        if wanted_since and str(item.get("ts") or "") < wanted_since:
            continue
        result.append(item)
    result.sort(key=lambda row: (str(row.get("ts") or ""), str(row.get("eid") or "")))
    if limit and limit > 0:
        result = result[-limit:]
    return result


def _normalize_stored(item: dict[str, Any], *, source_file: str) -> dict[str, Any]:
    return {
        "eid": str(item.get("eid") or ""),
        "ts": str(item.get("ts") or ""),
        "asset_id": str(item.get("asset_id") or "").strip().lstrip("/"),
        "event": str(item.get("event") or "").strip().lower(),
        "project": str(item.get("project") or ""),
        "task_id": str(item.get("task_id") or ""),
        "source": str(item.get("source") or ""),
        "note": str(item.get("note") or ""),
        "_stored_in": source_file,
    }


__all__ = [
    "ASSET_EVENT_KINDS",
    "EVENT_APPLIED",
    "EVENT_CONFLICT",
    "EVENT_CORRECTED",
    "EVENT_FAILED",
    "EVENT_MISLEADING",
    "EVENT_NOT_APPLICABLE",
    "EVENT_SCENARIO_FAIL",
    "EVENT_SCENARIO_PASS",
    "EVENT_SUCCESS",
    "EVENT_SURFACED",
    "EVENT_TRIGGER_MISS",
    "EVENT_TYPES",
    "FEEDBACK_EVENTS",
    "LOCAL_LOG_FILENAME",
    "RuleEventError",
    "SYNCED_USAGE_DIRNAME",
    "USAGE_DIR_RELPATH",
    "candidate_visible_locally",
    "device_id_for_vault",
    "list_events",
    "local_log_path",
    "read_device_id_for_vault",
    "record_event",
    "record_surfaced",
    "synced_log_path",
    "synced_usage_dir",
]