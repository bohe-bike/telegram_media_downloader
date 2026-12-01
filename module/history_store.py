"""SQLite-backed persistent history, analytics, and global deduplication store."""
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = os.path.join("log", "history.db")

_lock = threading.RLock()
_db_path: str = DEFAULT_DB_PATH
_conn: Optional[sqlite3.Connection] = None


def _format_bytes(num_bytes: int) -> str:
    size = float(max(num_bytes or 0, 0))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.2f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{num_bytes} B"


def _resolve_db_path(path: str) -> str:
    target = path or DEFAULT_DB_PATH
    if not os.path.isabs(target):
        target = os.path.join(os.path.abspath("."), target)
    return target


def configure(db_path: str = DEFAULT_DB_PATH) -> None:
    """Bind the store to a specific SQLite database file."""
    global _db_path, _conn
    with _lock:
        resolved = _resolve_db_path(db_path)
        if _conn is not None:
            try:
                _conn.close()
            except Exception:
                pass
            _conn = None
        _db_path = resolved
        _get_conn_locked()


def close() -> None:
    """Close the active SQLite connection (used by tests and clean shutdown)."""
    global _conn
    with _lock:
        if _conn is not None:
            try:
                _conn.close()
            except Exception:
                pass
            _conn = None


def get_db_path() -> str:
    with _lock:
        return _db_path


