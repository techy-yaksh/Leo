"""
==============================================================================
DEADLINE SERVICE // natural-language deadlines + countdown notifications
==============================================================================
Offline, deterministic parser (no LLM calls) for submission/quiz/viva text:

    "OS quiz Fri 11am"            -> Friday 11:00
    "DBMS lab tomorrow 5pm"       -> tomorrow 17:00
    "Algo assignment 2026-12-18 17:00"
    "CN report in 3 hours"
    "Maths viva today 9:30am #viva"

Rules:
- Time-only input ("quiz 11am") resolves to today if still future, else tomorrow.
- A date without a time resolves to 23:59 that day.
- Weekday names resolve to the next future occurrence (today if time remains).
- An optional "#tag" token is stripped from the title and stored lowercase.
- Unparseable text raises ValueError (caller returns HTTP 400).

Notifications (polled by a 30s watcher thread started from main.py):
    deadline_soon  -> 60 minutes before due   (once)
    deadline_due   -> at/after due            (once)
"""

import re
import threading
import uuid
from datetime import datetime, time as dtime, timedelta
from typing import Any, Optional

from services import hud_store
from services.hud_events import publish_hud_event

SOON_WINDOW = 3600.0
WATCH_INTERVAL = 30.0

_watcher_started = False
_watcher_stop = threading.Event()

_RE_TAG = re.compile(r"(?:^|\s)#([A-Za-z0-9_\-]{1,24})\b")
_RE_REL = re.compile(
    r"\bin\s+(\d+)\s*(minutes?|mins?|hours?|hrs?|days?)\b", re.IGNORECASE
)
_RE_ISO = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_RE_DAYWORD = re.compile(r"\b(today|tonight|tomorrow|tmrw|tmr)\b", re.IGNORECASE)
_RE_WEEKDAY = re.compile(
    r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday"
    r"|mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)\b",
    re.IGNORECASE,
)
_RE_TIME = re.compile(
    r"\b(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b"
    r"|\b(?:at\s+)?(\d{1,2}):(\d{2})\b"
    r"|\b(noon|midnight)\b",
    re.IGNORECASE,
)

_WEEKDAY_INDEX = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}

_LEAD_FILLERS = re.compile(
    r"^(?:at|on|by|due|before|for|the)\b[\s,:\-]*", re.IGNORECASE
)
_TRAIL_FILLERS = re.compile(
    r"[\s,:\-]*(?:at|on|by|due|before|the)$", re.IGNORECASE
)


def _cut(text: str, match: re.Match) -> str:
    return (text[:match.start()] + " " + text[match.end():]).strip()


def _parse_time(text: str):
    """Return (dtime, remaining_text) or (None, text)."""
    m = _RE_TIME.search(text)
    if not m:
        return None, text
    if m.group(3):
        hour = int(m.group(1))
        minute = int(m.group(2) or 0)
        if not 1 <= hour <= 12 or not 0 <= minute <= 59:
            raise ValueError("That time is not valid.")
        meridiem = m.group(3).lower()
        if hour == 12:
            hour = 0
        if meridiem == "pm":
            hour += 12
        return dtime(hour, minute), _cut(text, m)
    if m.group(4) is not None:
        hour = int(m.group(4))
        minute = int(m.group(5))
        if not 0 <= hour <= 23 or not 0 <= minute <= 59:
            raise ValueError("That time is not valid.")
        return dtime(hour, minute), _cut(text, m)
    word = m.group(6).lower()
    return (dtime(12, 0) if word == "noon" else dtime(0, 0)), _cut(text, m)


def _clean_title(text: str) -> str:
    title = re.sub(r"\s+", " ", text).strip(" \t,;:-–—.")
    while True:
        stripped = _LEAD_FILLERS.sub("", title)
        if stripped == title:
            break
        title = stripped.strip(" \t,;:-–—.")
    title = _TRAIL_FILLERS.sub("", title).strip(" \t,;:-–—.")
    return title[:200]


