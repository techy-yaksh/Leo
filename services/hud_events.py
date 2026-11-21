"""
==============================================================================
STAGE 2B: HUD EVENT BRIDGE (backend -> frontend state push)
==============================================================================
Thread-safe, non-blocking publish/subscribe channel served to frontends via
the /hud_events SSE endpoint (see server_service.hud_events).

Design goals:
- publish_hud_event() NEVER blocks service threads (audio/speech/state) and
  never raises: each subscriber owns a small bounded queue; if a client falls
  behind, its OLDEST pending event is dropped for that client only (HUD state
  pushes are idempotent absolute snapshots, so a stale intermediate state is
  safe to lose in favor of a newer one).
- Disconnected/stale subscribers are pruned when their SSE generator exits
  (GeneratorExit) and on explicit unregister.
- With zero subscribers, publish is a no-op — so legacy pywebview behavior
  (direct evaluate_js) is completely unaffected.

This module imports nothing from the rest of the app: server_service already
imports audio_service, so placing the bridge here avoids circular imports and
lets audio_service / speech_service / main.py all publish safely.
"""

import queue
import threading
import time
from typing import Optional

_subscribers: list[queue.Queue] = []
_lock = threading.Lock()
_QUEUE_MAXSIZE = 64  # per client; HUD events are tiny, this bounds memory


def publish_hud_event(event_type: str, payload: Optional[dict] = None) -> None:
    """Fan out one event to every connected client. Non-blocking, never raises."""
    event = {"type": event_type, "data": payload or {}, "ts": time.time()}
    with _lock:
        subscribers = list(_subscribers)
    for q in subscribers:
        if q.full():
            try:
                q.get_nowait()  # drop the oldest pending event for this slow client
            except queue.Empty:
                pass
        try:
            q.put_nowait(event)
        except queue.Full:
            pass


def register_subscriber() -> queue.Queue:
    """Create and register a bounded queue for one SSE client connection."""
    q: queue.Queue = queue.Queue(maxsize=_QUEUE_MAXSIZE)
    with _lock:
        _subscribers.append(q)
    return q


def unregister_subscriber(q: queue.Queue) -> None:
    """Remove a disconnected client's queue (idempotent)."""
    with _lock:
        if q in _subscribers:
            _subscribers.remove(q)


def subscriber_count() -> int:
    """Current connected-client count (diagnostics/tests)."""
    with _lock:
        return len(_subscribers)