def _get_conn_locked() -> sqlite3.Connection:
    global _conn
    if _conn is not None:
        return _conn
    resolved = _resolve_db_path(_db_path)
    os.makedirs(os.path.dirname(resolved), exist_ok=True)
    conn = sqlite3.connect(resolved, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS download_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id TEXT NOT NULL,
            chat_title TEXT NOT NULL,
            message_id INTEGER NOT NULL,
            filename TEXT NOT NULL,
            save_path TEXT NOT NULL,
            media_type TEXT NOT NULL DEFAULT '',
            file_size INTEGER NOT NULL DEFAULT 0,
            file_unique_id TEXT NOT NULL DEFAULT '',
            sha256 TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            attempt INTEGER NOT NULL DEFAULT 1,
            retry_count INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_dl_created ON download_history(created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_dl_status ON download_history(status);
        CREATE INDEX IF NOT EXISTS idx_dl_chat ON download_history(chat_id);
        CREATE INDEX IF NOT EXISTS idx_dl_uid ON download_history(file_unique_id);

        CREATE TABLE IF NOT EXISTS media_fingerprints (
            file_unique_id TEXT PRIMARY KEY,
            sha256 TEXT NOT NULL DEFAULT '',
            file_size INTEGER NOT NULL DEFAULT 0,
            filename TEXT NOT NULL,
            save_path TEXT NOT NULL,
            chat_id TEXT NOT NULL,
            chat_title TEXT NOT NULL,
            message_id INTEGER NOT NULL DEFAULT 0,
            first_seen_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_fp_sha256 ON media_fingerprints(sha256);

        CREATE TABLE IF NOT EXISTS organize_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id TEXT NOT NULL DEFAULT '',
            filename TEXT NOT NULL,
            kind TEXT NOT NULL,
            author TEXT NOT NULL DEFAULT '',
            channel_folder TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL,
            target TEXT NOT NULL,
            status TEXT NOT NULL,
            message TEXT NOT NULL DEFAULT '',
            file_size INTEGER NOT NULL DEFAULT 0,
            sha256 TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_org_created ON organize_history(created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_org_sha256 ON organize_history(sha256);
        """
    )
    conn.commit()
    _conn = conn
    return _conn


def find_duplicate_by_unique_id(file_unique_id: str) -> Optional[dict]:
    """Return existing fingerprint metadata if ``file_unique_id`` was already downloaded."""
    uid = (file_unique_id or "").strip()
    if not uid:
        return None
    try:
        with _lock:
            conn = _get_conn_locked()
            row = conn.execute(
                "SELECT * FROM media_fingerprints WHERE file_unique_id = ?",
                (uid,),
            ).fetchone()
            return dict(row) if row else None
    except Exception as exc:
        logger.warning("Failed to query duplicate by file_unique_id: %s", exc)
        return None


def find_duplicate_by_sha256(sha256: str, exclude_path: str = "") -> Optional[dict]:
    """Return existing record if a file with identical SHA-256 already exists in index."""
    digest = (sha256 or "").strip().lower()
    if not digest:
        return None
    norm_exclude = os.path.abspath(exclude_path) if exclude_path else ""
    try:
        with _lock:
            conn = _get_conn_locked()
            rows = conn.execute(
                """
                SELECT filename, save_path, chat_title, first_seen_at AS ts
                FROM media_fingerprints
                WHERE sha256 = ?
                UNION ALL
                SELECT filename, target AS save_path, channel_folder AS chat_title, created_at AS ts
                FROM organize_history
                WHERE sha256 = ? AND status = 'done'
                ORDER BY ts ASC
                """,
                (digest, digest),
            ).fetchall()
            for row in rows:
                item = dict(row)
                candidate = item.get("save_path", "")
                if norm_exclude and candidate and os.path.abspath(candidate) == norm_exclude:
                    continue
                if candidate and os.path.isfile(candidate):
                    return item
            return None
    except Exception as exc:
        logger.warning("Failed to query duplicate by sha256: %s", exc)
        return None


def record_download(
    *,
    chat_id,
    chat_title: str,
    message_id: int,
    filename: str,
    save_path: str = "",
    media_type: str = "",
    file_size: int = 0,
    file_unique_id: str = "",
    sha256: str = "",
    status: str = "success",
    reason: str = "",
    attempt: int = 1,
    retry_count: int = 0,
    created_at: Optional[float] = None,
) -> None:
    """Persist a finished download outcome and update the global fingerprint index."""
    now = created_at if created_at is not None else time.time()
    uid = (file_unique_id or "").strip()
    digest = (sha256 or "").strip().lower()
    size = max(int(file_size or 0), 0)
    clean_name = os.path.basename(filename or save_path or f"message_{message_id}")
    norm_path = (save_path or "").replace("\\", "/")

    try:
        with _lock:
            conn = _get_conn_locked()
            conn.execute(
                """
                INSERT INTO download_history (
                    chat_id, chat_title, message_id, filename, save_path, media_type,
                    file_size, file_unique_id, sha256, status, reason, attempt, retry_count, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(chat_id),
                    str(chat_title or chat_id),
                    int(message_id),
                    clean_name,
                    norm_path,
                    str(media_type or ""),
                    size,
                    uid,
                    digest,
                    str(status or "failed"),
                    str(reason or ""),
                    int(attempt or 1),
                    int(retry_count or 0),
                    now,
                ),
            )
            if status == "success" and uid:
                conn.execute(
                    """
                    INSERT INTO media_fingerprints (
                        file_unique_id, sha256, file_size, filename, save_path,
                        chat_id, chat_title, message_id, first_seen_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(file_unique_id) DO UPDATE SET
                        sha256 = CASE WHEN excluded.sha256 != '' THEN excluded.sha256 ELSE media_fingerprints.sha256 END,
                        save_path = CASE WHEN excluded.save_path != '' THEN excluded.save_path ELSE media_fingerprints.save_path END,
                        file_size = CASE WHEN excluded.file_size > 0 THEN excluded.file_size ELSE media_fingerprints.file_size END
                    """,
                    (
                        uid,
                        digest,
                        size,
                        clean_name,
                        save_path or "",
                        str(chat_id),
                        str(chat_title or chat_id),
                        int(message_id),
                        now,
                    ),
                )
            conn.commit()
    except Exception as exc:
        logger.warning("Failed to persist download history: %s", exc)


def record_organize(
    *,
    batch_id: str = "",
    filename: str,
    kind: str,
    author: str = "",
    channel_folder: str = "",
    source: str,
    target: str,
    status: str,
    message: str = "",
    file_size: int = 0,
    sha256: str = "",
    created_at: Optional[float] = None,
) -> None:
    """Persist an organize execution entry and enrich fingerprint hashes when available."""
    now = created_at if created_at is not None else time.time()
    digest = (sha256 or "").strip().lower()
    size = max(int(file_size or 0), 0)

    try:
        with _lock:
            conn = _get_conn_locked()
            conn.execute(
                """
                INSERT INTO organize_history (
                    batch_id, filename, kind, author, channel_folder,
                    source, target, status, message, file_size, sha256, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(batch_id or ""),
                    str(filename or ""),
                    str(kind or "audio"),
                    str(author or ""),
                    str(channel_folder or ""),
                    str(source or ""),
                    str(target or ""),
                    str(status or "done"),
                    str(message or ""),
                    size,
                    digest,
                    now,
                ),
            )
            if status == "done" and digest:
                # If a fingerprint matches the source path, update its target & hash.
                updated = conn.execute(
                    """
                    UPDATE media_fingerprints
                    SET sha256 = ?, save_path = ?
                    WHERE save_path = ?
                    """,
                    (digest, target, source),
                ).rowcount
                if not updated:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO media_fingerprints (
                            file_unique_id, sha256, file_size, filename, save_path,
                            chat_id, chat_title, message_id, first_seen_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            f"sha256:{digest[:24]}",
                            digest,
                            size,
                            str(filename or ""),
                            str(target or ""),
                            "",
                            str(channel_folder or author or "organized"),
                            0,
                            now,
                        ),
                    )
            conn.commit()
    except Exception as exc:
        logger.warning("Failed to persist organize history: %s", exc)


def query_download_history(
    *,
    limit: int = 100,
    offset: int = 0,
    status: str = "",
    chat: str = "",
    query: str = "",
) -> dict:
    """Query persisted download history with filters and pagination."""
    limit = max(1, min(int(limit or 100), 500))
    offset = max(0, int(offset or 0))
    clauses: List[str] = []
    params: List = []

    if status and status != "all":
        clauses.append("status = ?")
        params.append(status)
    if chat and chat != "all":
        clauses.append("chat_id = ?")
        params.append(str(chat))
    if query and query.strip():
        like = f"%{query.strip()}%"
        clauses.append("(filename LIKE ? OR chat_title LIKE ? OR reason LIKE ?)")
        params.extend([like, like, like])

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with _lock:
        conn = _get_conn_locked()
        total = conn.execute(
            f"SELECT COUNT(*) FROM download_history {where}", params
        ).fetchone()[0]
        rows = conn.execute(
            f"""
            SELECT * FROM download_history
            {where}
            ORDER BY created_at DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            [*params, limit, offset],
        ).fetchall()
        channel_rows = conn.execute(
            """
            SELECT chat_id, MAX(chat_title) AS chat_title
            FROM download_history
            GROUP BY chat_id
            ORDER BY MAX(created_at) DESC
            LIMIT 100
            """
        ).fetchall()

    items = []
    for row in rows:
        item = dict(row)
        item["file_size_fmt"] = _format_bytes(item["file_size"])
        items.append(item)

    channels = [
        {"chat_id": r["chat_id"], "chat_title": r["chat_title"] or r["chat_id"]}
        for r in channel_rows
    ]
    return {"items": items, "total": total, "channels": channels}


def query_organize_history(
    *,
    limit: int = 100,
    offset: int = 0,
    status: str = "",
    query: str = "",
) -> dict:
    """Query persisted organize audit log with filters and pagination."""
    limit = max(1, min(int(limit or 100), 500))
    offset = max(0, int(offset or 0))
    clauses: List[str] = []
    params: List = []

    if status and status != "all":
        clauses.append("status = ?")
        params.append(status)
    if query and query.strip():
        like = f"%{query.strip()}%"
        clauses.append("(filename LIKE ? OR author LIKE ? OR channel_folder LIKE ? OR message LIKE ?)")
        params.extend([like, like, like, like])

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with _lock:
        conn = _get_conn_locked()
        total = conn.execute(
            f"SELECT COUNT(*) FROM organize_history {where}", params
        ).fetchone()[0]
        rows = conn.execute(
            f"""
            SELECT * FROM organize_history
            {where}
            ORDER BY created_at DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            [*params, limit, offset],
        ).fetchall()

    items = []
    for row in rows:
        item = dict(row)
        item["file_size_fmt"] = _format_bytes(item["file_size"])
        items.append(item)
    return {"items": items, "total": total}


def list_fingerprints(*, query: str = "", limit: int = 100) -> dict:
    """List global deduplication fingerprints for inspection and management."""
    limit = max(1, min(int(limit or 100), 500))
    clauses: List[str] = []
    params: List = []
    if query and query.strip():
        like = f"%{query.strip()}%"
        clauses.append("(filename LIKE ? OR chat_title LIKE ? OR file_unique_id LIKE ?)")
        params.extend([like, like, like])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    with _lock:
        conn = _get_conn_locked()
        total = conn.execute(
            f"SELECT COUNT(*) FROM media_fingerprints {where}", params
        ).fetchone()[0]
        rows = conn.execute(
            f"""
            SELECT * FROM media_fingerprints
            {where}
            ORDER BY first_seen_at DESC
            LIMIT ?
            """,
            [*params, limit],
        ).fetchall()

    items = []
    for row in rows:
        item = dict(row)
        item["file_size_fmt"] = _format_bytes(item["file_size"])
        items.append(item)
    return {"items": items, "total": total}


def delete_fingerprint(file_unique_id: str) -> dict:
    """Remove a fingerprint so the corresponding media can be downloaded again."""
    uid = (file_unique_id or "").strip()
    if not uid:
        return {"ok": False, "message": "缺少 file_unique_id"}
    with _lock:
        conn = _get_conn_locked()
        removed = conn.execute(
            "DELETE FROM media_fingerprints WHERE file_unique_id = ?", (uid,)
        ).rowcount
        conn.commit()
    if not removed:
        return {"ok": False, "message": "未找到该指纹记录"}
    return {"ok": True, "message": f"已移除去重指纹 {uid}"}


def get_analytics(days: int = 7) -> dict:
    """Compute lifetime counters, N-day trends, dedup savings, and top channels."""
    days = max(1, min(int(days or 7), 30))
    today = datetime.now().date()
    day_keys = [(today - timedelta(days=offset)).strftime("%Y-%m-%d") for offset in range(days - 1, -1, -1)]
    cutoff_ts = datetime.combine(today - timedelta(days=days - 1), datetime.min.time()).timestamp()

    daily_map: Dict[str, dict] = {
        key: {
            "date": key,
            "label": key[5:],  # MM-DD
            "success": 0,
            "failed": 0,
            "duplicate": 0,
            "bytes": 0,
            "organized": 0,
        }
        for key in day_keys
    }

    with _lock:
        conn = _get_conn_locked()
        totals_row = conn.execute(
            """
            SELECT
                COUNT(*) AS total_downloads,
                SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END) AS success,
                SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed,
                SUM(CASE WHEN status = 'skipped' THEN 1 ELSE 0 END) AS skipped,
                SUM(CASE WHEN status = 'duplicate' THEN 1 ELSE 0 END) AS duplicate,
                SUM(CASE WHEN status = 'success' THEN file_size ELSE 0 END) AS total_bytes,
                SUM(CASE WHEN status = 'duplicate' THEN file_size ELSE 0 END) AS dedup_saved_bytes
            FROM download_history
            """
        ).fetchone()
        org_done = conn.execute(
            "SELECT COUNT(*) FROM organize_history WHERE status = 'done'"
        ).fetchone()[0]
        fp_count = conn.execute("SELECT COUNT(*) FROM media_fingerprints").fetchone()[0]

        dl_recent = conn.execute(
            """
            SELECT status, file_size, created_at
            FROM download_history
            WHERE created_at >= ?
            """,
            (cutoff_ts,),
        ).fetchall()
        org_recent = conn.execute(
            """
            SELECT created_at
            FROM organize_history
            WHERE status = 'done' AND created_at >= ?
            """,
            (cutoff_ts,),
        ).fetchall()
        top_channel_rows = conn.execute(
            """
            SELECT
                chat_id,
                MAX(chat_title) AS chat_title,
                COUNT(*) AS count,
                SUM(file_size) AS total_bytes
            FROM download_history
            WHERE status = 'success'
            GROUP BY chat_id
            ORDER BY count DESC, total_bytes DESC
            LIMIT 6
            """
        ).fetchall()

    for row in dl_recent:
        day_key = datetime.fromtimestamp(row["created_at"]).strftime("%Y-%m-%d")
        bucket = daily_map.get(day_key)
        if not bucket:
            continue
        st = row["status"]
        if st == "success":
            bucket["success"] += 1
            bucket["bytes"] += int(row["file_size"] or 0)
        elif st == "failed":
            bucket["failed"] += 1
        elif st == "duplicate":
            bucket["duplicate"] += 1

    for row in org_recent:
        day_key = datetime.fromtimestamp(row["created_at"]).strftime("%Y-%m-%d")
        bucket = daily_map.get(day_key)
        if bucket:
            bucket["organized"] += 1

    total_bytes = int(totals_row["total_bytes"] or 0)
    dedup_saved_bytes = int(totals_row["dedup_saved_bytes"] or 0)
    top_channels = [
        {
            "chat_id": r["chat_id"],
            "chat_title": r["chat_title"] or r["chat_id"],
            "count": int(r["count"] or 0),
            "bytes": int(r["total_bytes"] or 0),
            "size_fmt": _format_bytes(int(r["total_bytes"] or 0)),
        }
        for r in top_channel_rows
    ]

    return {
        "totals": {
            "total_downloads": int(totals_row["total_downloads"] or 0),
            "success": int(totals_row["success"] or 0),
            "failed": int(totals_row["failed"] or 0),
            "skipped": int(totals_row["skipped"] or 0),
            "dedup_saved_count": int(totals_row["duplicate"] or 0),
            "dedup_saved_bytes": dedup_saved_bytes,
            "dedup_saved_fmt": _format_bytes(dedup_saved_bytes),
            "total_bytes": total_bytes,
            "total_size_fmt": _format_bytes(total_bytes),
            "organized_done": int(org_done or 0),
            "unique_fingerprints": int(fp_count or 0),
        },
        "daily": [daily_map[k] for k in day_keys],
        "top_channels": top_channels,
    }
