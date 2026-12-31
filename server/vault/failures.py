"""本机失败收件箱：把错误持久化为模型下次可读、可修复的状态。

职责：在 `<vault>/.harness-cache/errors/` 写入结构化失败记录，支持指纹去重、
复发重开、查询、关闭/忽略，以及按 action_key 批量自动恢复；给上下文注入和
CLI/MCP/桌面端提供同一事实来源。
不负责：替调用方决定重试策略，也不把错误记录提交到 Git。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

FAILURES_RELDIR = ".harness-cache/errors"
CATEGORIES = ("auto_retry", "model_fix", "human_action")
STATUSES = ("open", "resolved", "ignored")
_ERROR_ID_RE = re.compile(r"^E\d{4,}$")
_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(api[_-]?key|token|password|passwd|secret|authorization)(\s*[=:]\s*)(\S+)"),
    re.compile(r"\b(?:sk|ghp|gho|glpat|github_pat)-[A-Za-z0-9_\-]{8,}\b"),
)


class FailureError(ValueError):
    """失败记录编号非法或记录不存在。"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _errors_dir(root: Path | str) -> Path:
    return Path(root) / FAILURES_RELDIR


def _redact_text(value: Any) -> str:
    text = str(value if value is not None else "")
    for pattern in _SECRET_PATTERNS:
        if pattern.groups >= 2:
            text = pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)
        else:
            text = pattern.sub("***", text)
    return text[:4000]


_SENSITIVE_KEY_RE = re.compile(r"(?i)(api[_-]?key|token|password|passwd|secret|authorization)")


def _sanitize(value: Any) -> Any:
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, dict):
        return {
            str(k): ("***" if _SENSITIVE_KEY_RE.search(str(k)) else _sanitize(v))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_sanitize(item) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _redact_text(value)


def _fingerprint(source: str, operation: str, error_code: str, action_key: str, targets: list[str], message: str) -> str:
    basis = "|".join([
        source.strip(),
        operation.strip(),
        error_code.strip(),
        action_key.strip(),
        ",".join(targets),
        message[:160],
    ])
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:24]


