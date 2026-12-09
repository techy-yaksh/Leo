"""
==============================================================================
SQLITE CHAT PERSISTENCE // workspace conversation threads
==============================================================================
Thread-safe storage for the full-screen Workspace (GET /workspace):

    sessions(id TEXT PRIMARY KEY, title TEXT, created_at REAL, updated_at REAL)
    messages(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT,
             role TEXT, content TEXT, created_at REAL)

Design notes:
- One module-level sqlite3 connection guarded by an RLock (desktop app, one
  process). WAL mode keeps reads fast while a stream is being written.
- A process-wide "active session" is the thread the Island Pill's voice turns
  are appended to; the Workspace switches it by opening a thread.
- DB_PATH is a module attribute so tests can point it at a temp file.
- Auto-title: the first user message names a session still called "New Chat"
  (first line, whitespace-collapsed, ~48 chars).
"""

import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

import config

DB_PATH: Path = config.BASE_DIR / "data" / "leo_chats.db"

DEFAULT_TITLE = "New Chat"
AUTO_TITLE_MAX = 48

_lock = threading.RLock()
_conn: Optional[sqlite3.Connection] = None
_active_session_id: Optional[str] = None

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT 'New Chat',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);
CREATE INDEX IF NOT EXISTS idx_sessions_updated ON sessions(updated_at DESC);
"""


# ==============================================================================
# CONNECTION
# ==============================================================================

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
    """Close the connection and forget the active session (tests / shutdown)."""
    global _conn, _active_session_id
    with _lock:
        if _conn is not None:
            try:
                _conn.close()
            except Exception:
                pass
        _conn = None
        _active_session_id = None


def _row_session(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "title": row["title"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "message_count": row["message_count"] if "message_count" in row.keys() else 0,
    }


def _row_message(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "session_id": row["session_id"],
        "role": row["role"],
        "content": row["content"],
        "created_at": row["created_at"],
    }


def _auto_title(content: str) -> str:
    first = (content or "").strip().splitlines()[0] if (content or "").strip() else ""
    title = " ".join(first.replace("#", " ").split())
    if len(title) > AUTO_TITLE_MAX:
        title = title[: AUTO_TITLE_MAX - 1].rstrip() + "…"
    return title or DEFAULT_TITLE


# ==============================================================================
# SESSIONS
# ==============================================================================

def list_sessions() -> list[dict]:
    """All sessions, most recently updated first (with message counts)."""
    with _lock:
        rows = _db().execute(
            "SELECT s.*, (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) "
            "AS message_count FROM sessions s ORDER BY s.updated_at DESC"
        ).fetchall()
        return [_row_session(r) for r in rows]


def create_session(title: str = DEFAULT_TITLE) -> dict:
    """Create a session and make it the active thread."""
    global _active_session_id
    now = time.time()
    sid = uuid.uuid4().hex
    with _lock:
        conn = _db()
        conn.execute(
            "INSERT INTO sessions (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (sid, (title or DEFAULT_TITLE).strip()[:80] or DEFAULT_TITLE, now, now),
        )
        conn.commit()
        _active_session_id = sid
        row = conn.execute(
            "SELECT s.*, 0 AS message_count FROM sessions s WHERE s.id = ?", (sid,)
        ).fetchone()
        return _row_session(row)


def rename_session(session_id: str, title: str) -> bool:
    title = (title or "").strip()[:80]
    if not title:
        return False
    with _lock:
        conn = _db()
        cur = conn.execute(
            "UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?",
            (title, time.time(), session_id),
        )
        conn.commit()
        return cur.rowcount > 0


def delete_session(session_id: str) -> Optional[str]:
    """Delete a session and its messages. Returns the new active session id."""
    global _active_session_id
    with _lock:
        conn = _db()
        conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        conn.commit()
        if _active_session_id == session_id or _active_session_id is None:
            row = conn.execute(
                "SELECT id FROM sessions ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
            if row:
                _active_session_id = row["id"]
            else:
                return create_session()["id"]
        return _active_session_id


def get_session(session_id: str) -> Optional[dict]:
    with _lock:
        row = _db().execute(
            "SELECT s.*, (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) "
            "AS message_count FROM sessions s WHERE s.id = ?",
            (session_id,),
        ).fetchone()
        return _row_session(row) if row else None


# ==============================================================================
# MESSAGES
# ==============================================================================

def get_messages(session_id: str, limit: Optional[int] = None) -> list[dict]:
    with _lock:
        if limit:
            rows = _db().execute(
                "SELECT * FROM (SELECT * FROM messages WHERE session_id = ? "
                "ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
                (session_id, int(limit)),
            ).fetchall()
        else:
            rows = _db().execute(
                "SELECT * FROM messages WHERE session_id = ? ORDER BY id ASC",
                (session_id,),
            ).fetchall()
        return [_row_message(r) for r in rows]


def append_message(session_id: str, role: str, content: str) -> dict:
    """Append a message, touch the session, and auto-title on first user turn."""
    role = (role or "").strip() or "user"
    content = content if content is not None else ""
    now = time.time()
    with _lock:
        conn = _db()
        cur = conn.execute(
            "INSERT INTO messages (session_id, role, content, created_at) VALUES (?, ?, ?, ?)",
            (session_id, role, content, now),
        )
        conn.execute(
            "UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id)
        )
        if role == "user" and content.strip():
            row = conn.execute(
                "SELECT title FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if row and (row["title"] or DEFAULT_TITLE) == DEFAULT_TITLE:
                conn.execute(
                    "UPDATE sessions SET title = ? WHERE id = ?",
                    (_auto_title(content), session_id),
                )
        conn.commit()
        return {
            "id": cur.lastrowid,
            "session_id": session_id,
            "role": role,
            "content": content,
            "created_at": now,
        }


# ==============================================================================
# ACTIVE SESSION
# ==============================================================================

def set_active_session(session_id: str) -> bool:
    global _active_session_id
    with _lock:
        row = _db().execute("SELECT id FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if not row:
            return False
        _active_session_id = session_id
        return True


def get_active_session_id() -> Optional[str]:
    with _lock:
        return _active_session_id


def get_or_create_active_session() -> dict:
    """Return the active session, else the newest, else create one."""
    global _active_session_id
    with _lock:
        conn = _db()
        if _active_session_id:
            row = conn.execute(
                "SELECT s.*, (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) "
                "AS message_count FROM sessions s WHERE s.id = ?",
                (_active_session_id,),
            ).fetchone()
            if row:
                return _row_session(row)
        row = conn.execute(
            "SELECT s.*, (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) "
            "AS message_count FROM sessions s ORDER BY s.updated_at DESC LIMIT 1"
        ).fetchone()
        if row:
            _active_session_id = row["id"]
            return _row_session(row)
    return create_session()
