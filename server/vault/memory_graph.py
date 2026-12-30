"""SQLite 记忆图谱侧车：Markdown/Git 是真相层，SQLite 是可重建的派生索引。

核心约定：
- 数据库固定放在 `.harness-cache/memory.sqlite3`，已在 .gitignore 中，不进 Git；
- 节点来自 vault 里的规则 / 踩坑 / 场景 / 个人档案，以及项目、标签、引用和概念节点；
- 边来自 frontmatter 的确定性关系（related / supersedes / applies_to / tagged_with），
  以及夜间整理写入的推断关系（source=inferred）；
- 短期观察（observations）和证据片段（episodes）只存本机侧车，不进 Git；
- vault 文件变化后自动按签名重建；数据库缺失或损坏时先隔离再重建，
  重建也失败时查询回退到 M9 的扫描 + BM25 统一索引。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

from server.recall.bm25 import BM25Index
from server.vault import memory
from server.vault.asset_meta import meta_fields, split_frontmatter, string_list
from server.vault.manifest import scan_local

GRAPH_DB_RELPATH = ".harness-cache/memory.sqlite3"
SCHEMA_VERSION = 1

ASSET_KINDS = ("rule", "gotcha", "scenario", "memory")
SENSITIVE_KINDS = ASSET_KINDS + ("concept",)
SYNTHETIC_NODE_KINDS = ("project", "tag", "reference", "doc")
DETERMINISTIC_NODE_KINDS = ASSET_KINDS + SYNTHETIC_NODE_KINDS

# 项目文档入图的固定文件（只收这些，防止图谱无限膨胀；正文截断后入库）
PROJECT_DOC_FILES = ("overview", "progress", "plan", "decisions", "todo")
PROJECT_DOC_BODY_MAX = 2000

OBSERVATION_TTL_DAYS = 14
_OBS_STATUSES = (
    "pending",
    "needs_review",
    "consolidated",
    "discarded",
    "expired",
)
_REL_RE = re.compile(r"[^A-Za-z0-9_\-\u4e00-\u9fff]+")
_SUMMARY_MAX = 120


class GraphError(RuntimeError):
    """记忆图谱操作失败（数据库不可用或输入不合法）。"""


# ---------------------------------------------------------------------------
# 数据库基础
# ---------------------------------------------------------------------------


def graph_db_path(root: Path | str, db_path: Path | str | None = None) -> Path:
    """返回侧车数据库路径；允许显式覆盖，便于测试或隔离环境。"""
    if db_path:
        return Path(db_path)
    override = os.environ.get("HARNESS_MEMORY_DB", "").strip()
    if override:
        return Path(override).expanduser()
    return Path(root) / GRAPH_DB_RELPATH


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS nodes (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    asset_id TEXT NOT NULL DEFAULT '',
    project TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'confirmed',
    confidence REAL,
    scope TEXT NOT NULL DEFAULT '[]',
    valid_from TEXT NOT NULL DEFAULT '',
    valid_to TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    aliases TEXT NOT NULL DEFAULT '[]',
    related TEXT NOT NULL DEFAULT '[]',
    evidence TEXT NOT NULL DEFAULT '[]',
    supersedes TEXT NOT NULL DEFAULT '[]',
    rel_path TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    extra TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    src TEXT NOT NULL,
    rel TEXT NOT NULL,
    dst TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 1.0,
    source TEXT NOT NULL DEFAULT 'deterministic',
    evidence TEXT NOT NULL DEFAULT '[]',
    valid_from TEXT NOT NULL DEFAULT '',
    valid_to TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    UNIQUE(src, rel, dst, source)
);
CREATE TABLE IF NOT EXISTS episodes (
    id TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    occurred_at TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    meta TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS observations (
    id TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'preference',
    scope TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT 'model',
    evidence TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL DEFAULT '',
    occurred_at TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    consumed_at TEXT NOT NULL DEFAULT '',
    result_ids TEXT NOT NULL DEFAULT '[]',
    meta TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_nodes_kind ON nodes(kind);
CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst);
CREATE INDEX IF NOT EXISTS idx_obs_status ON observations(status);
"""


def _connect(db_file: Path) -> sqlite3.Connection:
    db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_file), timeout=10)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(_SCHEMA_SQL)
    except Exception:
        conn.close()
        raise
    return conn


@contextmanager
def _connection(
    root: Path | str, db_path: Path | str | None = None
) -> Iterator[sqlite3.Connection]:
    db_file = graph_db_path(root, db_path)
    conn = _connect(db_file)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _quarantine_db(db_file: Path) -> Path | None:
    """把损坏的数据库文件改名留档；返回新路径（不存在则 None）。"""
    if not db_file.exists():
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = db_file.with_name(f"{db_file.name}.corrupt-{stamp}")
    counter = 1
    while target.exists():
        target = db_file.with_name(f"{db_file.name}.corrupt-{stamp}-{counter}")
        counter += 1
    try:
        db_file.replace(target)
    except OSError:
        return None
    for suffix in ("-wal", "-shm", ".tmp"):
        side = db_file.with_name(db_file.name + suffix)
        if side.exists():
            try:
                side.unlink()
            except OSError:
                pass
    return target


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _loads_list(raw: Any) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(item) for item in raw]
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError):
        return []
    if isinstance(parsed, list):
        return [str(item) for item in parsed]
    return []


