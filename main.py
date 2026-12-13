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
    - F12: Push-to-Talk (Idle) or Instant Speech Interruption (Speaking).
"""

import sys
import os
import time
import atexit
import ctypes
import threading
import pygame
import webview
from ctypes import wintypes

import config
from services import server_service
from services.hud_events import publish_hud_event
from services.state_service import state_machine, AssistantState
from services.audio_service import speak, set_audio_hud_hooks, prewarm_starter_cues
from services.speech_service import (
    wake_word_listener,
    run_global_hotkeys_listener,
    set_speech_callbacks,
    shutdown_voice
)
from services.server_service import (
    run_flask,
    execute_intent,
    set_window_instance,
    toggle_ui_mode
)


# ============================================================================
# PHASE 1: PILL CLICK-THROUGH & NATIVE WINDOW CONFIGURATION
# ----------------------------------------------------------------------------
# The pywebview window is sized to the collapsed pill, but the pill is a
# stadium/capsule shape, so the four corners of the window rectangle are
# transparent. Without subclassing, those transparent corners intercept
# desktop clicks. We subclass the Win32 window proc on the window's UI thread
# and answer WM_NCHITTEST with HTTRANSPARENT for any point that falls outside
# the capsule, letting clicks pass through to whatever is behind the pill.
#
# When expanded, the whole window is the interactive dashboard, so we chain
# straight to the default subclass window procedure.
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

# Keep reference to the registered subclass so it is not garbage collected
_PILL = {"wndproc": None, "hwnd": None, "installed": False}

# Configure ctypes prototypes once at import time
try:
    _user32 = ctypes.windll.user32
    _comctl32 = ctypes.windll.comctl32

    _comctl32.SetWindowSubclass.argtypes = [
        wintypes.HWND, _WNDPROC_TYPE, ctypes.c_size_t, ctypes.c_size_t
    ]
    _comctl32.SetWindowSubclass.restype = wintypes.BOOL

    _comctl32.DefSubclassProc.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    ]
    _comctl32.DefSubclassProc.restype = ctypes.c_ssize_t

    _user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    _user32.ScreenToClient.restype = wintypes.BOOL

    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL

    _user32.SetWindowPos.argtypes = [
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT
    ]
    _user32.SetWindowPos.restype = wintypes.BOOL

    _DefSubclassProc = _comctl32.DefSubclassProc
except Exception as _e:  # pragma: no cover
    _DefSubclassProc = None
    print(f"[Pill Click-Through] ctypes setup failed: {_e}")


def _get_hwnd(window_instance) -> int:
    """Best-effort retrieval of the native window handle from a pywebview window."""
    try:
        if window_instance:
            if hasattr(window_instance, 'native') and window_instance.native and hasattr(window_instance.native, 'Handle'):
                return window_instance.native.Handle.ToInt64()
            if hasattr(window_instance, 'hwnd'):
                return window_instance.hwnd
    except Exception:
        pass
    return 0


def _point_in_capsule(cx: float, cy: float, w: float, h: float) -> bool:
    """Return True if the (client-space) point lies inside the capsule shape."""
    r = h / 2.0
    if r <= 0:
        return True
    if cx >= r and cx <= w - r:
        return True
    cap_x = r if cx < r else (w - r)
    dx = cx - cap_x
    dy = cy - h / 2.0
    return (dx * dx + dy * dy) <= r * r


def _pill_wndproc(hwnd, msg, wparam, lparam, uid_subclass, ref_data) -> int:
    try:
        if msg == WM_NCHITTEST and not server_service.is_expanded:
            # Cursor position in *screen* coordinates, packed as (x | y << 16).
            sx = lparam & 0xFFFF
            if sx >= 0x8000:
                sx -= 0x10000
            sy = (lparam >> 16) & 0xFFFF
            if sy >= 0x8000:
                sy -= 0x10000

            pt = wintypes.POINT(sx, sy)
            if _user32.ScreenToClient(hwnd, ctypes.byref(pt)):
                rect = wintypes.RECT()
                if _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                    w = rect.right - rect.left
                    h = rect.bottom - rect.top
                    if w > 0 and h > 0 and not _point_in_capsule(pt.x, pt.y, w, h):
                        return HTTRANSPARENT
    except Exception:
        pass
    return _DefSubclassProc(hwnd, msg, wparam, lparam)


def setup_pill_window(window_instance: webview.Window) -> bool:
    """
    Idempotent, UI-thread-safe configuration of the pill window:
    1. HWND_TOPMOST style via SetWindowPos
    2. Click-through WM_NCHITTEST subclass via SetWindowSubclass (must be on UI thread)
    3. Stadium shape clipping via SetWindowRgn
    """
    if _PILL.get("installed"):
        return True

    hwnd = _get_hwnd(window_instance)
    if not hwnd:
        return False

    def _apply_native():
        if _PILL.get("installed"):
            return
        try:
            # 1. Set HWND_TOPMOST (-1), SWP_NOMOVE (0x0002) | SWP_NOSIZE (0x0001) | SWP_NOACTIVATE (0x0010)
            _user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)

            # 2. Install WM_NCHITTEST subclass (must run on UI thread)
            _PILL["wndproc"] = _WNDPROC_TYPE(_pill_wndproc)
            ok = _comctl32.SetWindowSubclass(hwnd, _PILL["wndproc"], 1, 0)
            _PILL["hwnd"] = hwnd
            if ok:
                _PILL["installed"] = True
                print("[Pill Click-Through] Installed (transparent corners pass through).")
            else:
                print(f"[Pill Click-Through] SetWindowSubclass returned {ok}.")

            # 3. Apply initial stadium shape
            server_service.update_native_window_shape(window_instance, is_expanded=False)
        except Exception as ex:
            print(f"[Window Setup Error]: {ex}")

    # Marshal to WinForms UI thread when running on a background thread
    if hasattr(window_instance, 'native') and window_instance.native and hasattr(window_instance.native, 'Invoke'):
        try:
            import clr
            clr.AddReference('System')
            from System import Action
            window_instance.native.Invoke(Action(_apply_native))
            return bool(_PILL.get("installed"))
        except Exception as ex:
            print(f"[UI Thread Dispatch Warning]: {ex}")

    # Fallback direct call if already on UI thread or Invoke unavailable
    _apply_native()
    return bool(_PILL.get("installed"))


def apply_win32_window_styles(window_instance: webview.Window) -> None:
    """Bounded retry loop ensuring window styles and click-through are installed."""
    start_time = time.time()
    while time.time() - start_time < 10.0:
        if _PILL.get("installed"):
            break
        hwnd = _get_hwnd(window_instance)
        if hwnd:
            setup_pill_window(window_instance)
            if _PILL.get("installed"):
                break
        time.sleep(0.2)


def install_pill_click_through(window_instance: webview.Window) -> bool:
    """Wrapper for click-through installation (delegates to setup_pill_window)."""
    return setup_pill_window(window_instance)


def main() -> None:
    """Bootstrap and start all L.E.O. assistant sub-systems."""
    print("=" * 70)
    print("  L.E.O. CYBERNETIC DESKTOP ORCHESTRATOR // INITIALIZING  ")
    print(f"  Base State: Top-Centre Pill ({config.PILL_WIDTH}x{config.PILL_HEIGHT}) "
          f"| Hotkeys: [F8 -> Toggle HUD] [F12 -> PTT/Interrupt]")
    print(f"  AI Model: {config.GROQ_MODEL} | Vision: {config.GEMINI_MODEL}")
    print("=" * 70)

    # 1. Initialize Pygame Audio Mixer
    pygame.mixer.init()

    # 2. Launch background service daemons (Flask server, voice input, hotkeys)
    threading.Thread(target=run_flask, daemon=True).start()

    # Stage V1/V1.2: voice input is Push-to-Talk only by default (hold F12).
    # The always-on wake-word listener is preserved but started ONLY when
    # WAKE_WORD_ENABLED is set, so it never captures the microphone otherwise.
    if config.WAKE_WORD_ENABLED:
        threading.Thread(target=wake_word_listener, kwargs={"speak_func": speak}, daemon=True).start()
        print("[Voice] Wake-word listener ENABLED (always-on detection).")
    else:
        print("[Voice] Wake-word listener DISABLED (Push-to-Talk only: hold F12).")

    threading.Thread(target=run_global_hotkeys_listener, daemon=True).start()

    # Option B: pre-cache the short JARVIS acknowledgment cues in RAM
    # (background thread; graceful no-op if offline or persona is neutral).
    prewarm_starter_cues()

    # Ensure the PTT microphone stream is released on every exit path
    # (including the Tauri-shell early return below).
    atexit.register(shutdown_voice)

    # DI-6: single reminder scheduler daemon (recovers overdue on boot).
    server_service.productivity_service.start_scheduler()

    # Island HUD Phase 1: deadline countdown watcher + clipboard ring capture.
    # Started here (not at import) so tests and headless runs stay side-effect free.
    server_service.deadline_service.start_watcher()
    server_service.clipboard_service.start_monitor()

    # ========================================================================
    # STAGE 2A: TAURI SHELL MODE
    # ------------------------------------------------------------------------
    # When launched by the Tauri shell (LEO_TAURI_SHELL=1, set on the spawned
    # child), Python runs every service above but does NOT create its own
    # pywebview window — the Tauri window is the sole desktop UI host. All
    # service callbacks are registered with window=None; every pywebview
    # touchpoint guards on window truthiness, so push updates degrade to
    # no-ops until they are migrated (Stage 2B). The legacy path below is
    # completely unchanged for normal launches.
    # ========================================================================
    if os.environ.get("LEO_TAURI_SHELL") == "1":
        print("[Tauri Shell Mode] pywebview window suppressed; services active.")
        set_window_instance(None, default_coords=(0, 0))
        set_audio_hud_hooks(window=None)
        set_speech_callbacks(
            command_callback=execute_intent,
            toggle_ui_callback=toggle_ui_mode,
            window=None
        )

        # Stage 2B: in shell mode, state broadcasts go through the Flask event
        # bridge (/hud_events SSE) instead of pywebview evaluate_js. The legacy
        # subscriber below remains untouched for normal launches.
        def on_state_changed_tauri(old_state: AssistantState, new_state: AssistantState, reason: str) -> None:
            publish_hud_event("state", {"state": new_state.value})

        state_machine.subscribe(on_state_changed_tauri)

        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
        return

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

    # Event-driven configuration as soon as native window is shown
    window_instance.events.shown += lambda: setup_pill_window(window_instance)

    # Background retry fallback ensuring styles and click-through are installed
    threading.Thread(target=apply_win32_window_styles, args=(window_instance,), daemon=True).start()

    # Start pywebview main event loop
    try:
        webview.start(gui='edgechromium')
    except Exception:
        webview.start()
    finally:
        # Stage V1: release the microphone / PTT resources on shutdown.
        shutdown_voice()


if __name__ == '__main__':
    main()