def parse_deadline(text: str, now: Optional[datetime] = None) -> dict[str, Any]:
    """Parse free-form deadline text into {"title", "tag", "due"} (epoch secs)."""
    raw = str(text or "").strip()
    if not raw:
        raise ValueError("Deadline text is empty.")
    if len(raw) > 300:
        raise ValueError("Deadline text is too long.")

    base = now or datetime.now()
    working = raw

    tag = ""
    m = _RE_TAG.search(working)
    if m:
        tag = m.group(1).lower()
        working = _cut(working, m)

    rel_delta = None
    m = _RE_REL.search(working)
    if m:
        amount = int(m.group(1))
        unit = m.group(2).lower()
        if unit.startswith("min"):
            rel_delta = timedelta(minutes=amount)
        elif unit.startswith("h"):
            rel_delta = timedelta(hours=amount)
        else:
            rel_delta = timedelta(days=amount)
        working = _cut(working, m)

    date_val = None
    from_weekday = False
    m = _RE_ISO.search(working)
    if m:
        try:
            date_val = datetime(
                int(m.group(1)), int(m.group(2)), int(m.group(3))
            ).date()
        except ValueError:
            raise ValueError("That date is not valid.")
        working = _cut(working, m)

    if date_val is None:
        m = _RE_DAYWORD.search(working)
        if m:
            word = m.group(1).lower()
            offset = 1 if word in ("tomorrow", "tmrw", "tmr") else 0
            date_val = (base + timedelta(days=offset)).date()
            working = _cut(working, m)

    if date_val is None:
        m = _RE_WEEKDAY.search(working)
        if m:
            target = _WEEKDAY_INDEX[m.group(1).lower()]
            ahead = (target - base.weekday()) % 7
            date_val = (base + timedelta(days=ahead)).date()
            from_weekday = True
            working = _cut(working, m)

    time_val, working = _parse_time(working)
    title = _clean_title(working) or "Deadline"

    if date_val is None and time_val is None:
        if rel_delta is not None:
            due_dt = base + rel_delta
            return {"title": title, "tag": tag, "due": float(due_dt.timestamp())}
        raise ValueError(
            "Could not find a date or time. Try 'Lab tomorrow 5pm' or '2026-12-18 17:00'."
        )

    if date_val is None:
        if rel_delta is not None:
            date_val = (base + rel_delta).date()
        elif time_val > base.time():
            date_val = base.date()
        else:
            date_val = (base + timedelta(days=1)).date()

    due_dt = datetime.combine(date_val, time_val or dtime(23, 59))
    # A bare weekday that already passed today rolls to next week.
    if from_weekday and due_dt <= base:
        due_dt += timedelta(days=7)
    return {"title": title, "tag": tag, "due": float(due_dt.timestamp())}


# ==============================================================================
# STORAGE
# ==============================================================================

def _row_to_dict(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "tag": row["tag"] or "",
        "due": float(row["due"]),
        "completed": bool(row["completed"]),
        "created_at": float(row["created_at"]),
        "notified_soon": bool(row["notified_soon"]),
        "notified_due": bool(row["notified_due"]),
    }


def list_deadlines(include_completed: bool = True) -> list[dict[str, Any]]:
    query = "SELECT * FROM deadlines"
    if not include_completed:
        query += " WHERE completed = 0"
    query += " ORDER BY completed ASC, due ASC"
    with hud_store._lock:
        rows = hud_store._db().execute(query).fetchall()
    return [_row_to_dict(r) for r in rows]


def get_deadline(deadline_id: str) -> Optional[dict[str, Any]]:
    with hud_store._lock:
        row = hud_store._db().execute(
            "SELECT * FROM deadlines WHERE id = ?", (str(deadline_id),)
        ).fetchone()
    return _row_to_dict(row) if row else None


