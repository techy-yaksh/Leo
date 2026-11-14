"""
==============================================================================
PHASE 1: MAIN APPLICATION ENTRY POINT & BASE FLOATING PILL LAUNCHER
==============================================================================
Restores the default launch state:
1. Base HUD: A compact, horizontal, Dynamic-Island-inspired pill (260x44) that is
   borderless, transparent, always-on-top and anchored to the TOP-CENTRE of the
   user's primary monitor. The pywebview window is exactly the pill size so the
   transparent area outside the pill is click-through (see install_pill_click_through).
2. Maximized HUD: The modern, dark-tech terminal dashboard (1280x800) is toggled
   via global hotkey F8 or UI controls.
3. Global Hotkeys: Registered via `keyboard` (and pynput fallback):
    - F8: Toggles between the collapsed pill and the Maximized HUD.
    - Right Alt: Push-to-Talk (Idle) or Instant Speech Interruption (Speaking).
"""

import sys
import os
import time
import ctypes
import threading
import pygame
import webview
from ctypes import wintypes

import config
from services import server_service
from services.state_service import state_machine, AssistantState
from services.audio_service import speak, set_audio_hud_hooks
from services.speech_service import (
    wake_word_listener,
    run_global_hotkeys_listener,
    set_speech_callbacks
)
from services.server_service import (
    run_flask,
    execute_intent,
    set_window_instance,
    toggle_ui_mode
)


def apply_win32_window_styles(window_instance: webview.Window) -> None:
    """Apply Win32 API styles to keep the Base HUD window seamlessly floating on top."""
    # Bounded retry: wait up to 10s for the native window handle to become available
    hwnd = 0
    start_time = time.time()
    while time.time() - start_time < 10.0:
        hwnd = _get_hwnd(window_instance)
        if hwnd:
            break
        time.sleep(0.2)

    try:
        if hwnd:
            user32 = ctypes.windll.user32
            # HWND_TOPMOST (-1), SWP_NOMOVE (0x0002) | SWP_NOSIZE (0x0001) | SWP_NOACTIVATE (0x0010)
            user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
            # Apply initial stadium pill shape (clips rectangular corners natively)
            server_service.update_native_window_shape(window_instance, is_expanded=False)
    except Exception as e:
        print(f"[Window Style Error]: {e}")


# ============================================================================
# PHASE 1: PILL CLICK-THROUGH (WM_NCHITTEST SUBCLASS)
# ----------------------------------------------------------------------------
# The pywebview window is exactly the size of the collapsed pill, but the pill
# is a capsule (stadium) shape, so the four corners of the window rectangle are
# fully transparent. Without handling, those transparent corners would still
# intercept desktop clicks. We subclass the Win32 window proc and answer
# WM_NCHITTEST with HTTRANSPARENT for any point that falls outside the capsule,
# letting the click pass through to whatever is behind the pill.
#
# This is only active while collapsed. When expanded the whole window is the
# dashboard and must stay fully interactive, so we chain straight to the
# original window proc (see server_service.is_expanded).
# ============================================================================
WM_NCHITTEST = 0x0084
HTTRANSPARENT = -1  # 0xFFFFFFFF as a signed LRESULT

# SUBCLASSPROC: (HWND hWnd, UINT uMsg, WPARAM wParam, LPARAM lParam, UINT_PTR uIdSubclass, DWORD_PTR dwRefData) -> LRESULT
_WNDPROC_TYPE = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t,
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
    ctypes.c_size_t,
    ctypes.c_size_t
)

# Keep a reference to the registered subclass so it is not garbage collected.
_PILL = {"wndproc": None, "hwnd": None}


def _get_hwnd(window_instance) -> int:
    """Best-effort retrieval of the native window handle from a pywebview window."""
    try:
        if window_instance:
            if hasattr(window_instance, 'native') and hasattr(window_instance.native, 'Handle'):
                return window_instance.native.Handle.ToInt64()
            if hasattr(window_instance, 'hwnd'):
                return window_instance.hwnd
    except Exception:
        pass
    return 0


def _point_in_capsule(cx: float, cy: float, w: float, h: float) -> bool:
    """Return True if the (client-space) point lies inside the capsule shape.

    The capsule is a rounded rectangle with radius h/2 (the pill's fully rounded
    ends). Points in the flat middle band are always inside; the two ends are
    tested as semicircles.
    """
    r = h / 2.0
    if r <= 0:
        return True
    if cx >= r and cx <= w - r:
        return True
    # Left end (cx < r) or right end (cx > w - r): distance to the cap centre.
    cap_x = r if cx < r else (w - r)
    dx = cx - cap_x
    dy = cy - h / 2.0
    return (dx * dx + dy * dy) <= r * r


def _pill_wndproc(hwnd, msg, wparam, lparam, uid_subclass, ref_data) -> int:
    if msg == WM_NCHITTEST and not server_service.is_expanded:
        # Cursor position in *screen* coordinates, packed as (x | y << 16).
        sx = lparam & 0xFFFF
        if sx >= 0x8000:
            sx -= 0x10000
        sy = (lparam >> 16) & 0xFFFF
        if sy >= 0x8000:
            sy -= 0x10000

        user32 = ctypes.windll.user32
        pt = wintypes.POINT(sx, sy)
        if user32.ScreenToClient(hwnd, ctypes.byref(pt)):
            rect = wintypes.RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                w = rect.right - rect.left
                h = rect.bottom - rect.top
                if w > 0 and h > 0 and not _point_in_capsule(pt.x, pt.y, w, h):
                    return HTTRANSPARENT
    return _DefSubclassProc(hwnd, msg, wparam, lparam)


