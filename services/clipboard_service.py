"""
==============================================================================
CLIPBOARD SERVICE // smart clipboard ring + pinned snippets
==============================================================================
Windows-only capture via ctypes (no third-party dependencies):

    user32.OpenClipboard / GetClipboardData(CF_UNICODETEXT) / CloseClipboard

Behaviour:
- Records text copies into clipboard_history (dedupe vs. most recent entry).
- Unpinned history is capped at MAX_UNPINNED; pinned snippets never evict.
- Capture is suppressed while Privacy mode or the clipboard pause flag is on.
- New entries broadcast a "clipboard" SSE event; privacy toggles broadcast
  "privacy" so every HUD view can react immediately.
- The monitor thread is started from main.py (never at import) so tests and
  headless runs never touch the real clipboard.
"""

import ctypes
import os
import threading
import time
import uuid
from typing import Any, Optional

from services import hud_store
from services.hud_events import publish_hud_event

MAX_UNPINNED = 12
MAX_CONTENT = 20000
MONITOR_INTERVAL = 0.9

_monitor_started = False
_monitor_stop = threading.Event()
_last_seen: Optional[str] = None
_win32_ready = False


# ==============================================================================
# STORAGE
# ==============================================================================

def _row_to_dict(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "content": row["content"],
        "pinned": bool(row["pinned"]),
        "created_at": float(row["created_at"]),
    }


def list_items() -> list[dict[str, Any]]:
    with hud_store._lock:
        rows = hud_store._db().execute(
            "SELECT * FROM clipboard_history ORDER BY pinned DESC, created_at DESC"
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


def get_item(item_id: str) -> Optional[dict[str, Any]]:
    with hud_store._lock:
        row = hud_store._db().execute(
            "SELECT * FROM clipboard_history WHERE id = ?", (str(item_id),)
        ).fetchone()
    return _row_to_dict(row) if row else None


def record(text: str) -> Optional[dict[str, Any]]:
    """Store a captured copy. Returns the new item, or None if skipped."""
    if is_paused():
        return None
    content = str(text or "")
    if not content.strip():
        return None
    content = content[:MAX_CONTENT]

    with hud_store._lock:
        db = hud_store._db()
        latest = db.execute(
            "SELECT content FROM clipboard_history ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        if latest is not None and latest["content"] == content:
            return None
        item_id = str(uuid.uuid4())
        db.execute(
            "INSERT INTO clipboard_history(id, content, pinned, created_at)"
            " VALUES(?,?,0,?)",
            (item_id, content, hud_store.now()),
        )
        db.execute(
            "DELETE FROM clipboard_history WHERE pinned = 0 AND id NOT IN ("
            " SELECT id FROM clipboard_history WHERE pinned = 0"
            " ORDER BY created_at DESC LIMIT ?)",
            (MAX_UNPINNED,),
        )
        db.commit()

    item = get_item(item_id)
    if item:
        publish_hud_event("clipboard", {
            "id": item["id"],
            "preview": item["content"][:160],
            "pinned": False,
        })
    return item


def set_pinned(item_id: str, pinned: bool) -> Optional[dict[str, Any]]:
    with hud_store._lock:
        db = hud_store._db()
        cur = db.execute(
            "UPDATE clipboard_history SET pinned = ? WHERE id = ?",
            (1 if pinned else 0, str(item_id)),
        )
        db.commit()
    if cur.rowcount == 0:
        return None
    item = get_item(item_id)
    if item:
        publish_hud_event("clipboard", {
            "id": item["id"],
            "preview": item["content"][:160],
            "pinned": bool(item["pinned"]),
        })
    return item


def add_snippet(content: str) -> dict[str, Any]:
    text = str(content or "").strip()
    if not text:
        raise ValueError("Snippet text is empty.")
    item_id = str(uuid.uuid4())
    with hud_store._lock:
        db = hud_store._db()
        db.execute(
            "INSERT INTO clipboard_history(id, content, pinned, created_at)"
            " VALUES(?,?,1,?)",
            (item_id, text[:MAX_CONTENT], hud_store.now()),
        )
        db.commit()
    item = get_item(item_id)
    publish_hud_event("clipboard", {
        "id": item_id,
        "preview": item["content"][:160] if item else text[:160],
        "pinned": True,
    })
    return item


def delete_item(item_id: str) -> bool:
    with hud_store._lock:
        db = hud_store._db()
        cur = db.execute(
            "DELETE FROM clipboard_history WHERE id = ?", (str(item_id),)
        )
        db.commit()
    return cur.rowcount > 0


def clear_unpinned() -> int:
    with hud_store._lock:
        db = hud_store._db()
        cur = db.execute("DELETE FROM clipboard_history WHERE pinned = 0")
        db.commit()
    return cur.rowcount


# ==============================================================================
# FLAGS (pause / privacy)
# ==============================================================================

def is_paused() -> bool:
    return hud_store.get_flag("privacy") or hud_store.get_flag("clipboard_paused")


def set_paused(paused: bool) -> bool:
    return hud_store.set_flag("clipboard_paused", paused)


def get_privacy() -> bool:
    return hud_store.get_flag("privacy")


def set_privacy(enabled: bool) -> bool:
    hud_store.set_flag("privacy", enabled)
    publish_hud_event("privacy", {"enabled": bool(enabled)})
    return bool(enabled)


# ==============================================================================
# WINDOWS CLIPBOARD READER
# ==============================================================================

def _setup_win32() -> bool:
    global _win32_ready
    if _win32_ready:
        return True
    if os.name != "nt":
        return False
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.GetClipboardData.restype = ctypes.c_void_p
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        _win32_ready = True
        return True
    except Exception:
        return False


def read_clipboard() -> Optional[str]:
    """Return the current clipboard text, or None (non-Windows / empty / locked)."""
    if not _setup_win32():
        return None
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        if not user32.OpenClipboard(None):
            return None
        try:
            if not user32.IsClipboardFormatAvailable(13):  # CF_UNICODETEXT
                return None
            handle = user32.GetClipboardData(13)
            if not handle:
                return None
            pointer = kernel32.GlobalLock(handle)
            if not pointer:
                return None
            try:
                return ctypes.wstring_at(pointer)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()
    except Exception:
        return None


def _monitor_loop() -> None:
    global _last_seen
    while not _monitor_stop.wait(MONITOR_INTERVAL):
        try:
            if is_paused():
                continue
            text = read_clipboard()
            if not text:
                continue
            if text == _last_seen:
                continue
            _last_seen = text
            record(text)
        except Exception:
            pass


def start_monitor() -> None:
    """Start the clipboard capture daemon (Windows only, idempotent)."""
    global _monitor_started
    if _monitor_started or os.name != "nt":
        return
    _monitor_started = True
    threading.Thread(target=_monitor_loop, name="leo-clipboard", daemon=True).start()


def stop_monitor() -> None:
    _monitor_stop.set()
