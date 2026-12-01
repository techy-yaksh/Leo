"""
Productivity backend for L.E.O. Assistant (DI-6).

Lightweight task + reminder + activity store persisted to a single JSON
file next to config.py. One daemon scheduler thread (30s cadence) checks
due reminders and fires them exactly once via the existing hud_events
SSE bridge. No database, no thread-per-reminder, no new dependencies.
"""

import json
import os
import threading
import time
import uuid
from typing import Any, Optional

import config
from services.hud_events import publish_hud_event

_STORE_PATH = config.BASE_DIR / "productivity.json"
_LOCK = threading.RLock()
_MAX_ACTIVITY = 100

_tasks: list[dict[str, Any]] = []
_reminders: list[dict[str, Any]] = []
_activity: list[dict[str, Any]] = []
_loaded = False
_scheduler_started = False
_scheduler_stop = threading.Event()


# ==============================================================================
# STORE I/O (atomic, lock-guarded, malformed-safe)
# ==============================================================================

def _now() -> float:
    return time.time()


def _valid_id(v: Any) -> bool:
    return isinstance(v, str) and 8 <= len(v) <= 64 and all(c in "0123456789abcdef-" for c in v)


def _valid_title(v: Any, max_len: int = 200) -> bool:
    return isinstance(v, str) and 0 < len(v.strip()) <= max_len


def _valid_ts(v: Any) -> bool:
    return isinstance(v, (int, float)) and v >= 0 and v < 4102444800  # year 2100


def _load() -> None:
    global _loaded, _tasks, _reminders, _activity
    if _loaded:
        return
    _loaded = True
    try:
        with open(_STORE_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return
        tasks = raw.get("tasks")
        if isinstance(tasks, list):
            _tasks = [t for t in tasks if isinstance(t, dict) and _valid_id(t.get("id"))
                      and _valid_title(t.get("title")) and _valid_ts(t.get("created"))
                      and isinstance(t.get("completed"), bool)][:200]
        reminders = raw.get("reminders")
        if isinstance(reminders, list):
            _reminders = [r for r in reminders if isinstance(r, dict) and _valid_id(r.get("id"))
                          and _valid_title(r.get("title")) and _valid_ts(r.get("due"))
                          and isinstance(r.get("fired"), bool)][:100]
        activity = raw.get("activity")
        if isinstance(activity, list):
            _activity = [a for a in activity if isinstance(a, dict) and _valid_id(a.get("id"))
                         and isinstance(a.get("type"), str) and _valid_title(a.get("desc"), 300)
                         and _valid_ts(a.get("ts"))][:_MAX_ACTIVITY]
    except FileNotFoundError:
        pass
    except Exception:
        # malformed store: start fresh rather than crash the app
        _tasks, _reminders, _activity = [], [], []


def _save() -> None:
    try:
        tmp = str(_STORE_PATH) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"tasks": _tasks, "reminders": _reminders, "activity": _activity},
                      f, indent=2, ensure_ascii=False)
        os.replace(tmp, _STORE_PATH)
    except Exception:
        pass  # persistence failure must never take the app down


# ==============================================================================
# TASKS
# ==============================================================================

def list_tasks() -> list[dict[str, Any]]:
    with _LOCK:
        _load()
        return [dict(t) for t in _tasks]


def add_task(title: str, due: Optional[float] = None) -> dict[str, Any]:
    title = str(title or "").strip()[:200]
    if not title:
        raise ValueError("Task title must not be empty.")
    task = {
        "id": str(uuid.uuid4()),
        "title": title,
        "created": _now(),
        "completed": False,
        "due": float(due) if _valid_ts(due) else None,
    }
    with _LOCK:
        _load()
        _tasks.insert(0, task)
        _save()
    return dict(task)


def complete_task(task_id: str) -> Optional[dict[str, Any]]:
    with _LOCK:
        _load()
        for t in _tasks:
            if t["id"] == task_id:
                t["completed"] = True
                _save()
                return dict(t)
    return None


