"""
==============================================================================
ISLAND HUD STORE // SQLite persistence for Phase 1 (deadlines + clipboard)
==============================================================================
One module-level connection (guarded by an RLock) to a dedicated database:

    data/leo_hud.db
        deadlines(id TEXT PRIMARY KEY, title TEXT, tag TEXT, due REAL,
                  completed INTEGER, created_at REAL,
                  notified_soon INTEGER, notified_due INTEGER)
        clipboard_history(id TEXT PRIMARY KEY, content TEXT,
                          pinned INTEGER, created_at REAL)
        app_state(key TEXT PRIMARY KEY, value TEXT)   -- "1"/"0" flags

Design notes:
- Separate DB file from data/leo_chats.db: chat tables are never touched.
- Every table is created with IF NOT EXISTS; no migration of existing data.
- DB_PATH is a module attribute so tests can point it at a temp file.
- Flag helpers back Privacy mode and the clipboard pause switch.
"""

import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional

import config

DB_PATH: Path = config.BASE_DIR / "data" / "leo_hud.db"

_lock = threading.RLock()
_conn: Optional[sqlite3.Connection] = None

_SCHEMA = """
CREATE TABLE IF NOT EXISTS deadlines (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    tag TEXT NOT NULL DEFAULT '',
    due REAL NOT NULL,
    completed INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    notified_soon INTEGER NOT NULL DEFAULT 0,
    notified_due INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_deadlines_due ON deadlines(completed, due);
CREATE TABLE IF NOT EXISTS clipboard_history (
    id TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    pinned INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_clipboard_created ON clipboard_history(created_at DESC);
CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def now() -> float:
    return time.time()


def _db() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.executescript(_SCHEMA)
        _conn.commit()
    return _conn


def close() -> None:
    """Close the connection (tests / shutdown)."""
    global _conn
    with _lock:
        if _conn is not None:
            try:
                _conn.close()
            except Exception:
                pass
            _conn = None


def get_flag(key: str, default: bool = False) -> bool:
    with _lock:
        row = _db().execute(
            "SELECT value FROM app_state WHERE key = ?", (str(key),)
        ).fetchone()
    if row is None:
        return bool(default)
    return str(row["value"]) == "1"


def set_flag(key: str, enabled: bool) -> bool:
    with _lock:
        db = _db()
        db.execute(
            "INSERT OR REPLACE INTO app_state(key, value) VALUES(?, ?)",
            (str(key), "1" if enabled else "0"),
        )
        db.commit()
    return bool(enabled)