def add_deadline(
    text: Optional[str] = None,
    title: Optional[str] = None,
    tag: Optional[str] = None,
    due: Optional[float] = None,
) -> dict[str, Any]:
    if text:
        parsed = parse_deadline(text)
        title, tag, due = parsed["title"], parsed["tag"], parsed["due"]
    title = str(title or "").strip()[:200]
    if not title:
        raise ValueError("Deadline title must not be empty.")
    try:
        due_val = float(due)
    except (TypeError, ValueError):
        raise ValueError("Deadline due time is invalid.")
    if not (0 < due_val < 4102444800):
        raise ValueError("Deadline due time is invalid.")

    item = {
        "id": str(uuid.uuid4()),
        "title": title,
        "tag": str(tag or "").strip().lstrip("#").lower()[:24],
        "due": due_val,
        "completed": False,
        "created_at": hud_store.now(),
        "notified_soon": False,
        "notified_due": False,
    }
    with hud_store._lock:
        db = hud_store._db()
        db.execute(
            "INSERT INTO deadlines(id, title, tag, due, completed, created_at,"
            " notified_soon, notified_due) VALUES(?,?,?,?,0,?,0,0)",
            (item["id"], item["title"], item["tag"], item["due"], item["created_at"]),
        )
        db.commit()
    return item


def complete_deadline(deadline_id: str) -> Optional[dict[str, Any]]:
    with hud_store._lock:
        db = hud_store._db()
        cur = db.execute(
            "UPDATE deadlines SET completed = 1 WHERE id = ?", (str(deadline_id),)
        )
        db.commit()
    if cur.rowcount == 0:
        return None
    return get_deadline(deadline_id)


def delete_deadline(deadline_id: str) -> bool:
    with hud_store._lock:
        db = hud_store._db()
        cur = db.execute("DELETE FROM deadlines WHERE id = ?", (str(deadline_id),))
        db.commit()
    return cur.rowcount > 0


# ==============================================================================
# COUNTDOWN NOTIFICATIONS
# ==============================================================================

def check_due_deadlines(now: Optional[float] = None) -> int:
    """Fire deadline_soon / deadline_due at most once each. Returns fired count."""
    current = float(now if now is not None else hud_store.now())
    fired = 0
    with hud_store._lock:
        db = hud_store._db()
        rows = db.execute(
            "SELECT * FROM deadlines WHERE completed = 0 AND (notified_due = 0 OR notified_soon = 0)"
        ).fetchall()
        for row in rows:
            item = _row_to_dict(row)
            remaining = item["due"] - current
            if remaining <= 0 and not item["notified_due"]:
                db.execute(
                    "UPDATE deadlines SET notified_due = 1, notified_soon = 1 WHERE id = ?",
                    (item["id"],),
                )
                publish_hud_event("deadline_due", {
                    "id": item["id"],
                    "title": item["title"],
                    "tag": item["tag"],
                    "due": item["due"],
                    "overdue_minutes": int((-remaining) // 60),
                })
                fired += 1
            elif 0 < remaining <= SOON_WINDOW and not item["notified_soon"]:
                db.execute(
                    "UPDATE deadlines SET notified_soon = 1 WHERE id = ?",
                    (item["id"],),
                )
                publish_hud_event("deadline_soon", {
                    "id": item["id"],
                    "title": item["title"],
                    "tag": item["tag"],
                    "due": item["due"],
                    "minutes_left": max(1, int(remaining // 60)),
                })
                fired += 1
        if fired:
            db.commit()
    return fired


def _watch_loop() -> None:
    while not _watcher_stop.wait(WATCH_INTERVAL):
        try:
            check_due_deadlines()
        except Exception:
            pass


def start_watcher() -> None:
    """Start the deadline notification daemon (idempotent)."""
    global _watcher_started
    if _watcher_started:
        return
    _watcher_started = True
    try:
        check_due_deadlines()
    except Exception:
        pass
    threading.Thread(target=_watch_loop, name="leo-deadlines", daemon=True).start()
