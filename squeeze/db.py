from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .config import DB_PATH, CONFIG_DIR

SCHEMA = """
CREATE TABLE IF NOT EXISTS queue (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    input_path  TEXT NOT NULL UNIQUE,
    output_path TEXT NOT NULL,
    profile     TEXT NOT NULL DEFAULT 'default',
    status      TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'running', 'done', 'failed', 'skipped')),
    input_size  INTEGER,
    output_size INTEGER,
    duration    REAL,
    error       TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    started_at  TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_status ON queue(status);
"""


@dataclass
class QueueItem:
    id: int
    input_path: Path
    output_path: Path
    profile: str
    status: str
    input_size: int | None
    output_size: int | None
    duration: float | None
    error: str | None
    created_at: str
    started_at: str | None
    finished_at: str | None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> QueueItem:
        return cls(
            id=row["id"],
            input_path=Path(row["input_path"]),
            output_path=Path(row["output_path"]),
            profile=row["profile"],
            status=row["status"],
            input_size=row["input_size"],
            output_size=row["output_size"],
            duration=row["duration"],
            error=row["error"],
            created_at=row["created_at"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        )


_connection: sqlite3.Connection | None = None


def get_connection() -> sqlite3.Connection:
    global _connection
    if _connection is None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        _connection = sqlite3.connect(str(DB_PATH), check_same_thread=False)
        _connection.row_factory = sqlite3.Row
        _connection.execute("PRAGMA journal_mode=WAL")
        _connection.executescript(SCHEMA)
    return _connection


def add_item(
    input_path: Path,
    output_path: Path,
    profile: str = "default",
    input_size: int | None = None,
    duration: float | None = None,
) -> int | None:
    """Add a file to the queue. Returns the row id, or None if already exists."""
    conn = get_connection()
    try:
        cursor = conn.execute(
            """INSERT INTO queue (input_path, output_path, profile, input_size, duration)
               VALUES (?, ?, ?, ?, ?)""",
            (str(input_path), str(output_path), profile, input_size, duration),
        )
        conn.commit()
        return cursor.lastrowid
    except sqlite3.IntegrityError:
        return None


def get_pending(limit: int | None = None) -> list[QueueItem]:
    conn = get_connection()
    query = "SELECT * FROM queue WHERE status = 'pending' ORDER BY id"
    if limit:
        query += f" LIMIT {limit}"
    return [QueueItem.from_row(r) for r in conn.execute(query).fetchall()]


def get_all(status_filter: str | None = None) -> list[QueueItem]:
    conn = get_connection()
    if status_filter:
        rows = conn.execute(
            "SELECT * FROM queue WHERE status = ? ORDER BY id", (status_filter,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM queue ORDER BY id").fetchall()
    return [QueueItem.from_row(r) for r in rows]


def update_status(item_id: int, status: str, **kwargs: object) -> None:
    conn = get_connection()
    now = datetime.now(timezone.utc).isoformat()
    sets = ["status = ?"]
    vals: list[object] = [status]

    if status == "running":
        sets.append("started_at = ?")
        vals.append(now)
    elif status in ("done", "failed", "skipped"):
        sets.append("finished_at = ?")
        vals.append(now)

    for k, v in kwargs.items():
        sets.append(f"{k} = ?")
        vals.append(v)

    vals.append(item_id)
    conn.execute(f"UPDATE queue SET {', '.join(sets)} WHERE id = ?", vals)
    conn.commit()


def clear(statuses: list[str]) -> int:
    conn = get_connection()
    placeholders = ", ".join("?" for _ in statuses)
    cursor = conn.execute(
        f"DELETE FROM queue WHERE status IN ({placeholders})", statuses
    )
    conn.commit()
    return cursor.rowcount


def get_stats() -> dict[str, int]:
    conn = get_connection()
    rows = conn.execute(
        "SELECT status, COUNT(*) as cnt, COALESCE(SUM(input_size), 0) as total_input, "
        "COALESCE(SUM(output_size), 0) as total_output "
        "FROM queue GROUP BY status"
    ).fetchall()
    stats: dict = {"counts": {}, "input_size": {}, "output_size": {}}
    for r in rows:
        stats["counts"][r["status"]] = r["cnt"]
        stats["input_size"][r["status"]] = r["total_input"]
        stats["output_size"][r["status"]] = r["total_output"]
    return stats


def reset_running() -> int:
    """Reset any 'running' items back to 'pending' (for crash recovery)."""
    conn = get_connection()
    cursor = conn.execute(
        "UPDATE queue SET status = 'pending', started_at = NULL WHERE status = 'running'"
    )
    conn.commit()
    return cursor.rowcount