def _read_record(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FailureError(f"失败记录无法读取或解析：{path}（{exc}）") from exc
    if not isinstance(data, dict) or not str(data.get("id") or ""):
        raise FailureError(f"失败记录格式无效：{path}")
    return data


def _write_record(root: Path, record: dict[str, Any]) -> None:
    directory = _errors_dir(root)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{record['id']}.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def _record_path(root: Path | str, error_id: str) -> Path:
    clean = str(error_id or "").strip().upper()
    if not _ERROR_ID_RE.match(clean):
        raise FailureError(f"失败记录编号不合法：{error_id!r}（示例：E0001）")
    return _errors_dir(root) / f"{clean}.json"


def _load_all(root: Path | str) -> list[dict[str, Any]]:
    directory = _errors_dir(root)
    if not directory.is_dir():
        return []
    records: list[dict[str, Any]] = []
    for path in sorted(directory.glob("E*.json")):
        try:
            records.append(_read_record(path))
        except FailureError:
            continue
    return records


def _next_id(root: Path | str) -> str:
    highest = 0
    for record in _load_all(root):
        match = re.match(r"^E(\d+)$", str(record.get("id") or ""))
        if match:
            highest = max(highest, int(match.group(1)))
    return f"E{highest + 1:04d}"


def _merge_existing(record: dict[str, Any], updates: dict[str, Any], now: str) -> None:
    record["count"] = int(record.get("count") or 1) + 1
    record["last_seen"] = now
    record["updated_at"] = now
    for key in ("message", "category", "retryable"):
        record[key] = updates[key]
    if updates["details"] is not None:
        record["details"] = updates["details"]
    if updates["next_actions"] is not None:
        record["next_actions"] = updates["next_actions"]
    if record.get("status") == "resolved":
        record["status"] = "open"
        record["resolved_at"] = ""
        record["resolved_by"] = ""
        record["resolution"] = ""


def record_failure(
    root: Path | str,
    *,
    source: str,
    operation: str,
    error_code: str,
    message: str,
    category: str = "model_fix",
    action_key: str = "",
    targets: Iterable[str] | None = None,
    next_actions: Iterable[str] | None = None,
    retryable: bool = False,
    details: Any = None,
) -> dict[str, Any]:
    """写入或更新一条失败记录；相同指纹只累加次数，已解决记录复发会重新打开。"""
    base = Path(root)
    clean_category = category if category in CATEGORIES else "model_fix"
    clean_targets = [str(item).replace("\\", "/") for item in (targets or []) if str(item).strip()]
    clean_message = _redact_text(message)
    clean_key = str(action_key or "").strip()
    fingerprint = _fingerprint(
        str(source or ""), str(operation or ""), str(error_code or ""),
        clean_key, clean_targets, clean_message,
    )
    updates = {
        "message": clean_message, "category": clean_category, "retryable": bool(retryable),
        "details": _sanitize(details) if details is not None else None,
        "next_actions": _sanitize(list(next_actions)) if next_actions is not None else None,
    }
    now = _now()
    records = _load_all(base)
    same_key_records = [
        record for record in records
        if clean_key and record.get("action_key") == clean_key and record.get("source") == str(source or "")
    ]
    matches = same_key_records or [record for record in records if record.get("fingerprint") == fingerprint]
    if matches:
        open_matches = [record for record in matches if record.get("status") == "open"]
        chosen = open_matches[-1] if open_matches else matches[-1]
        _merge_existing(chosen, updates, now)
        _write_record(base, chosen)
        for other in matches:
            if other is not chosen and other.get("status") == "open":
                _set_status(
                    base, str(other["id"]), "resolved", by="auto",
                    resolution=f"重复记录已合并到 {chosen['id']}",
                )
        return dict(chosen)
    record = {
        "id": _next_id(base), "fingerprint": fingerprint, "action_key": clean_key,
        "source": str(source or ""), "operation": str(operation or ""), "error_code": str(error_code or ""),
        "category": clean_category, "message": clean_message,
        "details": updates["details"] if updates["details"] is not None else {},
        "targets": clean_targets,
        "next_actions": updates["next_actions"] if updates["next_actions"] is not None else [],
        "retryable": bool(retryable), "attempts": 1, "count": 1, "status": "open",
        "created_at": now, "updated_at": now, "last_seen": now,
        "resolved_at": "", "resolved_by": "", "resolution": "",
    }
    _write_record(base, record)
    return dict(record)


def show_failure(root: Path | str, error_id: str) -> dict[str, Any]:
    """按编号读取一条失败记录。"""
    path = _record_path(root, error_id)
    if not path.is_file():
        raise FailureError(f"失败记录不存在：{error_id}")
    return _read_record(path)


def list_failures(
    root: Path | str,
    *,
    status: str = "open",
    source: str = "",
    category: str = "",
    limit: int = 50,
) -> dict[str, Any]:
    """列出失败记录；status="all" 时不过滤状态。"""
    clean_status = str(status or "open").strip().lower()
    if clean_status not in (*STATUSES, "all"):
        raise FailureError(f"不支持的失败状态过滤：{status!r}")
    items = _load_all(root)
    if clean_status != "all":
        items = [item for item in items if item.get("status") == clean_status]
    if source:
        items = [item for item in items if item.get("source") == source]
    if category:
        items = [item for item in items if item.get("category") == category]
    items.sort(key=lambda item: (str(item.get("last_seen") or ""), str(item.get("id") or "")), reverse=True)
    open_total = sum(1 for item in _load_all(root) if item.get("status") == "open")
    capped = items[: max(1, int(limit or 50))]
    return {"ok": True, "total": len(items), "open_total": open_total, "items": capped}


def _set_status(
    root: Path | str,
    error_id: str,
    status: str,
    *,
    by: str,
    resolution: str,
) -> dict[str, Any]:
    path = _record_path(root, error_id)
    if not path.is_file():
        raise FailureError(f"失败记录不存在：{error_id}")
    record = _read_record(path)
    record["status"] = status
    record["updated_at"] = _now()
    record["resolved_by"] = str(by or "")
    record["resolution"] = _redact_text(resolution)
    record["resolved_at"] = _now() if status == "resolved" else ""
    _write_record(root, record)
    return dict(record)


def resolve_failure(
    root: Path | str,
    error_id: str,
    *,
    by: str = "model",
    resolution: str = "",
) -> dict[str, Any]:
    """把一条失败记录标记为已解决。"""
    return _set_status(root, error_id, "resolved", by=by, resolution=resolution)


def ignore_failure(
    root: Path | str,
    error_id: str,
    *,
    by: str = "user",
    resolution: str = "",
) -> dict[str, Any]:
    """把一条失败记录标记为忽略（不再出现在待处理上下文）。"""
    return _set_status(root, error_id, "ignored", by=by, resolution=resolution)


def resolve_action_key(
    root: Path | str,
    action_key: str,
    *,
    resolution: str = "对应操作重试成功",
    by: str = "auto",
) -> int:
    """关闭指定 action_key 下所有未解决失败，返回关闭数量。"""
    key = str(action_key or "").strip()
    if not key:
        return 0
    closed = 0
    for record in _load_all(root):
        if record.get("status") != "open" or record.get("action_key") != key:
            continue
        _set_status(root, str(record["id"]), "resolved", by=by, resolution=resolution)
        closed += 1
    return closed


def reconcile_actions(
    root: Path | str,
    prefix: str,
    active_keys: Iterable[str],
    *,
    resolution: str = "对应问题已不再出现",
) -> int:
    """关闭以 prefix 开头但已不在 active_keys 中的未解决失败。"""
    clean_prefix = str(prefix or "")
    active = {str(item) for item in active_keys}
    closed = 0
    for record in _load_all(root):
        key = str(record.get("action_key") or "")
        if record.get("status") != "open" or not key.startswith(clean_prefix) or key in active:
            continue
        _set_status(root, str(record["id"]), "resolved", by="auto", resolution=resolution)
        closed += 1
    return closed


def open_summary(root: Path | str, *, limit: int = 10) -> dict[str, Any]:
    """给上下文载荷用的未解决失败摘要。"""
    listing = list_failures(root, status="open", limit=limit)
    return {
        "total": listing["open_total"],
        "items": [
            {
                "id": item.get("id", ""),
                "category": item.get("category", ""),
                "source": item.get("source", ""),
                "operation": item.get("operation", ""),
                "error_code": item.get("error_code", ""),
                "message": item.get("message", ""),
                "next_actions": item.get("next_actions") or [],
                "targets": item.get("targets") or [],
                "count": item.get("count", 1),
                "last_seen": item.get("last_seen", ""),
            }
            for item in listing["items"]
        ],
    }


def render_lines(items: Iterable[dict[str, Any]], *, limit: int = 5) -> list[str]:
    """把失败记录渲染为短 Markdown 行，用于上下文注入。"""
    lines: list[str] = []
    for item in list(items)[: max(1, limit)]:
        error_id = item.get("id", "")
        category = item.get("category", "")
        source = "/".join(str(part) for part in (item.get("source"), item.get("operation")) if part)
        message = " ".join(str(item.get("message") or "").split())
        if len(message) > 180:
            message = message[:177] + "..."
        actions = item.get("next_actions") or []
        hint = f"；先做：{actions[0]}" if actions else ""
        lines.append(
            f"- [{error_id}][{category}] {source}: {message}{hint}（详情：harness error show {error_id}）"
        )
    return lines


__all__ = [
    "CATEGORIES",
    "FAILURES_RELDIR",
    "FailureError",
    "STATUSES",
    "ignore_failure",
    "list_failures",
    "open_summary",
    "reconcile_actions",
    "record_failure",
    "render_lines",
    "resolve_action_key",
    "resolve_failure",
    "show_failure",
]