def reopen_task(task_id: str) -> Optional[dict[str, Any]]:
    with _LOCK:
        _load()
        for t in _tasks:
            if t["id"] == task_id:
                t["completed"] = False
                _save()
                return dict(t)
    return None


def delete_task(task_id: str) -> bool:
    with _LOCK:
        _load()
        before = len(_tasks)
        _tasks[:] = [t for t in _tasks if t["id"] != task_id]
        changed = len(_tasks) < before
        if changed:
            _save()
        return changed


# ==============================================================================
# REMINDERS
# ==============================================================================

def list_reminders() -> list[dict[str, Any]]:
    with _LOCK:
        _load()
        return [dict(r) for r in _reminders]


def add_reminder(title: str, due: float) -> dict[str, Any]:
    title = str(title or "").strip()[:200]
    if not title:
        raise ValueError("Reminder title must not be empty.")
    if not _valid_ts(due):
        raise ValueError("Reminder due time is invalid.")
    reminder = {
        "id": str(uuid.uuid4()),
        "title": title,
        "created": _now(),
        "due": float(due),
        "fired": False,
        "completed": False,
    }
    with _LOCK:
        _load()
        _reminders.insert(0, reminder)
        _save()
    return dict(reminder)


def delete_reminder(reminder_id: str) -> bool:
    with _LOCK:
        _load()
        before = len(_reminders)
        _reminders[:] = [r for r in _reminders if r["id"] != reminder_id]
        changed = len(_reminders) < before
        if changed:
            _save()
        return changed


def _fire_reminder(reminder: dict[str, Any], overdue: bool) -> None:
    reminder["fired"] = True
    reminder["completed"] = True
    reminder["overdue"] = overdue
    publish_hud_event("reminder_due", {
        "id": reminder["id"],
        "title": reminder["title"],
        "due": reminder["due"],
        "overdue": overdue,
    })
    log_activity("reminder", f"Reminder: {reminder['title']}" + (" (overdue)" if overdue else ""))


def check_due_reminders() -> int:
    """Fire all due pending reminders exactly once. Returns count fired."""
    now = _now()
    fired = 0
    with _LOCK:
        _load()
        for r in _reminders:
            if not r["fired"] and r["due"] <= now:
                _fire_reminder(r, overdue=(now - r["due"]) > 120)
                fired += 1
        if fired:
            _save()
    return fired


def _scheduler_loop() -> None:
    while not _scheduler_stop.wait(30):
        try:
            check_due_reminders()
        except Exception:
            pass


def start_scheduler() -> None:
    """Start the single reminder daemon thread (idempotent)."""
    global _scheduler_started
    if _scheduler_started:
        return
    _scheduler_started = True
    _load()
    # Recover overdue reminders from a previous run right away.
    try:
        check_due_reminders()
    except Exception:
        pass
    threading.Thread(target=_scheduler_loop, name="leo-reminders", daemon=True).start()


# ==============================================================================
# ACTIVITY FEED
# ==============================================================================

def list_activity() -> list[dict[str, Any]]:
    with _LOCK:
        _load()
        return [dict(a) for a in _activity]


def log_activity(event_type: str, desc: str, status: Optional[str] = None) -> None:
    """Append one activity entry (newest first), cap history, persist."""
    desc = str(desc or "").strip()[:300]
    if not desc or not isinstance(event_type, str) or not event_type:
        return
    entry = {
        "id": str(uuid.uuid4()),
        "type": event_type,
        "desc": desc,
        "ts": _now(),
        "status": status,
    }
    with _LOCK:
        _load()
        _activity.insert(0, entry)
        del _activity[_MAX_ACTIVITY:]
        _save()
    publish_hud_event("activity", entry)


def clear_activity() -> None:
    with _LOCK:
        _load()
        _activity.clear()
        _save()