def _loads_dict(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _get_meta(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row else ""


def _set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


# ---------------------------------------------------------------------------
# 重建：vault -> nodes / deterministic edges
# ---------------------------------------------------------------------------


def _vault_assets(root: Path) -> dict[str, Any]:
    return scan_local(root)


def _vault_signature(root: Path) -> str:
    assets = _vault_assets(root)
    parts = [f"{key}:{asset.content_hash}" for key, asset in sorted(assets.items())]
    return hashlib.sha1("\n".join(parts).encode("utf-8")).hexdigest()


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _summary_of(body: str) -> str:
    for line in (body or "").splitlines():
        cleaned = " ".join(line.split())
        if cleaned and not cleaned.startswith("#"):
            return cleaned[:_SUMMARY_MAX]
    return ""


def _node_payload(row: sqlite3.Row | dict[str, Any], *, include_body: bool = False) -> dict[str, Any]:
    data = dict(row)
    category = str(data.get("category") or "")
    kind = str(data.get("kind") or "")
    payload: dict[str, Any] = {
        "id": str(data.get("id") or ""),
        "kind": kind,
        "asset_id": str(data.get("asset_id") or ""),
        "project": str(data.get("project") or ""),
        "title": str(data.get("title") or ""),
        "summary": str(data.get("summary") or ""),
        "category": category,
        "category_label": (
            memory.CATEGORY_LABELS.get(category.lower(), category)
            if category
            else ""
        ),
        "status": str(data.get("status") or "confirmed"),
        "status_label": memory.STATUS_LABELS.get(
            str(data.get("status") or "confirmed"), str(data.get("status") or "")
        ),
        "confidence": data.get("confidence"),
        "scope": _loads_list(data.get("scope")),
        "valid_from": str(data.get("valid_from") or ""),
        "valid_to": str(data.get("valid_to") or ""),
        "tags": _loads_list(data.get("tags")),
        "aliases": _loads_list(data.get("aliases")),
        "related": _loads_list(data.get("related")),
        "evidence": _loads_list(data.get("evidence")),
        "supersedes": _loads_list(data.get("supersedes")),
        "rel_path": str(data.get("rel_path") or ""),
        "updated_at": str(data.get("updated_at") or ""),
        "source": str(data.get("source") or ""),
    }
    if include_body:
        payload["body"] = str(data.get("body") or "")
    return payload


def _insert_node(
    conn: sqlite3.Connection,
    *,
    node_id: str,
    kind: str,
    asset_id: str = "",
    project: str = "",
    title: str = "",
    summary: str = "",
    body: str = "",
    category: str = "",
    status: str = "confirmed",
    confidence: float | None = None,
    scope: Sequence[str] = (),
    valid_from: str = "",
    valid_to: str = "",
    tags: Sequence[str] = (),
    aliases: Sequence[str] = (),
    related: Sequence[str] = (),
    evidence: Sequence[str] = (),
    supersedes: Sequence[str] = (),
    rel_path: str = "",
    updated_at: str = "",
    source: str = "",
    extra: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        """
        INSERT OR REPLACE INTO nodes(
            id, kind, asset_id, project, title, summary, body, category, status,
            confidence, scope, valid_from, valid_to, tags, aliases, related,
            evidence, supersedes, rel_path, updated_at, source, extra
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            node_id,
            kind,
            asset_id,
            project,
            title,
            summary,
            body,
            category,
            status,
            confidence,
            _dumps(list(scope)),
            valid_from,
            valid_to,
            _dumps(list(tags)),
            _dumps(list(aliases)),
            _dumps(list(related)),
            _dumps(list(evidence)),
            _dumps(list(supersedes)),
            rel_path,
            updated_at,
            source,
            _dumps(extra or {}),
        ),
    )


def _upsert_edge(
    conn: sqlite3.Connection,
    src: str,
    rel: str,
    dst: str,
    *,
    confidence: float = 1.0,
    source: str = "deterministic",
    evidence: Sequence[str] = (),
    valid_from: str = "",
    valid_to: str = "",
    created_at: str = "",
) -> None:
    clean_rel = _REL_RE.sub("_", (rel or "").strip()).strip("_") or "related_to"
    existing = conn.execute(
        "SELECT * FROM edges WHERE src = ? AND rel = ? AND dst = ? AND source = ?",
        (src, clean_rel, dst, source),
    ).fetchone()
    stamp = created_at or datetime.now().isoformat(timespec="seconds")
    if existing:
        old_evidence = _loads_list(existing["evidence"])
        merged = list(old_evidence)
        for item in string_list(list(evidence)):
            if item not in merged:
                merged.append(item)
        old_conf = float(existing["confidence"] or 0.0)
        new_conf = max(old_conf, float(confidence or 0.0))
        conn.execute(
            "UPDATE edges SET confidence = ?, evidence = ?, valid_from = ?, valid_to = ? WHERE id = ?",
            (
                new_conf,
                _dumps(merged),
                valid_from or str(existing["valid_from"] or ""),
                valid_to or str(existing["valid_to"] or ""),
                existing["id"],
            ),
        )
        return
    conn.execute(
        """
        INSERT INTO edges(src, rel, dst, confidence, source, evidence, valid_from, valid_to, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            src,
            clean_rel,
            dst,
            max(0.0, min(1.0, float(confidence or 0.0))),
            source,
            _dumps(string_list(list(evidence))),
            valid_from,
            valid_to,
            stamp,
        ),
    )


def _edge_payload(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    return {
        "id": data.get("id"),
        "src": str(data.get("src") or ""),
        "rel": str(data.get("rel") or ""),
        "dst": str(data.get("dst") or ""),
        "confidence": data.get("confidence"),
        "source": str(data.get("source") or ""),
        "evidence": _loads_list(data.get("evidence")),
        "valid_from": str(data.get("valid_from") or ""),
        "valid_to": str(data.get("valid_to") or ""),
        "created_at": str(data.get("created_at") or ""),
    }


def _resolve_ref(ref: str, project: str, asset_keys: Iterable[str]) -> str | None:
    keys = set(asset_keys)
    clean = (ref or "").strip()
    if not clean:
        return None
    if project:
        qualified = f"{project}/{clean}"
        if qualified in keys:
            return qualified
    if clean in keys:
        return clean
    short = clean.split("/")[-1]
    matches = [key for key in keys if key.split("/")[-1] == short]
    if project:
        same_project = [key for key in matches if key.startswith(f"{project}/")]
        if len(same_project) == 1:
            return same_project[0]
    if len(matches) == 1:
        return matches[0]
    return None


def _project_dirs(root: Path) -> list[str]:
    projects_dir = root / "projects"
    if not projects_dir.is_dir():
        return []
    return sorted(p.name for p in projects_dir.iterdir() if p.is_dir())


def rebuild_index(
    root: Path | str,
    *,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """从 vault 全量重建确定性图谱，保留概念节点与推断边。"""
    base = Path(root)
    db_file = graph_db_path(base, db_path)
    try:
        conn = _connect(db_file)
    except sqlite3.DatabaseError:
        _quarantine_db(db_file)
        conn = _connect(db_file)

    try:
        preserved_nodes = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM nodes WHERE kind NOT IN ({})".format(
                    ",".join("?" for _ in DETERMINISTIC_NODE_KINDS)
                ),
                DETERMINISTIC_NODE_KINDS,
            ).fetchall()
        ]
        preserved_edges = [
            _edge_payload(row)
            for row in conn.execute(
                "SELECT * FROM edges WHERE source != 'deterministic'"
            ).fetchall()
        ]

        assets = _vault_assets(base)
        asset_keys = set(assets)
        projects = set(_project_dirs(base))
        tags: set[str] = set()
        built_nodes: list[dict[str, Any]] = []
        built_edges: list[tuple[str, str, str, float, list[str]]] = []
        references: set[str] = set()

        for key in sorted(assets):
            asset = assets[key]
            text = _read_text(asset.path)
            fields = meta_fields(text)
            raw_meta, body = split_frontmatter(text)
            title = fields["title"] or asset.asset_id
            summary = _summary_of(body)
            if asset.project:
                projects.add(asset.project)
            for tag in fields["tags"]:
                tags.add(tag)
            built_nodes.append(
                {
                    "node_id": key,
                    "kind": asset.kind,
                    "asset_id": asset.asset_id,
                    "project": asset.project,
                    "title": title,
                    "summary": summary,
                    "body": body.strip(),
                    "category": fields["category"],
                    "status": fields["status"] or "confirmed",
                    "confidence": fields["confidence"],
                    "scope": fields["scope"],
                    "valid_from": fields["valid_from"],
                    "valid_to": fields["valid_to"],
                    "tags": fields["tags"],
                    "aliases": fields["aliases"],
                    "related": fields["related"],
                    "evidence": fields["evidence"],
                    "supersedes": fields["supersedes"],
                    "rel_path": asset.rel_path,
                    "updated_at": str(raw_meta.get("updated_at") or ""),
                    "source": str(raw_meta.get("source") or ""),
                    "extra": {
                        k: v
                        for k, v in raw_meta.items()
                        if k
                        not in {
                            "title",
                            "category",
                            "tags",
                            "aliases",
                            "related",
                            "status",
                            "confidence",
                            "scope",
                            "valid_from",
                            "valid_to",
                            "evidence",
                            "supersedes",
                        }
                    },
                }
            )
            if asset.project:
                built_edges.append((key, "applies_to", f"project:{asset.project}", 1.0, []))
            for scope_item in fields["scope"]:
                scope_text = str(scope_item or "").strip()
                if scope_text.startswith("project:"):
                    scope_project = scope_text.split(":", 1)[1].strip()
                    if scope_project in projects:
                        built_edges.append(
                            (key, "applies_to", f"project:{scope_project}", 1.0, [])
                        )
            for tag in fields["tags"]:
                built_edges.append((key, "tagged_with", f"tag:{tag}", 1.0, []))
            for ref in fields["related"]:
                target = _resolve_ref(ref, asset.project, asset_keys)
                if target is None:
                    target = f"ref:{ref}"
                    references.add(ref)
                built_edges.append((key, "related_to", target, 1.0, []))
            for ref in fields["supersedes"]:
                target = _resolve_ref(ref, asset.project, asset_keys)
                if target is None:
                    target = f"ref:{ref}"
                    references.add(ref)
                built_edges.append((key, "supersedes", target, 1.0, []))

        with conn:
            conn.execute("DELETE FROM edges WHERE source = 'deterministic'")
            conn.execute(
                "DELETE FROM nodes WHERE kind IN ({})".format(
                    ",".join("?" for _ in DETERMINISTIC_NODE_KINDS)
                ),
                DETERMINISTIC_NODE_KINDS,
            )
            for node in built_nodes:
                _insert_node(conn, **node)
            for name in sorted(projects):
                project_dir = base / "projects" / name
                overview_text = _read_text(project_dir / "docs" / "overview.md")
                overview_summary = _summary_of(overview_text) or f"项目 {name}"
                _insert_node(
                    conn,
                    node_id=f"project:{name}",
                    kind="project",
                    project=name,
                    title=name,
                    summary=overview_summary[:200],
                    body=overview_text.strip()[:PROJECT_DOC_BODY_MAX],
                    rel_path=f"projects/{name}/docs/overview.md",
                    source="deterministic",
                )
                for doc_name in PROJECT_DOC_FILES:
                    doc_path = project_dir / "docs" / f"{doc_name}.md"
                    doc_text = _read_text(doc_path)
                    if not doc_text.strip():
                        continue
                    doc_id = f"doc:{name}:{doc_name}"
                    _insert_node(
                        conn,
                        node_id=doc_id,
                        kind="doc",
                        project=name,
                        title=f"{name}/{doc_name}",
                        summary=_summary_of(doc_text),
                        body=doc_text.strip()[:PROJECT_DOC_BODY_MAX],
                        rel_path=f"projects/{name}/docs/{doc_name}.md",
                        source="deterministic",
                    )
                    _upsert_edge(
                        conn, doc_id, "documents", f"project:{name}",
                        confidence=1.0, source="deterministic", evidence=[],
                    )
            for tag in sorted(tags):
                _insert_node(
                    conn,
                    node_id=f"tag:{tag}",
                    kind="tag",
                    title=tag,
                    summary=f"标签 {tag}",
                    source="deterministic",
                )
            for ref in sorted(references):
                _insert_node(
                    conn,
                    node_id=f"ref:{ref}",
                    kind="reference",
                    title=ref,
                    summary=f"未解析引用 {ref}",
                    source="deterministic",
                )
            for node in preserved_nodes:
                _insert_node(
                    conn,
                    node_id=node["id"],
                    kind=node["kind"],
                    asset_id=node["asset_id"],
                    project=node["project"],
                    title=node["title"],
                    summary=node["summary"],
                    body=node["body"],
                    category=node["category"],
                    status=node["status"],
                    confidence=node["confidence"],
                    scope=_loads_list(node["scope"]),
                    valid_from=node["valid_from"],
                    valid_to=node["valid_to"],
                    tags=_loads_list(node["tags"]),
                    aliases=_loads_list(node["aliases"]),
                    related=_loads_list(node["related"]),
                    evidence=_loads_list(node["evidence"]),
                    supersedes=_loads_list(node["supersedes"]),
                    rel_path=node["rel_path"],
                    updated_at=node["updated_at"],
                    source=node["source"],
                    extra=_loads_dict(node["extra"]),
                )
            for src, rel, dst, confidence, evidence in built_edges:
                _upsert_edge(
                    conn,
                    src,
                    rel,
                    dst,
                    confidence=confidence,
                    source="deterministic",
                    evidence=evidence,
                )
            existing_ids = {
                str(row["id"]) for row in conn.execute("SELECT id FROM nodes").fetchall()
            }
            for edge in preserved_edges:
                if edge["src"] in existing_ids and edge["dst"] in existing_ids:
                    _upsert_edge(
                        conn,
                        edge["src"],
                        edge["rel"],
                        edge["dst"],
                        confidence=float(edge["confidence"] or 0.0),
                        source=edge["source"],
                        evidence=edge["evidence"],
                        valid_from=edge["valid_from"],
                        valid_to=edge["valid_to"],
                        created_at=edge["created_at"],
                    )
            signature = _vault_signature(base)
            _set_meta(conn, "schema_version", str(SCHEMA_VERSION))
            _set_meta(conn, "vault_signature", signature)
            _set_meta(conn, "built_at", datetime.now().isoformat(timespec="seconds"))

            node_counts = {
                str(row["kind"]): int(row["cnt"])
                for row in conn.execute(
                    "SELECT kind, COUNT(*) AS cnt FROM nodes GROUP BY kind"
                ).fetchall()
            }
            edge_counts = {
                str(row["rel"]): int(row["cnt"])
                for row in conn.execute(
                    "SELECT rel, COUNT(*) AS cnt FROM edges GROUP BY rel"
                ).fetchall()
            }
            return {
                "rebuilt": True,
                "db_path": str(db_file),
                "signature": signature,
                "assets_scanned": len(assets),
                "nodes": sum(node_counts.values()),
                "edges": sum(edge_counts.values()),
                "nodes_by_kind": node_counts,
                "edges_by_rel": edge_counts,
                "preserved_concepts": len(preserved_nodes),
                "preserved_inferred_edges": len(preserved_edges),
                "built_at": _get_meta(conn, "built_at"),
            }
    except sqlite3.DatabaseError:
        conn.close()
        _quarantine_db(db_file)
        raise GraphError("记忆图谱数据库损坏，已隔离，请重试重建")
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def ensure_index(
    root: Path | str,
    *,
    db_path: Path | str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """确保侧车库存在且与 vault 同步；过期或损坏时自动重建。"""
    base = Path(root)
    db_file = graph_db_path(base, db_path)
    if force or not db_file.is_file():
        return rebuild_index(base, db_path=db_file)
    try:
        signature = _vault_signature(base)
        conn = _connect(db_file)
        try:
            stored_sig = _get_meta(conn, "vault_signature")
            stored_version = _get_meta(conn, "schema_version")
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        _quarantine_db(db_file)
        return rebuild_index(base, db_path=db_file)
    if stored_sig != signature or stored_version != str(SCHEMA_VERSION):
        return rebuild_index(base, db_path=db_file)
    return {"rebuilt": False, "db_path": str(db_file), "signature": signature}


# ---------------------------------------------------------------------------
# 观察 / 证据片段（短期记忆）
# ---------------------------------------------------------------------------


def _obs_payload(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    return {
        "id": str(data.get("id") or ""),
        "text": str(data.get("text") or ""),
        "category": str(data.get("category") or "preference"),
        "category_label": memory.CATEGORY_LABELS.get(
            str(data.get("category") or ""), str(data.get("category") or "")
        ),
        "scope": _loads_list(data.get("scope")),
        "source": str(data.get("source") or ""),
        "evidence": _loads_list(data.get("evidence")),
        "created_at": str(data.get("created_at") or ""),
        "occurred_at": str(data.get("occurred_at") or ""),
        "expires_at": str(data.get("expires_at") or ""),
        "status": str(data.get("status") or "pending"),
        "consumed_at": str(data.get("consumed_at") or ""),
        "result_ids": _loads_list(data.get("result_ids")),
        "meta": _loads_dict(data.get("meta")),
    }


def _episode_payload(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    return {
        "id": str(data.get("id") or ""),
        "text": str(data.get("text") or ""),
        "source": str(data.get("source") or ""),
        "occurred_at": str(data.get("occurred_at") or ""),
        "expires_at": str(data.get("expires_at") or ""),
        "tags": _loads_list(data.get("tags")),
        "meta": _loads_dict(data.get("meta")),
    }


def _parse_dt(value: str | None) -> datetime:
    if value:
        try:
            return datetime.fromisoformat(str(value))
        except ValueError:
            pass
    return datetime.now()


def add_observation(
    root: Path | str,
    text: str,
    *,
    category: str = memory.CATEGORY_PREFERENCE,
    scope: Sequence[str] = (),
    source: str = "model",
    evidence: Sequence[str] = (),
    occurred_at: str = "",
    expires_at: str = "",
    meta: dict[str, Any] | None = None,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """写入一条短期观察（只进本机侧车，不写 Git）。"""
    cleaned = (text or "").strip()
    if not cleaned:
        raise GraphError("观察内容不能为空")
    try:
        normalized_category = memory.normalize_category(category)
    except memory.MemoryError as exc:
        raise GraphError(str(exc)) from exc
    when = _parse_dt(occurred_at)
    occurred = when.isoformat(timespec="seconds")
    expires = expires_at or (when + timedelta(days=OBSERVATION_TTL_DAYS)).isoformat(
        timespec="seconds"
    )
    obs_id = f"OBS-{when.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    created = datetime.now().isoformat(timespec="seconds")
    with _connection(root, db_path) as conn:
        conn.execute(
            """
            INSERT INTO observations(
                id, text, category, scope, source, evidence, created_at,
                occurred_at, expires_at, status, consumed_at, result_ids, meta
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', '', '[]', ?)
            """,
            (
                obs_id,
                cleaned,
                normalized_category,
                _dumps(string_list(list(scope))),
                source or "model",
                _dumps(string_list(list(evidence))),
                created,
                occurred,
                expires,
                _dumps(meta or {}),
            ),
        )
        row = conn.execute("SELECT * FROM observations WHERE id = ?", (obs_id,)).fetchone()
        return _obs_payload(row)


def list_observations(
    root: Path | str,
    *,
    status: str = "pending",
    include_expired: bool = False,
    limit: int = 200,
    now: str = "",
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    """列出观察；默认只看未过期的 pending 项。"""
    db_file = graph_db_path(root, db_path)
    if not db_file.is_file():
        return []
    try:
        with _connection(root, db_path) as conn:
            rows = conn.execute("SELECT * FROM observations").fetchall()
    except sqlite3.DatabaseError:
        return []
    current = _parse_dt(now or datetime.now().isoformat(timespec="seconds"))
    wanted_status = (status or "").strip().lower()
    items: list[dict[str, Any]] = []
    for row in rows:
        payload = _obs_payload(row)
        if wanted_status and payload["status"] != wanted_status:
            continue
        if not include_expired and payload["expires_at"]:
            try:
                expires = datetime.fromisoformat(payload["expires_at"])
                if expires < current:
                    continue
            except ValueError:
                pass
        items.append(payload)
    items.sort(key=lambda item: (item["occurred_at"], item["id"]))
    return items[-max(int(limit), 0):] if limit else items


def consume_observation(
    root: Path | str,
    obs_id: str,
    *,
    status: str = "consolidated",
    result_ids: Sequence[str] = (),
    consumed_at: str = "",
    db_path: Path | str | None = None,
) -> dict[str, Any] | None:
    """更新观察状态；不存在返回 None。"""
    normalized = (status or "").strip().lower()
    if normalized not in _OBS_STATUSES:
        raise GraphError(f"未知观察状态：{status!r}")
    with _connection(root, db_path) as conn:
        row = conn.execute("SELECT * FROM observations WHERE id = ?", (obs_id,)).fetchone()
        if row is None:
            return None
        conn.execute(
            "UPDATE observations SET status = ?, result_ids = ?, consumed_at = ? WHERE id = ?",
            (
                normalized,
                _dumps(string_list(list(result_ids))),
                consumed_at or datetime.now().isoformat(timespec="seconds"),
                obs_id,
            ),
        )
        updated = conn.execute(
            "SELECT * FROM observations WHERE id = ?", (obs_id,)
        ).fetchone()
        return _obs_payload(updated)


def add_episode(
    root: Path | str,
    text: str,
    *,
    source: str = "",
    occurred_at: str = "",
    expires_at: str = "",
    tags: Sequence[str] = (),
    meta: dict[str, Any] | None = None,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """写入一条证据片段（episode），供 memory_search / timeline 引用。"""
    cleaned = (text or "").strip()
    if not cleaned:
        raise GraphError("证据内容不能为空")
    when = _parse_dt(occurred_at)
    episode_id = f"EP-{when.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    with _connection(root, db_path) as conn:
        conn.execute(
            """
            INSERT INTO episodes(id, text, source, occurred_at, expires_at, tags, meta)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                episode_id,
                cleaned,
                source or "",
                when.isoformat(timespec="seconds"),
                expires_at,
                _dumps(string_list(list(tags))),
                _dumps(meta or {}),
            ),
        )
        row = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
        return _episode_payload(row)


def list_episodes(
    root: Path | str,
    *,
    include_expired: bool = False,
    limit: int = 100,
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    db_file = graph_db_path(root, db_path)
    if not db_file.is_file():
        return []
    try:
        with _connection(root, db_path) as conn:
            rows = conn.execute("SELECT * FROM episodes ORDER BY occurred_at DESC").fetchall()
    except sqlite3.DatabaseError:
        return []
    now = datetime.now()
    result = []
    for row in rows:
        item = _episode_payload(row)
        if not include_expired and item["expires_at"]:
            try:
                if datetime.fromisoformat(item["expires_at"]) < now:
                    continue
            except ValueError:
                pass
        result.append(item)
        if limit and len(result) >= limit:
            break
    return result


# ---------------------------------------------------------------------------
# 概念节点与推断边
# ---------------------------------------------------------------------------


def _find_node_by_name(conn: sqlite3.Connection, name: str) -> str | None:
    clean = (name or "").strip()
    if not clean:
        return None
    row = conn.execute("SELECT id FROM nodes WHERE id = ?", (clean,)).fetchone()
    if row:
        return str(row["id"])
    lowered = clean.casefold()
    rows = conn.execute(
        "SELECT id, kind, asset_id, title, aliases FROM nodes WHERE kind NOT IN ('tag', 'reference')"
    ).fetchall()
    for row in rows:
        identifiers = [str(row["id"]), str(row["asset_id"]), str(row["title"])]
        identifiers.extend(_loads_list(row["aliases"]))
        if any(item and item.casefold() == lowered for item in identifiers):
            return str(row["id"])
    return None


def upsert_concept_node(
    root: Path | str,
    name: str,
    *,
    kind: str = "concept",
    summary: str = "",
    aliases: Sequence[str] = (),
    confidence: float | None = None,
    evidence: Sequence[str] = (),
    db_path: Path | str | None = None,
) -> str:
    """按名称找到已有节点，没有则创建概念节点；返回节点 ID。"""
    clean = (name or "").strip()
    if not clean:
        raise GraphError("概念名称不能为空")
    ensure_index(root, db_path=db_path)
    with _connection(root, db_path) as conn:
        existing_id = _find_node_by_name(conn, clean)
        if existing_id:
            row = conn.execute("SELECT * FROM nodes WHERE id = ?", (existing_id,)).fetchone()
            if row is not None and row["kind"] not in DETERMINISTIC_NODE_KINDS:
                merged_aliases = _loads_list(row["aliases"])
                for alias in string_list(list(aliases)):
                    if alias not in merged_aliases:
                        merged_aliases.append(alias)
                merged_evidence = _loads_list(row["evidence"])
                for item in string_list(list(evidence)):
                    if item not in merged_evidence:
                        merged_evidence.append(item)
                old_conf = row["confidence"]
                new_conf = old_conf
                if confidence is not None:
                    new_conf = max(float(old_conf or 0.0), float(confidence))
                conn.execute(
                    """
                    UPDATE nodes SET summary = ?, aliases = ?, evidence = ?,
                        confidence = ?, status = 'inferred' WHERE id = ?
                    """,
                    (
                        summary or row["summary"],
                        _dumps(merged_aliases),
                        _dumps(merged_evidence),
                        new_conf,
                        existing_id,
                    ),
                )
            return existing_id
        node_id = f"concept:{clean}"
        suffix = 1
        while conn.execute("SELECT 1 FROM nodes WHERE id = ?", (node_id,)).fetchone():
            suffix += 1
            node_id = f"concept:{clean}#{suffix}"
        _insert_node(
            conn,
            node_id=node_id,
            kind="concept",
            title=clean,
            summary=summary,
            status="inferred",
            confidence=confidence,
            aliases=string_list(list(aliases)),
            evidence=string_list(list(evidence)),
            source="inferred",
            extra={"concept_kind": kind},
        )
        return node_id


def resolve_or_create_entity(
    root: Path | str,
    name: str,
    *,
    summary: str = "",
    aliases: Sequence[str] = (),
    confidence: float | None = None,
    evidence: Sequence[str] = (),
    db_path: Path | str | None = None,
) -> str:
    """将模型给出的实体名解析到已有资产/项目，找不到则建概念节点。"""
    return upsert_concept_node(
        root,
        name,
        summary=summary,
        aliases=aliases,
        confidence=confidence,
        evidence=evidence,
        db_path=db_path,
    )


def add_inferred_edge(
    root: Path | str,
    src: str,
    rel: str,
    dst: str,
    *,
    confidence: float = 0.7,
    evidence: Sequence[str] = (),
    valid_from: str = "",
    valid_to: str = "",
    db_path: Path | str | None = None,
    create_missing: bool = False,
) -> dict[str, Any]:
    """写入一条推断关系边；两端必须是已有节点（或允许按名称创建概念）。"""
    if not src or not dst:
        raise GraphError("关系边必须同时给出源节点与目标节点")
    ensure_index(root, db_path=db_path)
    with _connection(root, db_path) as conn:
        src_id = _find_node_by_name(conn, src)
        dst_id = _find_node_by_name(conn, dst)
    if src_id is None:
        if not create_missing:
            raise GraphError(f"关系源节点不存在：{src}")
        src_id = upsert_concept_node(
            root, src, evidence=evidence, db_path=db_path
        )
    if dst_id is None:
        if not create_missing:
            raise GraphError(f"关系目标节点不存在：{dst}")
        dst_id = upsert_concept_node(
            root, dst, evidence=evidence, db_path=db_path
        )
    with _connection(root, db_path) as conn:
        _upsert_edge(
            conn,
            src_id,
            rel,
            dst_id,
            confidence=max(0.0, min(1.0, float(confidence or 0.0))),
            source="inferred",
            evidence=evidence,
            valid_from=valid_from,
            valid_to=valid_to,
        )
        row = conn.execute(
            "SELECT * FROM edges WHERE src = ? AND rel = ? AND dst = ? AND source = 'inferred'",
            (src_id, _REL_RE.sub("_", (rel or "").strip()).strip("_") or "related_to", dst_id),
        ).fetchone()
        edge = _edge_payload(row)
        edge["src_id"] = src_id
        edge["dst_id"] = dst_id
        return edge


def graph_nodes(
    root: Path | str,
    *,
    kinds: Sequence[str] | None = None,
    include_inactive: bool = False,
    limit: int = 1000,
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    """列出图谱节点（给夜间整理等调用方用）。"""
    ensure_index(root, db_path=db_path)
    today = date.today().isoformat()
    with _connection(root, db_path) as conn:
        rows = conn.execute("SELECT * FROM nodes ORDER BY kind, id").fetchall()
    allowed = set(kinds) if kinds else None
    items: list[dict[str, Any]] = []
    for row in rows:
        if allowed is not None and row["kind"] not in allowed:
            continue
        if not include_inactive and not _active_node(row, today, False):
            continue
        items.append(_node_payload(row))
        if limit and len(items) >= limit:
            break
    return items


def graph_edges(
    root: Path | str,
    *,
    include_inactive: bool = False,
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    ensure_index(root, db_path=db_path)
    today = date.today().isoformat()
    with _connection(root, db_path) as conn:
        rows = conn.execute("SELECT * FROM edges ORDER BY id").fetchall()
    result = []
    for row in rows:
        edge = _edge_payload(row)
        if not include_inactive:
            if edge["valid_to"] and edge["valid_to"] < today:
                continue
            if edge["valid_from"] and edge["valid_from"] > today:
                continue
        result.append(edge)
    return result


# ---------------------------------------------------------------------------
# 过滤与检索
# ---------------------------------------------------------------------------


def _active_node(row: sqlite3.Row | dict[str, Any], as_of: str, include_inactive: bool) -> bool:
    if include_inactive:
        return True
    status = str(row["status"] or "confirmed")
    if status == "deprecated":
        return False
    valid_to = str(row["valid_to"] or "")
    if valid_to and valid_to < as_of:
        return False
    valid_from = str(row["valid_from"] or "")
    if valid_from and valid_from > as_of:
        return False
    return True


def _edge_active(edge: dict[str, Any], as_of: str, include_inactive: bool) -> bool:
    if include_inactive:
        return True
    if edge.get("valid_to") and str(edge["valid_to"]) < as_of:
        return False
    if edge.get("valid_from") and str(edge["valid_from"]) > as_of:
        return False
    return True


def _normalize_kinds(kinds: str | Sequence[str] | None) -> set[str] | None:
    if kinds is None:
        return None
    if isinstance(kinds, str):
        items = [item.strip() for item in kinds.split(",")]
    else:
        items = [str(item).strip() for item in kinds]
    cleaned = {item for item in items if item}
    return cleaned or None


def _default_kinds(kinds: set[str] | None) -> set[str] | None:
    return kinds if kinds is not None else set(SENSITIVE_KINDS)


def _passes_filters(
    node: dict[str, Any],
    *,
    kinds: set[str] | None,
    project: str,
    scope: str,
    as_of: str,
    include_inactive: bool,
) -> bool:
    if kinds is not None and node["kind"] not in kinds:
        return False
    if project and node["kind"] in ASSET_KINDS and node["project"] not in (project, ""):
        return False
    if project and node["kind"] == "project" and node["project"] != project:
        return False
    if scope:
        wanted = scope.casefold()
        scopes = [item.casefold() for item in node.get("scope") or []]
        if scopes and wanted not in scopes:
            return False
    return _active_node(node, as_of, include_inactive)


def _candidate_visible(root: Path | str, *, status: str, origin_device: str) -> bool:
    from server.vault import rule_events

    return rule_events.candidate_visible_locally(
        status,
        origin_device,
        device_id=rule_events.read_device_id_for_vault(root),
    )


def _node_visible_on_device(root: Path | str, node: dict[str, Any]) -> bool:
    """候选节点按 origin_device 做跨端过滤；旧的无来源候选保持可见。"""
    if str(node.get("status") or "") != "candidate":
        return True
    rel_path = str(node.get("rel_path") or "")
    if not rel_path:
        return True
    try:
        text = (Path(root) / rel_path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return True
    raw_meta, _body = split_frontmatter(text)
    origin = str(raw_meta.get("origin_device") or "").strip()
    if not origin:
        return True
    return _candidate_visible(root, status="candidate", origin_device=origin)


def _load_graph(
    conn: sqlite3.Connection,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    nodes = {
        str(row["id"]): _node_payload(row, include_body=True)
        for row in conn.execute("SELECT * FROM nodes").fetchall()
    }
    edges = [
        _edge_payload(row)
        for row in conn.execute("SELECT * FROM edges ORDER BY id").fetchall()
    ]
    return nodes, edges


def _searchable_text(node: dict[str, Any]) -> str:
    return "\n".join(
        [
            str(node.get("id") or ""),
            str(node.get("asset_id") or ""),
            str(node.get("title") or ""),
            " ".join(node.get("aliases") or []),
            " ".join(node.get("tags") or []),
            " ".join(node.get("scope") or []),
            str(node.get("category") or ""),
            str(node.get("summary") or ""),
            str(node.get("body") or "")[:2000],
        ]
    )


def _adjacency(edges: list[dict[str, Any]]) -> dict[str, list[tuple[dict[str, Any], str]]]:
    adj: dict[str, list[tuple[dict[str, Any], str]]] = {}
    for edge in edges:
        adj.setdefault(edge["src"], []).append((edge, "out"))
        adj.setdefault(edge["dst"], []).append((edge, "in"))
    return adj


def _neighbors_brief(
    node_id: str,
    adj: dict[str, list[tuple[dict[str, Any], str]]],
    nodes: dict[str, dict[str, Any]],
    *,
    as_of: str,
    include_inactive: bool,
    limit: int = 8,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for edge, direction in adj.get(node_id, []):
        if not _edge_active(edge, as_of, include_inactive):
            continue
        other_id = edge["dst"] if direction == "out" else edge["src"]
        other = nodes.get(other_id) or {}
        result.append(
            {
                "relation": edge["rel"],
                "direction": direction,
                "node_id": other_id,
                "title": other.get("title") or other_id,
                "kind": other.get("kind") or "",
                "status": other.get("status") or "",
                "confidence": edge["confidence"],
                "source": edge["source"],
                "evidence": edge["evidence"],
            }
        )
        if limit and len(result) >= limit:
            break
    return result


def _edge_with_titles(edge: dict[str, Any], nodes: dict[str, dict[str, Any]]) -> dict[str, Any]:
    result = dict(edge)
    src_node = nodes.get(edge["src"]) or {}
    dst_node = nodes.get(edge["dst"]) or {}
    result["src_title"] = src_node.get("title") or edge["src"]
    result["dst_title"] = dst_node.get("title") or edge["dst"]
    result["src_kind"] = src_node.get("kind") or ""
    result["dst_kind"] = dst_node.get("kind") or ""
    return result


def _fallback_payloads(
    root: Path,
    *,
    kinds: set[str] | None,
    project: str,
    scope: str,
    include_inactive: bool,
) -> list[dict[str, Any]]:
    assets = _vault_assets(root)
    today = date.today().isoformat()
    items: list[dict[str, Any]] = []
    for key, asset in sorted(assets.items()):
        if kinds is not None and asset.kind not in kinds:
            continue
        if project and asset.project not in (project, ""):
            continue
        text = _read_text(asset.path)
        fields = meta_fields(text)
        raw_meta, body = split_frontmatter(text)
        status = fields["status"] or "confirmed"
        if not include_inactive:
            if status == "deprecated":
                continue
            if fields["valid_to"] and fields["valid_to"] < today:
                continue
            if fields["valid_from"] and fields["valid_from"] > today:
                continue
        if scope:
            scopes = [item.casefold() for item in fields["scope"]]
            if scopes and scope.casefold() not in scopes:
                continue
        if status == "candidate":
            origin = str(raw_meta.get("origin_device") or "").strip()
            if origin and not _candidate_visible(root, status=status, origin_device=origin):
                continue
        items.append(
            {
                "id": key,
                "kind": asset.kind,
                "asset_id": asset.asset_id,
                "project": asset.project,
                "title": fields["title"] or asset.asset_id,
                "summary": _summary_of(body),
                "body": body.strip(),
                "category": fields["category"],
                "category_label": memory.CATEGORY_LABELS.get(
                    fields["category"].lower(), fields["category"]
                )
                if fields["category"]
                else "",
                "status": status,
                "status_label": memory.STATUS_LABELS.get(status, status),
                "confidence": fields["confidence"],
                "scope": fields["scope"],
                "valid_from": fields["valid_from"],
                "valid_to": fields["valid_to"],
                "tags": fields["tags"],
                "aliases": fields["aliases"],
                "related": fields["related"],
                "evidence": fields["evidence"],
                "supersedes": fields["supersedes"],
                "rel_path": asset.rel_path,
                "updated_at": str(raw_meta.get("updated_at") or ""),
                "source": str(raw_meta.get("source") or ""),
            }
        )
    return items


def _fallback_search(
    root: Path,
    *,
    query: str,
    kinds: set[str] | None,
    project: str,
    scope: str,
    include_inactive: bool,
    limit: int,
    warning: str,
) -> dict[str, Any]:
    pool = _fallback_payloads(
        root,
        kinds=kinds,
        project=project,
        scope=scope,
        include_inactive=include_inactive,
    )
    scored: dict[str, float] = {}
    if query:
        index = BM25Index()
        for item in pool:
            index.add(item["id"], _searchable_text(item))
        scored = dict(index.score(query))
        if not scored:
            needle = query.casefold()
            for item in pool:
                if needle in _searchable_text(item).casefold():
                    scored[item["id"]] = 1.0
        pool = [item for item in pool if item["id"] in scored]
        pool.sort(key=lambda item: (-scored.get(item["id"], 0.0), item["id"]))
    else:
        pool.sort(key=lambda item: item["id"])
    hits = []
    for item in pool[: max(int(limit), 0)]:
        payload = {key: value for key, value in item.items() if key != "body"}
        payload["score"] = round(scored.get(item["id"], 0.0), 4)
        payload["neighbors"] = []
        hits.append(payload)
    return {
        "backend": "fallback",
        "warning": warning,
        "query": query,
        "count": len(hits),
        "hits": hits,
    }


def _fallback_entity(
    root: Path,
    name: str,
    *,
    as_of: str,
    include_inactive: bool,
    limit: int,
    warning: str,
) -> dict[str, Any]:
    pool = _fallback_payloads(
        root,
        kinds=None,
        project="",
        scope="",
        include_inactive=include_inactive,
    )
    today = as_of or date.today().isoformat()
    needle = name.casefold()
    matches = []
    for item in pool:
        if not _active_node(item, today, include_inactive):
            continue
        names = [str(item.get("asset_id") or ""), str(item.get("title") or "")]
        names.extend(item.get("aliases") or [])
        if any(value and value.casefold() == needle for value in names):
            matches.append(item)
    if not matches:
        for item in pool:
            if not _active_node(item, today, include_inactive):
                continue
            if needle in _searchable_text(item).casefold():
                matches.append(item)
    nodes = [
        {key: value for key, value in item.items() if key != "body"}
        for item in matches[: max(int(limit), 0)]
    ]
    return {
        "backend": "fallback",
        "warning": warning,
        "entity": name,
        "found": bool(nodes),
        "matches": nodes,
        "nodes": nodes,
        "edges": [],
    }


def _backend_warning(exc: Exception) -> str:
    return f"记忆图谱不可用，已回退到扫描 + BM25：{exc}"


def search_memory(
    root: Path | str,
    query: str = "",
    *,
    kinds: str | Sequence[str] | None = None,
    project: str = "",
    entity: str = "",
    scope: str = "",
    as_of: str = "",
    include_inactive: bool = False,
    limit: int = 10,
    depth: int = 1,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """混合检索：当前有效节点 BM25 + 实体匹配 + 1~2 跳关系扩展。"""
    base = Path(root)
    query = (query or "").strip()
    entity = (entity or "").strip()
    as_of = (as_of or "").strip() or date.today().isoformat()
    wanted_kinds = _default_kinds(_normalize_kinds(kinds))
    limit = max(int(limit), 0)

    def run_fallback(exc: Exception) -> dict[str, Any]:
        result = _fallback_search(
            base,
            query=query,
            kinds=wanted_kinds,
            project=project,
            scope=scope,
            include_inactive=include_inactive,
            limit=limit,
            warning=_backend_warning(exc),
        )
        if entity and not query:
            # 实体检索走专门的回退匹配，避免没有 query 时把全部资产当结果
            fallback = _fallback_entity(
                base,
                entity,
                as_of=as_of,
                include_inactive=include_inactive,
                limit=limit,
                warning=_backend_warning(exc),
            )
            return {
                "backend": "fallback",
                "warning": fallback["warning"],
                "query": entity,
                "count": len(fallback["nodes"]),
                "hits": [
                    {**node, "score": 1.0, "neighbors": []}
                    for node in fallback["nodes"]
                ],
            }
        return result

    try:
        ensure_index(base, db_path=db_path)
        with _connection(base, db_path) as conn:
            nodes, edges = _load_graph(conn)
    except (GraphError, sqlite3.DatabaseError, OSError) as exc:
        return run_fallback(exc)

    active_edges = [
        edge for edge in edges if _edge_active(edge, as_of, include_inactive)
    ]
    adj = _adjacency(active_edges)

    pool: dict[str, dict[str, Any]] = {}
    for node_id, node in nodes.items():
        if _passes_filters(
            node,
            kinds=wanted_kinds,
            project=project,
            scope=scope,
            as_of=as_of,
            include_inactive=include_inactive,
        ) and _node_visible_on_device(base, node):
            pool[node_id] = node

    all_active_nodes = {
        node_id: node
        for node_id, node in nodes.items()
        if _active_node(node, as_of, include_inactive)
        and _node_visible_on_device(base, node)
    }

    seed_weights: dict[str, float] = {}
    if entity:
        needle = entity.casefold()
        exact_matches: list[str] = []
        partial_matches: list[str] = []
        for node_id, node in all_active_nodes.items():
            if node["kind"] not in _default_kinds(None):
                continue
            names = [node["id"], node["asset_id"], node["title"], *node["aliases"]]
            cleaned = [str(item).casefold() for item in names if item]
            if any(item == needle for item in cleaned):
                exact_matches.append(node_id)
            elif any(needle in item for item in cleaned):
                partial_matches.append(node_id)
        for node_id in exact_matches:
            seed_weights[node_id] = max(seed_weights.get(node_id, 0.0), 10.0)
        if not exact_matches:
            for node_id in partial_matches:
                seed_weights[node_id] = max(seed_weights.get(node_id, 0.0), 5.0)

    scored: dict[str, float] = {}
    if query and pool:
        index = BM25Index()
        for node_id, node in pool.items():
            index.add(node_id, _searchable_text(node))
        scored = dict(index.score(query))
        if not scored:
            needle = query.casefold()
            for node_id, node in pool.items():
                if needle in _searchable_text(node).casefold():
                    scored[node_id] = 1.0
        for node_id, score in scored.items():
            seed_weights.setdefault(node_id, max(score, 0.5))

    if query or entity:
        if entity and not seed_weights:
            return {
                "backend": "sqlite",
                "query": entity,
                "count": 0,
                "hits": [],
            }
        results = dict(scored)
        results.update(seed_weights)
        # 关系扩展：实体/关键词命中的节点向外扩散，权重按跳数和边置信度衰减
        top_seeds = sorted(
            seed_weights.items(), key=lambda kv: (-kv[1], kv[0])
        )[: max(depth > 0 and 5 or 0, 0)]
        frontier: dict[str, float] = {node_id: weight for node_id, weight in top_seeds}
        visited: set[str] = set(frontier)
        for _hop in range(max(int(depth), 0)):
            next_frontier: dict[str, float] = {}
            for node_id, weight in frontier.items():
                for edge, direction in adj.get(node_id, []):
                    other_id = edge["dst"] if direction == "out" else edge["src"]
                    if other_id not in pool or other_id in visited:
                        continue
                    decay = 0.45 * max(float(edge["confidence"] or 0.0), 0.1)
                    new_weight = weight * decay
                    if new_weight <= 0.01:
                        continue
                    if new_weight > results.get(other_id, 0.0):
                        results[other_id] = new_weight
                    next_frontier[other_id] = max(
                        next_frontier.get(other_id, 0.0), new_weight
                    )
            visited.update(next_frontier)
            frontier = next_frontier
            if not frontier:
                break
        ordered_ids = sorted(
            (node_id for node_id in results if node_id in pool),
            key=lambda node_id: (-results.get(node_id, 0.0), node_id),
        )
    else:
        results = {}
        ordered_ids = sorted(
            pool, key=lambda node_id: (pool[node_id]["kind"], node_id)
        )

    hits: list[dict[str, Any]] = []
    for node_id in ordered_ids[:limit]:
        node = {key: value for key, value in pool[node_id].items() if key != "body"}
        node["score"] = round(float(results.get(node_id, 0.0)), 4)
        node["neighbors"] = _neighbors_brief(
            node_id,
            adj,
            nodes,
            as_of=as_of,
            include_inactive=include_inactive,
        )
        hits.append(node)
    return {"backend": "sqlite", "query": query or entity, "count": len(hits), "hits": hits}


def entity_lookup(
    root: Path | str,
    name: str,
    *,
    as_of: str = "",
    include_inactive: bool = False,
    depth: int = 1,
    limit: int = 20,
    kinds: str | Sequence[str] | None = None,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """查一个实体的节点信息及 N 跳关系网。"""
    base = Path(root)
    clean = (name or "").strip()
    if not clean:
        raise GraphError("实体名称不能为空")
    as_of = (as_of or "").strip() or date.today().isoformat()
    wanted = _normalize_kinds(kinds)
    limit = max(int(limit), 0)

    try:
        ensure_index(base, db_path=db_path)
        with _connection(base, db_path) as conn:
            nodes, edges = _load_graph(conn)
    except (GraphError, sqlite3.DatabaseError, OSError) as exc:
        return _fallback_entity(
            base,
            clean,
            as_of=as_of,
            include_inactive=include_inactive,
            limit=limit,
            warning=_backend_warning(exc),
        )

    needle = clean.casefold()
    exact: list[str] = []
    partial: list[str] = []
    for node_id, node in nodes.items():
        if not _active_node(node, as_of, include_inactive):
            continue
        if wanted is not None and node["kind"] not in wanted:
            continue
        names = [node_id, node["asset_id"], node["title"], *node["aliases"]]
        cleaned = [str(item).casefold() for item in names if item]
        if any(item == needle for item in cleaned):
            exact.append(node_id)
        elif any(needle in item for item in cleaned):
            partial.append(node_id)
    seed_ids = exact or partial
    active_edges = [
        edge for edge in edges if _edge_active(edge, as_of, include_inactive)
    ]
    adj = _adjacency(active_edges)

    visited: set[str] = set(seed_ids)
    frontier: set[str] = set(seed_ids)
    for _hop in range(max(int(depth), 0)):
        next_frontier: set[str] = set()
        for node_id in frontier:
            for edge, direction in adj.get(node_id, []):
                other_id = edge["dst"] if direction == "out" else edge["src"]
                other = nodes.get(other_id)
                if other is None or other_id in visited:
                    continue
                if not _active_node(other, as_of, include_inactive):
                    continue
                if wanted is not None and other["kind"] not in wanted:
                    continue
                next_frontier.add(other_id)
        visited.update(next_frontier)
        frontier = next_frontier
        if not frontier:
            break

    selected_edges = [
        edge
        for edge in active_edges
        if edge["src"] in visited and edge["dst"] in visited
    ]
    match_payloads = [
        {k: v for k, v in nodes[node_id].items() if k != "body"}
        for node_id in (exact or partial)[:limit]
    ]
    node_payloads = []
    for node_id in sorted(visited, key=lambda nid: (nodes[nid]["kind"], nid)):
        if node_id in set(exact or partial):
            continue
        node_payloads.append({k: v for k, v in nodes[node_id].items() if k != "body"})
        if limit and len(node_payloads) >= limit:
            break
    return {
        "backend": "sqlite",
        "entity": clean,
        "found": bool(seed_ids),
        "matches": match_payloads,
        "nodes": match_payloads + node_payloads,
        "edges": [_edge_with_titles(edge, nodes) for edge in selected_edges],
    }


def profile_view(
    root: Path | str,
    topic: str = "",
    *,
    as_of: str = "",
    include_candidate: bool = False,
    limit: int = 30,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """个人画像视图：按主题取相关个人档案，并附带相邻规则 / 概念。"""
    base = Path(root)
    topic = (topic or "").strip()
    as_of = (as_of or "").strip() or date.today().isoformat()
    limit = max(int(limit), 0)
    try:
        ensure_index(base, db_path=db_path)
        with _connection(base, db_path) as conn:
            nodes, edges = _load_graph(conn)
    except (GraphError, sqlite3.DatabaseError, OSError) as exc:
        pool = _fallback_payloads(
            base,
            kinds={"memory"},
            project="",
            scope="",
            include_inactive=False,
        )
        if not include_candidate:
            pool = [item for item in pool if item.get("status") != "candidate"]
        if topic:
            needle = topic.casefold()
            matched = [
                item
                for item in pool
                if needle in _searchable_text(item).casefold()
            ]
        else:
            matched = pool
        counts_by_category: dict[str, int] = {}
        counts_by_status: dict[str, int] = {}
        for item in matched:
            counts_by_category[item["category"] or "uncategorized"] = (
                counts_by_category.get(item["category"] or "uncategorized", 0) + 1
            )
            counts_by_status[item["status"]] = counts_by_status.get(item["status"], 0) + 1
        items = [
            {k: v for k, v in item.items() if k != "body"}
            for item in matched[:limit]
        ]
        return {
            "backend": "fallback",
            "warning": _backend_warning(exc),
            "topic": topic,
            "items": items,
            "related_rules": [],
            "counts": {
                "total": len(matched),
                "by_category": counts_by_category,
                "by_status": counts_by_status,
            },
        }

    active_edges = [edge for edge in edges if _edge_active(edge, as_of, False)]
    adj = _adjacency(active_edges)
    mem_nodes = {
        node_id: node
        for node_id, node in nodes.items()
        if node["kind"] == "memory"
        and _active_node(node, as_of, False)
        and (include_candidate or node["status"] != "candidate")
    }
    if topic:
        needle = topic.casefold()
        exact = [
            node_id
            for node_id, node in mem_nodes.items()
            if any(
                needle == str(value).casefold()
                for value in [node["title"], node["asset_id"], *node["aliases"]]
                if value
            )
        ]
        text_hits: list[str] = []
        index = BM25Index()
        for node_id, node in mem_nodes.items():
            index.add(node_id, _searchable_text(node))
        text_hits = [doc_id for doc_id, _score in index.score(topic)]
        if not exact and not text_hits:
            text_hits = [
                node_id
                for node_id, node in mem_nodes.items()
                if needle in _searchable_text(node).casefold()
            ]
        selected_ids = []
        for node_id in [*exact, *text_hits]:
            if node_id not in selected_ids:
                selected_ids.append(node_id)
    else:
        selected_ids = sorted(mem_nodes)

    items: list[dict[str, Any]] = []
    related_rules: dict[str, dict[str, Any]] = {}
    memory_categories = ("preference", "profile", "context", "term", "entity")
    for node_id in selected_ids[:limit]:
        node = {k: v for k, v in mem_nodes[node_id].items() if k != "body"}
        items.append(node)
    # 相关规则：从命中的个人档案出发，沿关系边找规则 / 踩坑 / 场景（含两跳）
    frontier = set(selected_ids[:limit])
    visited = set(frontier)
    for hop in range(2):
        next_frontier: set[str] = set()
        for node_id in frontier:
            for edge, direction in adj.get(node_id, []):
                other_id = edge["dst"] if direction == "out" else edge["src"]
                if other_id in visited:
                    continue
                other = nodes.get(other_id)
                if other is None or not _active_node(other, as_of, False):
                    continue
                if other["kind"] in ("rule", "gotcha", "scenario"):
                    related_rules[other_id] = {k: v for k, v in other.items() if k != "body"}
                if hop == 0:
                    next_frontier.add(other_id)
        visited.update(next_frontier)
        frontier = next_frontier

    counts_by_category: dict[str, int] = {}
    counts_by_status: dict[str, int] = {}
    for item in items:
        category = item["category"] or "uncategorized"
        counts_by_category[category] = counts_by_category.get(category, 0) + 1
        counts_by_status[item["status"]] = counts_by_status.get(item["status"], 0) + 1
    return {
        "backend": "sqlite",
        "topic": topic,
        "items": items,
        "related_rules": sorted(related_rules.values(), key=lambda item: item["id"]),
        "counts": {
            "total": len(items),
            "by_category": counts_by_category,
            "by_status": counts_by_status,
        },
        "categories": list(memory_categories),
    }


def timeline(
    root: Path | str,
    entity: str,
    *,
    limit: int = 50,
    include_inactive: bool = True,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """按时间线列出某实体的节点、关系与证据观察。"""
    base = Path(root)
    clean = (entity or "").strip()
    if not clean:
        raise GraphError("实体名称不能为空")
    ensure_index(base, db_path=db_path)
    with _connection(base, db_path) as conn:
        nodes, edges = _load_graph(conn)
        obs_rows = conn.execute("SELECT * FROM observations").fetchall()
    needle = clean.casefold()
    seed_ids: set[str] = set()
    for node_id, node in nodes.items():
        names = [node_id, node["asset_id"], node["title"], *node["aliases"]]
        if any(needle == str(item).casefold() for item in names if item):
            seed_ids.add(node_id)
    if not seed_ids:
        for node_id, node in nodes.items():
            if needle in _searchable_text(node).casefold():
                seed_ids.add(node_id)

    events: list[dict[str, Any]] = []
    evidence_ids: set[str] = set()
    for node_id in sorted(seed_ids):
        node = nodes[node_id]
        evidence_ids.update(node.get("evidence") or [])
        events.append(
            {
                "date": node.get("valid_from") or node.get("updated_at") or "",
                "type": "node",
                "id": node_id,
                "title": node["title"],
                "kind": node["kind"],
                "status": node["status"],
                "confidence": node["confidence"],
                "summary": node["summary"],
                "valid_from": node["valid_from"],
                "valid_to": node["valid_to"],
                "rel_path": node["rel_path"],
            }
        )
    for edge in edges:
        if edge["src"] not in seed_ids and edge["dst"] not in seed_ids:
            continue
        if not include_inactive and not _edge_active(edge, date.today().isoformat(), False):
            continue
        events.append(
            {
                "date": edge["valid_from"] or edge["created_at"] or "",
                "type": "edge",
                "id": f"{edge['src']}-{edge['rel']}-{edge['dst']}-{edge['source']}",
                "relation": edge["rel"],
                "src": edge["src"],
                "dst": edge["dst"],
                "src_title": nodes.get(edge["src"], {}).get("title") or edge["src"],
                "dst_title": nodes.get(edge["dst"], {}).get("title") or edge["dst"],
                "confidence": edge["confidence"],
                "source": edge["source"],
                "evidence": edge["evidence"],
            }
        )
    for row in obs_rows:
        obs = _obs_payload(row)
        if obs["id"] in evidence_ids or any(
            needle in (item.casefold()) for item in obs["evidence"]
        ) or needle in obs["text"].casefold():
            events.append(
                {
                    "date": obs["occurred_at"] or obs["created_at"],
                    "type": "observation",
                    "id": obs["id"],
                    "text": obs["text"],
                    "category": obs["category"],
                    "status": obs["status"],
                }
            )
    events.sort(key=lambda item: (item.get("date") or "", item.get("type") or ""), reverse=True)
    if limit:
        events = events[: max(int(limit), 0)]
    return {
        "backend": "sqlite",
        "entity": clean,
        "found": bool(seed_ids),
        "count": len(events),
        "events": events,
    }


def graph_status(
    root: Path | str,
    *,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """返回侧车库状态：是否存在、是否过期、节点/边/观察计数。"""
    base = Path(root)
    db_file = graph_db_path(base, db_path)
    if not db_file.is_file():
        return {
            "exists": False,
            "ok": True,
            "stale": True,
            "db_path": str(db_file),
            "schema_version": SCHEMA_VERSION,
        }
    try:
        conn = _connect(db_file)
        try:
            signature = _vault_signature(base)
            stored = _get_meta(conn, "vault_signature")
            built_at = _get_meta(conn, "built_at")
            version = _get_meta(conn, "schema_version")
            node_counts = {
                str(row["kind"]): int(row["cnt"])
                for row in conn.execute(
                    "SELECT kind, COUNT(*) AS cnt FROM nodes GROUP BY kind"
                ).fetchall()
            }
            edge_counts = {
                str(row["rel"]): int(row["cnt"])
                for row in conn.execute(
                    "SELECT rel, COUNT(*) AS cnt FROM edges GROUP BY rel"
                ).fetchall()
            }
            observation_counts = {
                str(row["status"]): int(row["cnt"])
                for row in conn.execute(
                    "SELECT status, COUNT(*) AS cnt FROM observations GROUP BY status"
                ).fetchall()
            }
            episode_count = int(conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0])
            return {
                "exists": True,
                "ok": True,
                "stale": stored != signature or version != str(SCHEMA_VERSION),
                "db_path": str(db_file),
                "schema_version": SCHEMA_VERSION,
                "built_at": built_at,
                "nodes": sum(node_counts.values()),
                "edges": sum(edge_counts.values()),
                "nodes_by_kind": node_counts,
                "edges_by_rel": edge_counts,
                "observations": observation_counts,
                "episodes": episode_count,
            }
        finally:
            conn.close()
    except sqlite3.DatabaseError as exc:
        return {
            "exists": True,
            "ok": False,
            "stale": True,
            "db_path": str(db_file),
            "schema_version": SCHEMA_VERSION,
            "error": str(exc),
        }


__all__ = [
    "ASSET_KINDS",
    "GRAPH_DB_RELPATH",
    "OBSERVATION_TTL_DAYS",
    "SCHEMA_VERSION",
    "GraphError",
    "add_episode",
    "add_inferred_edge",
    "add_observation",
    "consume_observation",
    "ensure_index",
    "entity_lookup",
    "graph_db_path",
    "graph_edges",
    "graph_nodes",
    "graph_status",
    "list_episodes",
    "list_observations",
    "profile_view",
    "rebuild_index",
    "resolve_or_create_entity",
    "search_memory",
    "timeline",
    "upsert_concept_node",
]