def install_pill_click_through(window_instance: webview.Window) -> bool:
    """Subclass the pill window so its transparent corners do not capture clicks."""
    # Bounded retry: poll every 200ms up to 10s for the native handle
    hwnd = 0
    start_time = time.time()
    while time.time() - start_time < 10.0:
        hwnd = _get_hwnd(window_instance)
        if hwnd:
            break
        time.sleep(0.2)

    if not hwnd:
        print("[Pill Click-Through] Could not obtain window handle within 10s; skipping.")
        return False
    try:
        _PILL["wndproc"] = _WNDPROC_TYPE(_pill_wndproc)
        # SetWindowSubclass lives in comctl32.
        ok = ctypes.windll.comctl32.SetWindowSubclass(hwnd, _PILL["wndproc"], 1, 0)
        _PILL["hwnd"] = hwnd
        if ok:
            print("[Pill Click-Through] Installed (transparent corners pass through).")
            server_service.update_native_window_shape(window_instance, is_expanded=False)
        else:
            print("[Pill Click-Through] SetWindowSubclass returned 0; skipping.")
        return bool(ok)
    except Exception as e:
        print(f"[Pill Click-Through Error]: {e}")
        return False


# Configure ctypes prototypes (done once at import time).
# SetWindowSubclass / DefSubclassProc live in comctl32 (v6), not user32.
try:
    _user32 = ctypes.windll.user32
    _comctl32 = ctypes.windll.comctl32
    _comctl32.SetWindowSubclass.argtypes = [
        wintypes.HWND, _WNDPROC_TYPE, ctypes.c_size_t, ctypes.c_size_t
    ]
    _comctl32.SetWindowSubclass.restype = wintypes.BOOL
    _user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    _user32.ScreenToClient.restype = wintypes.BOOL
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL
    _DefSubclassProc = _comctl32.DefSubclassProc
    _DefSubclassProc.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    ]
    _DefSubclassProc.restype = ctypes.c_ssize_t
except Exception as _e:  # pragma: no cover - only reachable off-Windows
    _DefSubclassProc = None
    print(f"[Pill Click-Through] ctypes setup failed: {_e}")


def main() -> None:
    """Bootstrap and start all L.E.O. assistant sub-systems."""
    print("=" * 70)
    print("  L.E.O. CYBERNETIC DESKTOP ORCHESTRATOR // INITIALIZING  ")
    print(f"  Base State: Top-Centre Pill ({config.PILL_WIDTH}x{config.PILL_HEIGHT}) "
          f"| Hotkeys: [F8 -> Toggle HUD] [Right Alt -> PTT/Interrupt]")
    print(f"  AI Model: {config.GROQ_MODEL} | Vision: {config.GEMINI_MODEL}")
    print("=" * 70)

    # 1. Initialize Pygame Audio Mixer
    pygame.mixer.init()

    # 2. Launch background service daemons (Flask server, wake-word, global hotkeys)
    threading.Thread(target=run_flask, daemon=True).start()
    threading.Thread(target=wake_word_listener, kwargs={"speak_func": speak}, daemon=True).start()
    threading.Thread(target=run_global_hotkeys_listener, daemon=True).start()

    # ========================================================================
    # PHASE 1: COLLAPSED "DYNAMIC ISLAND" PILL GEOMETRY (top-centre)
    # ========================================================================
    pill_x, pill_y = 100, config.PILL_TOP_MARGIN
    try:
        user32 = ctypes.windll.user32
        screen_w = user32.GetSystemMetrics(0)  # SM_CXSCREEN: logical width of primary monitor
        screen_h = user32.GetSystemMetrics(1)  # SM_CYSCREEN: logical height of primary monitor
        pill_x = max(0, (screen_w - config.PILL_WIDTH) // 2)  # horizontally centre
        pill_y = max(0, config.PILL_TOP_MARGIN)               # small top margin
    except Exception as e:
        print(f"[Screen Metrics Warning]: {e}")

    # Create the floating base HUD pill window
    window_instance = webview.create_window(
        title="L.E.O. HUD",
        url=f"http://{config.FLASK_HOST}:{config.FLASK_PORT}/hud",
        width=config.PILL_WIDTH,
        height=config.PILL_HEIGHT,
        min_size=(config.PILL_WIDTH, config.PILL_HEIGHT),
        x=pill_x,
        y=pill_y,
        resizable=True,
        frameless=True,
        transparent=True,
        on_top=True,
        easy_drag=True,
        background_color='#000000'
    )

    # Connect active window reference and default coordinates to services
    set_window_instance(window_instance, default_coords=(pill_x, pill_y))
    set_audio_hud_hooks(window=window_instance)
    set_speech_callbacks(
        command_callback=execute_intent,
        toggle_ui_callback=toggle_ui_mode,
        window=window_instance
    )

    # State Machine UI broadcast listener
    def on_state_changed(old_state: AssistantState, new_state: AssistantState, reason: str) -> None:
        if window_instance:
            try:
                window_instance.evaluate_js(
                    f"window.setHudState && window.setHudState('{new_state.value}');"
                )
            except Exception:
                pass

    state_machine.subscribe(on_state_changed)

    # Apply Win32 Topmost in background thread
    threading.Thread(target=apply_win32_window_styles, args=(window_instance,), daemon=True).start()

    # Install pill click-through (transparent corners do not capture desktop clicks)
    threading.Thread(target=install_pill_click_through, args=(window_instance,), daemon=True).start()

    # Start pywebview main event loop
    try:
        webview.start(gui='edgechromium')
    except Exception:
        webview.start()


if __name__ == '__main__':
    main()
