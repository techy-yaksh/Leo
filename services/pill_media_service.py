"""
Standalone Windows 11 media session helper for the L.E.O. Dynamic Island pill.

Exposes get_now_playing() -> dict | None using the Windows Global System Media
Transport Controls (GSMTC) session manager when a compatible WinRT projection is
available. Returns None gracefully when no media is playing, no session exists,
or the WinRT package is absent. Never raises unhandled exceptions.
"""

from __future__ import annotations

import asyncio
from typing import Any, Optional


def _load_gsmtc() -> Optional[Any]:
    """Import GSMTC session manager class from winrt or winsdk, or return None."""
    try:
        from winrt.windows.media.control import (  # type: ignore
            GlobalSystemMediaTransportControlsSessionManager as GSMTC,
        )
        return GSMTC
    except Exception:
        pass
    try:
        from winsdk.windows.media.control import (  # type: ignore
            GlobalSystemMediaTransportControlsSessionManager as GSMTC,
        )
        return GSMTC
    except Exception:
        pass
    return None


def _status_name(info: Any) -> str:
    try:
        status = info.playback_status
        name = getattr(status, "name", None)
        if name:
            return str(name).lower()
        return str(status).lower()
    except Exception:
        return ""


def _status_is_playing(status: str) -> bool:
    return status in ("playing", "4")


def _status_is_paused(status: str) -> bool:
    return status in ("paused", "5")


def _status_is_stopped(status: str) -> bool:
    return status in ("closed", "0", "stopped", "3")


async def _read_session(session: Any) -> Optional[dict[str, Any]]:
    playing = False
    try:
        info = session.get_playback_info()
        status = _status_name(info)
        if _status_is_stopped(status):
            return None
        playing = _status_is_playing(status)
        paused = _status_is_paused(status)
    except Exception:
        # If status cannot be read, still try metadata.
        status = ""
        paused = False

    title = ""
    artist = ""
    try:
        props = await session.try_get_media_properties_async()
        if props is not None:
            title = str(getattr(props, "title", "") or "").strip()
            artist = str(getattr(props, "artist", "") or "").strip()
            if not artist:
                artist = str(getattr(props, "album_artist", "") or "").strip()
    except Exception:
        pass

    app = ""
    try:
        app = str(session.source_app_user_model_id or "").strip()
    except Exception:
        app = ""

    if not title and not artist:
        # Ignore empty sessions unless clearly active; avoids phantom entries.
        if not playing:
            return None

    return {
        "title": title,
        "artist": artist,
        "playing": bool(playing),
        "app": app,
        "_paused": bool(paused),
        "_status": status,
    }


async def _get_now_playing_async() -> Optional[dict[str, Any]]:
    gsmtc_cls = _load_gsmtc()
    if gsmtc_cls is None:
        return None

    manager = await gsmtc_cls.request_async()
    if manager is None:
        return None

    sessions = []
    try:
        raw = manager.get_sessions()
        if raw:
            sessions = list(raw)
    except Exception:
        sessions = []

    # Some environments return no list but do return current session.
    if not sessions:
        try:
            current = manager.get_current_session()
            if current is not None:
                sessions = [current]
        except Exception:
            sessions = []

    if not sessions:
        return None

    candidates: list[dict[str, Any]] = []
    for s in sessions:
        try:
            item = await _read_session(s)
            if item:
                candidates.append(item)
        except Exception:
            continue

    if not candidates:
        return None

    # Prefer actively playing media first (e.g. Spotify playing over paused browser tab),
    # then paused media with metadata, then anything else.
    def _rank(item: dict[str, Any]) -> tuple[int, int, int]:
        app = str(item.get("app") or "").lower()
        is_spotify = 1 if "spotify" in app else 0
        is_playing = 1 if item.get("playing") else 0
        has_meta = 1 if (str(item.get("title") or "").strip() or str(item.get("artist") or "").strip()) else 0
        # playing dominates; Spotify is a small tie-breaker among playing sessions.
        return (is_playing, has_meta, is_spotify)

    candidates.sort(key=_rank, reverse=True)
    best = candidates[0]

    # If nothing is playing, don't force the pill into Now Playing mode.
    # (Server/UI can treat paused/no-active as idle.)
    if not best.get("playing"):
        # Keep metadata only when it's genuinely paused (optional), but prefer
        # not to surface stale paused browser tabs as active "now playing".
        # Return None so UI falls back to idle carousel.
        return None

    return {
        "title": str(best.get("title") or ""),
        "artist": str(best.get("artist") or ""),
        "playing": True,
        "app": str(best.get("app") or ""),
    }


def get_now_playing() -> Optional[dict[str, Any]]:
    """
    Return current Windows media playback metadata or None.

    Shape:
        {"title": str, "artist": str, "playing": bool, "app": str}
    """
    try:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop and loop.is_running():
            # Running loop in this thread (unlikely for Flask sync call); use a
            # dedicated thread to avoid "asyncio.run() cannot be called from a
            # running event loop".
            result: dict[str, Any] = {"value": None, "error": None}

            def _runner() -> None:
                try:
                    result["value"] = asyncio.run(_get_now_playing_async())
                except Exception as e:
                    result["error"] = e

            import threading

            t = threading.Thread(target=_runner, daemon=True)
            t.start()
            t.join(timeout=2.0)
            if t.is_alive():
                return None
            return result["value"]  # type: ignore[return-value]

        return asyncio.run(_get_now_playing_async())
    except Exception:
        return None


if __name__ == "__main__":
    # Manual smoke test: prints current media or None.
    print(get_now_playing())
