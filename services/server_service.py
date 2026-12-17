"""
==============================================================================
SERVER ROUTING, UI GEOMETRY TOGGLE, AND INTENT DISPATCHER
==============================================================================
Provides Flask REST and SSE endpoints, coordinates the UI geometry toggle between
the Base Floating Logo (150x150) and the Maximized/Expanded HUD, and manages intent execution.
"""

import os
import sys
import json
import uuid
import time
import queue
import string
import asyncio
import platform
import tempfile
import threading
import logging
import ctypes
from typing import Any, Generator, Optional

from flask import Flask, render_template, request, jsonify, Response
import edge_tts
import pygame
import psutil

import config
from services.state_service import state_machine, AssistantState
from services.hud_events import register_subscriber, unregister_subscriber, subscriber_count, publish_hud_event
from services.agent_service import process_agent_command, process_agent_command_stream
from services import agent_service
from services import chat_store
from services.audio_service import speak, SpeechSession, extract_complete_sentences, summarize_for_speech
from services.vision_service import capture_screen_b64, analyze_screen_with_gemini
from services import quick_action_service
from services import productivity_service
from services import settings_service
from services import pill_media_service
from services import deadline_service
from services import clipboard_service
from services import hud_store

# Suppress Werkzeug HTTP request logging
logging.getLogger('werkzeug').setLevel(logging.ERROR)

# Initialize Flask application pointing to project base directory.
# Static assets (Workspace CSS/JS) live in <base>/static and are served at
# /static/<path> so workspace.html stays a small, cacheable shell.
app = Flask(
    __name__,
    template_folder=str(config.BASE_DIR),
    static_folder=str(config.BASE_DIR / "static"),
    static_url_path="/static",
)

# Window handle and UI expansion state
window_instance: Any = None
is_expanded: bool = False
last_toggle_time: float = 0.0

# Explicit "read it all aloud" requests override expanded-mode summary speech.
_READ_ALL_PHRASES = (
    "read it all", "read everything", "read aloud", "dictate the whole",
    "read the whole", "read it out", "speak the whole",
)
corner_coords: tuple[int, int] = (0, 0)


def set_window_instance(window: Any, default_coords: tuple[int, int] = (0, 0)) -> None:
    """Register the pywebview window instance and baseline screen coordinates."""
    global window_instance, corner_coords
    window_instance = window
    corner_coords = default_coords


# ============================================================================
# PHASE 1.1 & 1.2: UI GEOMETRY TOGGLE (COLLAPSED PILL <-> MAXIMIZED HUD)
# ============================================================================

def _primary_screen_size() -> tuple[int, int]:
    """Return the (width, height) of the primary monitor in logical pixels."""
    try:
        import ctypes
        user32 = ctypes.windll.user32
        # SM_CXSCREEN = 0, SM_CYSCREEN = 1 (primary monitor)
        return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    except Exception:
        return 1920, 1080  # sensible fallback


def _collapsed_geometry() -> tuple[int, int]:
    """Return the (x, y) top-left for the collapsed pill: top-centre of the screen."""
    screen_w, _ = _primary_screen_size()
    x = max(0, (screen_w - config.PILL_WIDTH) // 2)
    y = max(0, config.PILL_TOP_MARGIN)
    return x, y


def _expanded_geometry() -> tuple[int, int]:
    """Return the (x, y) top-left for the expanded interface: top-centred, directly beneath the pill."""
    screen_w, _ = _primary_screen_size()
    x = max(0, (screen_w - config.EXPANDED_WIDTH) // 2)
    y = max(0, config.PILL_TOP_MARGIN)
    return x, y


def update_native_window_shape(window: Any, is_expanded: bool) -> None:
    """
    Physically carves the native Win32 window into a genuine stadium shape using SetWindowRgn:
    - Collapsed: A perfect stadium/capsule where the corner ellipse diameter equals the physical height.
      Completely eliminates rectangular window corners, edges, and borders at the OS level.
    - Expanded: A clean rounded rectangle matching the drop-down interface.
    """
    if not window:
        return
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        dwmapi = ctypes.windll.dwmapi

        # Prototype setup
        gdi32.CreateRoundRectRgn.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int
        ]
        gdi32.CreateRoundRectRgn.restype = wintypes.HRGN
        user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
        user32.SetWindowRgn.restype = ctypes.c_int
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        dwmapi.DwmSetWindowAttribute.argtypes = [
            wintypes.HWND, wintypes.DWORD, wintypes.LPCVOID, wintypes.DWORD
        ]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

        hwnd = None
        try:
            if hasattr(window, 'native') and window.native and hasattr(window.native, 'Handle'):
                hwnd = window.native.Handle.ToInt64()
            elif hasattr(window, 'hwnd'):
                hwnd = window.hwnd
        except Exception:
            hwnd = None

        if not hwnd:
            return

        # 1. Suppress Windows 11 DWM default rectangular frame and accent border
        DWMWA_WINDOW_CORNER_PREFERENCE = 33
        DWMWCP_DONOTROUND = wintypes.DWORD(1)
        dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_WINDOW_CORNER_PREFERENCE,
            ctypes.byref(DWMWCP_DONOTROUND), ctypes.sizeof(DWMWCP_DONOTROUND)
        )
        DWMWA_BORDER_COLOR = 34
        DWMWA_COLOR_NONE = wintypes.DWORD(0xFFFFFFFE)
        dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_BORDER_COLOR,
            ctypes.byref(DWMWA_COLOR_NONE), ctypes.sizeof(DWMWA_COLOR_NONE)
        )

        # 2. Get exact physical window dimensions
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return
        phys_w = rect.right - rect.left
        phys_h = rect.bottom - rect.top

        if phys_w <= 0 or phys_h <= 0:
            return

        if not is_expanded:
            # Semicircular ends: ellipse width & height = physical height (phys_w + 1 for GDI endpoint)
            hrgn = gdi32.CreateRoundRectRgn(0, 0, phys_w + 1, phys_h + 1, phys_h, phys_h)
        else:
            # Expanded card: rounded rectangle with 32px corner diameter (16px radius)
            hrgn = gdi32.CreateRoundRectRgn(0, 0, phys_w + 1, phys_h + 1, 32, 32)

        if hrgn:
            user32.SetWindowRgn(hwnd, hrgn, True)
    except Exception as e:
        print(f"[Native Window Region Error]: {e}")


def toggle_ui_mode(force_state: Optional[bool] = None) -> bool:
    """
    Toggles the window geometry and visibility between:
    - Base State: Compact horizontal pill (PILL_WIDTH x PILL_HEIGHT) at the top-centre.
    - Expanded Interface: Conversational drop-down (EXPANDED_WIDTH x EXPANDED_HEIGHT),
      opening directly beneath the pill anchor at top-centre.
    Called via global hotkey F8 or frontend button.
    """
    global window_instance, is_expanded, last_toggle_time, corner_coords
    now = time.time()
    if now - last_toggle_time < 0.25:
        return is_expanded
    last_toggle_time = now

    if force_state is not None:
        is_expanded = force_state
    else:
        is_expanded = not is_expanded

    if window_instance:
        try:
            time.sleep(0.05)
            if is_expanded:
                x, y = _expanded_geometry()
                print(f"[UI Geometry] Expanding to Conversational Interface "
                      f"({config.EXPANDED_WIDTH}x{config.EXPANDED_HEIGHT} @ {x},{y})...")
                # Resize first (keeps top-left), then move to the top-centred position.
                window_instance.resize(config.EXPANDED_WIDTH, config.EXPANDED_HEIGHT)
                window_instance.move(x, y)
                update_native_window_shape(window_instance, is_expanded=True)
                # Notify frontend JS to display the terminal panel
                window_instance.evaluate_js("window.onBackendToggleExpand && window.onBackendToggleExpand(true);")
            else:
                x, y = _collapsed_geometry()
                print(f"[UI Geometry] Collapsing to Top-Centre Pill "
                      f"({config.PILL_WIDTH}x{config.PILL_HEIGHT} @ {x},{y})...")
                # Resize first (keeps top-left), then move to the top-centre position.
                window_instance.resize(config.PILL_WIDTH, config.PILL_HEIGHT)
                window_instance.move(x, y)
                update_native_window_shape(window_instance, is_expanded=False)
                # Notify frontend JS to display the floating pill view
                window_instance.evaluate_js("window.onBackendToggleExpand && window.onBackendToggleExpand(false);")
            corner_coords = (x, y)
        except Exception as e:
            print(f"[UI Resize Error]: {e}")
    else:
        # Stage 2C: Tauri mode (window_instance is None) — Python remains the
        # state/debounce authority but delegates native geometry to the shell.
        # The shell watches /hud_events for hud_toggle intent and applies the
        # verified native expand/collapse behavior. Publish is non-blocking
        # and a no-op when the shell's SSE client is not connected.
        publish_hud_event(
            "hud_toggle",
            {
                "expanded": is_expanded,
                "collapsed": {"w": config.PILL_WIDTH, "h": config.PILL_HEIGHT, "top": config.PILL_TOP_MARGIN},
                "expanded_geom": {"w": config.EXPANDED_WIDTH, "h": config.EXPANDED_HEIGHT, "top": config.PILL_TOP_MARGIN},
            },
        )

    return is_expanded


def _load_session_context(session_id: str) -> None:
    """Load a persisted thread into agent_service conversational memory.

    Called BEFORE the current user turn is appended to the store, so the
    streaming pipeline (which appends the incoming user input itself) never
    sees a duplicated turn."""
    try:
        agent_service.load_conversation_context(chat_store.get_messages(session_id))
    except Exception as e:
        print(f"[Chat Store] context load failed: {e}")


def _record_turn(session_id: str, role: str, content: str, source: str) -> None:
    """Persist one chat turn and fan it out live via /hud_events."""
    if not content or not str(content).strip():
        return
    try:
        msg = chat_store.append_message(session_id, role, str(content))
        publish_hud_event("chat_message", {
            "session_id": session_id,
            "role": role,
            "content": str(content),
            "source": source,
            "created_at": msg.get("created_at"),
        })
    except Exception as e:
        print(f"[Chat Store] persist failed ({role}): {e}")


def _named_sse_frame(event: dict) -> str:
    """Render one agent event as a named SSE frame for the Workbench parser.

    Mapping (Workbench reads named events with {text|tool|message} payloads):
      token      -> event: token     {"text": ...}
      status     -> event: thinking  {}
      tool_start -> event: action    {"tool": ...}
      model      -> event: model     {attempted_model, active_model, ...}
      final      -> nothing (done frame is emitted once, after the stream)
    """
    etype = event.get("type")
    data = event.get("data")
    if etype == "token":
        payload = {"text": data}
        name = "token"
    elif etype == "status":
        payload = {}
        name = "thinking"
    elif etype == "tool_start":
        label = str(data or "")
        tool = label.replace("Executing system tool: ", "").strip(" .") or "tool"
        payload = {"tool": tool}
        name = "action"
    elif etype == "model":
        return f"event: model\ndata: {json.dumps(data or {})}\n\n"
    else:
        return ""
    return f"event: {name}\ndata: {json.dumps(payload)}\n\n"


def execute_intent(user_text: str, expanded: Optional[bool] = None, speak_response: bool = True,
                   mutate_state: bool = True, surface: str = "pill",
                   profile_id: Optional[str] = None) -> str:
    """Core intent dispatcher: routes commands to agent reasoning, audio speech, or local lifecycle actions.

    expanded: HUD state for this turn (True = 1280x800 expanded, structured
    answers + summary-only speech). None falls back to the live window state.
    speak_response: False suppresses TTS (Workspace silent-by-default); the
    shutdown goodbye is always spoken as part of the exit UX.
    mutate_state: False keeps the global Island Pill HUD state untouched
    (Workspace turns are independent and must not hijack THINKING/SPEAKING).
    surface: routing surface ("pill" | "workspace") that selects the
    provider/model/fallback chain used by the agent.
    profile_id: optional preferred API profile (Workbench model selector).
    """
    global window_instance, is_expanded
    if expanded is None:
        expanded = is_expanded
    read_all = any(p in user_text.lower() for p in _READ_ALL_PHRASES)
    if not user_text:
        if mutate_state:
            state_machine.transition_to(AssistantState.IDLE, "empty_command")
        return ""

    clean_text = user_text.translate(str.maketrans('', '', string.punctuation)).lower().strip()
    print(f"\n[Command Received]: {clean_text}")
    productivity_service.log_activity("command", "Command received")

    if mutate_state:
        state_machine.update_dialogue(user_text=user_text, leo_text="Analyzing...")
        state_machine.transition_to(AssistantState.PROCESSING, "intent_dispatched")

    # Standby command handling
    if "sleep" in clean_text or "go to sleep" in clean_text:
        response_text = "Entering standby mode."
        if mutate_state:
            state_machine.update_dialogue(leo_text=response_text)
        if speak_response:
            speak(response_text, non_blocking=True)
        return response_text

    # Immediate shutdown command handling
    if any(k in clean_text for k in ["exit", "quit", "power down"]):
        response_text = "Powering down system. Goodbye."
        if mutate_state:
            state_machine.update_dialogue(leo_text=response_text)

        def _fast_goodbye() -> None:
            try:
                unique_file = os.path.join(tempfile.gettempdir(), f"leo_bye_{uuid.uuid4().hex[:6]}.mp3")
                asyncio.run(
                    edge_tts.Communicate(
                        "Powering down system. Goodbye.",
                        config.TTS_VOICE, rate=config.TTS_RATE, pitch=config.TTS_PITCH
                    ).save(unique_file)
                )
                pygame.mixer.music.load(unique_file)
                pygame.mixer.music.play()

                while pygame.mixer.music.get_busy():
                    pygame.time.Clock().tick(15)

                pygame.mixer.music.unload()
            except Exception:
                pass
            finally:
                # Stage 2D: tell the Tauri shell to exit cleanly (it owns window
                # teardown and kills its owned child via the Job Object). Legacy
                # destroy below is preserved. Publish is non-blocking.
                publish_hud_event("hud_exit", {})
                if window_instance:
                    try:
                        window_instance.destroy()
                    except Exception:
                        pass
                time.sleep(0.5)
                os._exit(0)

        threading.Thread(target=_fast_goodbye, daemon=True).start()
        return response_text

    # PHASE 4: Direct Screen Vision Trigger
    vision_triggers = ["what is on my screen", "analyze screen", "look at screen", "read screen", "look at this"]
    if any(k in clean_text for k in vision_triggers):
        if not config.VISION_ENABLED:
            response_text = (
                "Vision analysis is disabled, Sir. Enable it from the Mothership Control Panel."
                if expanded else "Vision analysis is disabled. Enable it in the Control Panel."
            )
            if mutate_state:
                state_machine.update_dialogue(leo_text=response_text)
            if speak_response:
                speak(response_text, non_blocking=True)
            return response_text
        if mutate_state:
            state_machine.update_dialogue(leo_text="Capturing display via MSS and analyzing with Gemini 3.8 Flash...")
        b64_img = capture_screen_b64()
        response_text = analyze_screen_with_gemini(user_text, b64_img=b64_img, is_expanded=expanded)
        if mutate_state:
            state_machine.update_dialogue(leo_text=response_text)
        spoken = summarize_for_speech(response_text) if (expanded and not read_all and config.AUTO_SUMMARY_SPEECH) else response_text
        if speak_response:
            speak(spoken, non_blocking=True)
        return response_text

    # Execute intelligent command via the surface-routed provider
    print(f"[Orchestrator] Dispatching to {surface} agent: \"{user_text}\"")
    response_text = process_agent_command(user_text, is_expanded=expanded,
                                          surface=surface, profile_id=profile_id)
    print(f"[Orchestrator] Agent generated response ({len(response_text)} chars): \"{response_text[:80]}...\"")

    if mutate_state:
        state_machine.update_dialogue(leo_text=response_text)
    print("[Orchestrator] Routing response to Speech/Audio engine...")
    spoken = summarize_for_speech(response_text) if (expanded and not read_all and config.AUTO_SUMMARY_SPEECH) else response_text
    if speak_response:
        speak(spoken, non_blocking=True)

    return response_text


# ==============================================================================
# FLASK ROUTE DEFINITIONS
# ==============================================================================

@app.route('/process_command', methods=['POST'])
def process_command():
    """Endpoint for user text commands sent from the terminal interface.

    Persists the exchange to the active/selected chat thread and publishes
    chat_message events so the Workspace stays in sync with voice turns.
    """
    data = request.json or {}
    user_text = data.get('command', '').strip()
    source = (data.get('source') or 'pill').strip()
    explicit_session = data.get('session_id')
    # Workspace turns and explicit thread selections are persisted; Island Pill
    # voice chatter stays on the Pill and never pollutes Workspace threads.
    sync_chat = source == 'workspace' or bool(explicit_session)
    session_id = explicit_session or (
        chat_store.get_or_create_active_session()['id'] if sync_chat else None
    )
    speak_flag = bool(data.get('speak', source != 'workspace'))
    expanded = True if source == 'workspace' else None

    if sync_chat:
        _load_session_context(session_id)
        _record_turn(session_id, 'user', user_text, source)
    # Workspace runs on its own track: never mutate the Island Pill HUD state.
    response = execute_intent(
        user_text,
        expanded=expanded,
        speak_response=speak_flag,
        mutate_state=source != 'workspace',
        surface='workspace' if source == 'workspace' else 'pill',
    )
    if sync_chat:
        _record_turn(session_id, 'assistant', response or '', source)
    return jsonify({"response": response, "session_id": session_id})


@app.route('/ptt_start', methods=['POST'])
def ptt_start():
    """F12 keydown from the focused HUD window -> start push-to-talk.

    Complements the global keyboard/pynput hooks, which some Windows setups
    swallow while the pywebview window has focus. handle_ptt_press() is
    idempotent, so a double trigger (hook + focused window) is harmless.
    """
    from services.speech_service import handle_ptt_press
    threading.Thread(target=handle_ptt_press, daemon=True).start()
    return jsonify({"ok": True})


@app.route('/ptt_stop', methods=['POST'])
def ptt_stop():
    """F12 keyup from the focused HUD window -> stop push-to-talk."""
    from services.speech_service import handle_ptt_release
    threading.Thread(target=handle_ptt_release, daemon=True).start()
    return jsonify({"ok": True})


@app.route('/stream_command', methods=['POST'])
def stream_command():
    """Server-Sent Events (SSE) streaming endpoint for instantaneous, token-by-token replies.

    Workspace integration (source="workspace"):
    - forces expanded=True structured formatting,
    - suppresses TTS unless {"speak": true} is explicitly passed,
    - persists user + final assistant turns to the selected chat thread,
    - publishes chat_message on /hud_events so voice turns from the Island
      Pill appear live in the Workspace (and vice versa).
    """
    data = request.json or {}
    user_text = data.get('command', '').strip()

    if not user_text:
        return jsonify({"error": "No command provided"}), 400

    source = (data.get('source') or 'pill').strip()
    explicit_session = data.get('session_id')
    # Island Pill inline chat opts into thread persistence with persist=True.
    persist_flag = bool(data.get('persist'))
    # Only Workspace turns (or an explicitly selected/persisted thread) touch chat_store.
    sync_chat = source == 'workspace' or bool(explicit_session) or persist_flag
    session_id = explicit_session or (
        chat_store.get_or_create_active_session()['id'] if sync_chat else None
    )
    # Workspace runs independently: it must not hijack the Island Pill HUD state.
    mutate_state = source != 'workspace'
    speak_flag = bool(data.get('speak', source != 'workspace'))

    # HUD state for this turn: workspace is always structured/expanded; the
    # pill uses its explicit flag or the live native window state (F8).
    expanded_flag = data.get('expanded')
    if source == 'workspace':
        expanded = True
    else:
        expanded = bool(is_expanded if expanded_flag is None else expanded_flag)
    # Neural Workbench model selector: optional preferred profile id.
    profile_id = (str(data.get('profile_id') or '').strip() or None)
    read_all = any(p in user_text.lower() for p in _READ_ALL_PHRASES)
    # Workspace speak:true reads the full reply (no summary truncation).
    summary_only = (
        expanded and not read_all and config.AUTO_SUMMARY_SPEECH and source != 'workspace'
    )

    clean_text = user_text.translate(str.maketrans('', '', string.punctuation)).lower().strip()

    # Intercept exit or sleep commands without streaming
    if any(k in clean_text for k in ["exit", "quit", "power down", "sleep", "go to sleep"]):
        if sync_chat:
            _load_session_context(session_id)
            _record_turn(session_id, 'user', user_text, source)
        resp = execute_intent(
            user_text, expanded=expanded, speak_response=speak_flag,
            mutate_state=mutate_state,
            surface='workspace' if source == 'workspace' else 'pill',
            profile_id=profile_id,
        )
        if sync_chat:
            _record_turn(session_id, 'assistant', resp or '', source)
        def single_event():
            payload = {'type': 'final', 'data': resp}
            yield f"data: {json.dumps(payload)}\n\n"
            yield f"event: done\ndata: {json.dumps({'full_text': resp or ''})}\n\n"
        return Response(single_event(), mimetype='text/event-stream')

    def generate_events() -> Generator[str, None, None]:
        if mutate_state:
            state_machine.transition_to(AssistantState.PROCESSING, "sse_stream_started")
            state_machine.update_dialogue(user_text=user_text, leo_text="")

        # Chat thread sync: load prior turns into agent memory BEFORE the
        # current user turn is persisted (the agent appends the input itself).
        if sync_chat:
            _load_session_context(session_id)
            _record_turn(session_id, 'user', user_text, source)

        # STAGE C2: Streaming TTS. Begin speaking as soon as the first complete
        # sentence arrives instead of waiting for the entire LLM response. The
        # dormant Phase 2.1 SpeechSession is now the production speech path for
        # streamed responses; one-shot speak() remains for intercepts/vision.
        full_response_parts: list[str] = []
        sentence_buffer = ""
        tts_session: Optional[SpeechSession] = None
        t_cmd = time.monotonic()
        t_first_token: Optional[float] = None
        t_first_sentence: Optional[float] = None
        t_gen_done: Optional[float] = None
        # True until the first chunk of THIS response has been handed to TTS;
        # lets extract_complete_sentences() split chunk 0 on early clause
        # boundaries (>= 24 chars) for faster first-audio latency.
        first_chunk_pending = True

        def _lat_log(event: str, t0: float) -> None:
            print(f"[TTS Latency] {event}: +{(time.monotonic() - t0) * 1000:.0f}ms")

        def _feed_sentence(sentence: str) -> None:
            nonlocal tts_session, t_first_sentence
            if not speak_flag:
                return  # Workspace silent-by-default: never construct a TTS session.
            if tts_session is None:
                # C3.3a: propagate command-receipt timestamp for [TTS Latency].
                tts_session = SpeechSession(t_ref=t_cmd, summary_only=summary_only)
                _lat_log("speech session created", t_cmd)
            if t_first_sentence is None:
                t_first_sentence = time.monotonic()
                _lat_log("first sentence identified", t_cmd)
            tts_session.feed(sentence)

        try:
            for event in process_agent_command_stream(
                user_text,
                is_expanded=expanded,
                surface='workspace' if source == 'workspace' else 'pill',
                profile_id=profile_id,
            ):
                if event["type"] == "token":
                    if t_first_token is None:
                        t_first_token = time.monotonic()
                        _lat_log("first LLM token", t_cmd)
                    full_response_parts.append(event["data"])
                    current_accumulated = "".join(full_response_parts)
                    if mutate_state:
                        state_machine.update_dialogue(leo_text=current_accumulated)

                    # Accumulate and feed complete sentences as they arrive.
                    sentence_buffer += event["data"]
                    new_sentences, sentence_buffer = extract_complete_sentences(
                        sentence_buffer, first_chunk=first_chunk_pending
                    )
                    for s in new_sentences:
                        first_chunk_pending = False
                        _feed_sentence(s)

                # Dual emission: unnamed `data:` frames for the legacy/pill
                # parser plus named `event:` frames for the Workbench parser.
                yield f"data: {json.dumps(event)}\n\n"
                yield _named_sse_frame(event)

            t_gen_done = time.monotonic()
            if t_first_token is not None:
                _lat_log("LLM generation completed", t_cmd)

            # Feed any trailing fragment without sentence punctuation.
            tail = sentence_buffer.strip()
            if tail:
                _feed_sentence(tail)

            if tts_session is not None:
                tts_session.end()
                _lat_log("session end signalled", t_cmd)

        except Exception as e:
            # Producer failure mid-stream: preserve what was already generated
            # (held tail + queued sentences still play out) and finalize via
            # end() so the session never waits indefinitely. cancel() would
            # DISCARD already-fed sentences, so it is only used for explicit
            # interruption, not producer failure.
            print(f"[Stream Command Error]: {e}")
            tail = sentence_buffer.strip()
            if tail:
                try:
                    _feed_sentence(tail)
                except Exception:
                    pass
            if tts_session is not None:
                try:
                    tts_session.end()
                except Exception:
                    pass
            raise
        finally:
            # Belt-and-braces: guarantee session finalization on every exit
            # path (generator close, client disconnect, exception).
            if tts_session is not None and not tts_session.is_finished:
                try:
                    tts_session.end()
                except Exception:
                    pass
            # Persist the assistant turn exactly once, even when the client
            # disconnects mid-stream (GeneratorExit) — partial replies are
            # still worth keeping in the thread.
            reply = "".join(full_response_parts).strip()
            if sync_chat and reply:
                _record_turn(session_id, 'assistant', reply, source)

        complete_response = "".join(full_response_parts)
        if complete_response:
            _lat_log("response complete", t_cmd)
        # Workbench parser: explicit terminal frames.
        yield f"event: done\ndata: {json.dumps({'full_text': complete_response or ''})}\n\n"

    return Response(generate_events(), mimetype='text/event-stream')


@app.route('/trigger_vision', methods=['POST'])
def trigger_vision():
    """Dedicated endpoint to trigger multimodal screen analysis immediately."""
    if hud_store.get_flag("privacy"):
        return jsonify({"status": "blocked", "message": "Privacy mode is on — screen capture is disabled."}), 403
    if not config.VISION_ENABLED:
        return jsonify({"error": "Vision analysis is disabled. Enable it in the Mothership Control Panel."}), 403
    data = request.json or {}
    custom_prompt = data.get('prompt') or "Analyze what is visible on my screen in detail."

    state_machine.update_dialogue(user_text=custom_prompt, leo_text="Scanning screen with Gemini 3.8 Flash...")
    state_machine.transition_to(AssistantState.PROCESSING, "vision_triggered")

    def run_vision_task() -> None:
        try:
            b64_img = capture_screen_b64()
            analysis = analyze_screen_with_gemini(custom_prompt, b64_img=b64_img)
            state_machine.update_dialogue(leo_text=analysis)
            publish_hud_event("vision_result", {
                "ok": True,
                "text": (analysis or "")[:600],
                "chars": len(analysis or ""),
            })
            speak(analysis, non_blocking=True)
        except Exception as exc:
            publish_hud_event("vision_result", {
                "ok": False,
                "error": str(exc)[:200] or "Vision analysis failed.",
            })
            try:
                state_machine.transition_to(AssistantState.IDLE, "vision_failed")
            except Exception:
                pass
            print(f"[Vision Error]: {exc}")

    threading.Thread(target=run_vision_task, daemon=True).start()
    return jsonify({"status": "processing", "message": "Vision capture initiated"})


@app.route('/get_hud_status', methods=['GET'])
def get_hud_status():
    """Poll endpoint used by frontend to sync animation state and dialogue."""
    return jsonify(state_machine.get_snapshot())


# ==============================================================================
# NEURAL WORKBENCH — read-only Workspace model stack for the model selector
# ==============================================================================

@app.route('/api/profiles', methods=['GET'])
def api_profiles_workspace():
    """Enabled Workspace-stack profiles (masked; no key material) for the
    Neural Workbench model selector. Optional ?surface= override."""
    surface = (request.args.get('surface') or 'workspace').strip().lower()
    if surface not in ('workspace', 'hud', 'vision'):
        return jsonify({"error": "Unknown surface."}), 400
    try:
        profiles = settings_service.get_api_profiles_masked().get(surface, [])
    except Exception:
        profiles = []
    enabled = [p for p in profiles if p.get("enabled", True)]
    return jsonify({
        "surface": surface,
        "profiles": enabled,
        "count": len(enabled),
    })


# ==============================================================================
# DI-3: QUICK ACTIONS — allowlisted shortcut registry endpoints
# ==============================================================================

@app.route('/quick_actions/catalog', methods=['GET'])
def quick_actions_catalog():
    """Allowlisted Quick Actions catalog (built-ins + validated custom shortcuts)."""
    return jsonify(quick_action_service.get_catalog())


@app.route('/quick_actions/execute', methods=['POST'])
def quick_actions_execute():
    """Execute a single allowlisted action id. Unknown ids are rejected."""
    data = request.json or {}
    result = quick_action_service.execute_action(data.get('action_id', ''))
    if result.get("ok"):
        productivity_service.log_activity("action", result.get("message", "Action executed"))
    return jsonify(result)


# ==============================================================================
# DI-6: PRODUCTIVITY & ACTIVITY — tasks, reminders, activity feed
# ==============================================================================

@app.route('/tasks', methods=['GET'])
def tasks_list():
    return jsonify({"tasks": productivity_service.list_tasks()})


@app.route('/tasks', methods=['POST'])
def tasks_add():
    data = request.json or {}
    try:
        task = productivity_service.add_task(data.get('title', ''), data.get('due'))
        productivity_service.log_activity("task", f"Task created: {task['title']}")
        return jsonify({"ok": True, "task": task})
    except ValueError as e:
        return jsonify({"ok": False, "message": str(e)}), 400


@app.route('/tasks/<task_id>/complete', methods=['POST'])
def task_complete(task_id):
    task = productivity_service.complete_task(task_id)
    if task is None:
        return jsonify({"ok": False, "message": "Task not found."}), 404
    productivity_service.log_activity("task", f"Task completed: {task['title']}")
    return jsonify({"ok": True, "task": task})


@app.route('/tasks/<task_id>/reopen', methods=['POST'])
def task_reopen(task_id):
    task = productivity_service.reopen_task(task_id)
    if task is None:
        return jsonify({"ok": False, "message": "Task not found."}), 404
    return jsonify({"ok": True, "task": task})


@app.route('/tasks/<task_id>', methods=['DELETE'])
def task_delete(task_id):
    if not productivity_service.delete_task(task_id):
        return jsonify({"ok": False, "message": "Task not found."}), 404
    return jsonify({"ok": True})


@app.route('/reminders', methods=['GET'])
def reminders_list():
    return jsonify({"reminders": productivity_service.list_reminders()})


@app.route('/reminders', methods=['POST'])
def reminders_add():
    data = request.json or {}
    try:
        reminder = productivity_service.add_reminder(data.get('title', ''), data.get('due'))
        productivity_service.log_activity("reminder", f"Reminder set: {reminder['title']}")
        return jsonify({"ok": True, "reminder": reminder})
    except ValueError as e:
        return jsonify({"ok": False, "message": str(e)}), 400


@app.route('/reminders/<reminder_id>', methods=['DELETE'])
def reminder_delete(reminder_id):
    if not productivity_service.delete_reminder(reminder_id):
        return jsonify({"ok": False, "message": "Reminder not found."}), 404
    return jsonify({"ok": True})


# ==============================================================================
# ISLAND HUD PHASE 1 — deadlines, clipboard ring, privacy mode
# ==============================================================================

@app.route('/api/deadlines', methods=['GET'])
def api_deadlines_list():
    return jsonify({"deadlines": deadline_service.list_deadlines(include_completed=True)})


@app.route('/api/deadlines', methods=['POST'])
def api_deadlines_add():
    data = request.json or {}
    try:
        if data.get('text'):
            item = deadline_service.add_deadline(text=data.get('text'))
        else:
            item = deadline_service.add_deadline(
                title=data.get('title'),
                tag=data.get('tag'),
                due=data.get('due'),
            )
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    productivity_service.log_activity("deadline", f"Deadline added: {item['title']}")
    return jsonify({"ok": True, "deadline": item}), 201


@app.route('/api/deadlines/<deadline_id>/complete', methods=['POST'])
def api_deadline_complete(deadline_id):
    item = deadline_service.complete_deadline(deadline_id)
    if item is None:
        return jsonify({"ok": False, "message": "Deadline not found."}), 404
    productivity_service.log_activity("deadline", f"Deadline completed: {item['title']}")
    return jsonify({"ok": True, "deadline": item})


@app.route('/api/deadlines/<deadline_id>', methods=['DELETE'])
def api_deadline_delete(deadline_id):
    if not deadline_service.delete_deadline(deadline_id):
        return jsonify({"ok": False, "message": "Deadline not found."}), 404
    return jsonify({"ok": True})


@app.route('/api/clipboard', methods=['GET'])
def api_clipboard_list():
    return jsonify({
        "items": clipboard_service.list_items(),
        "paused": hud_store.get_flag("clipboard_paused"),
        "privacy": hud_store.get_flag("privacy"),
    })


@app.route('/api/clipboard/pin', methods=['POST'])
def api_clipboard_pin():
    data = request.json or {}
    item = clipboard_service.set_pinned(data.get('id', ''), bool(data.get('pinned', True)))
    if item is None:
        return jsonify({"ok": False, "message": "Clipboard item not found."}), 404
    return jsonify({"ok": True, "item": item})


@app.route('/api/clipboard/snippet', methods=['POST'])
def api_clipboard_snippet():
    data = request.json or {}
    try:
        item = clipboard_service.add_snippet(data.get('content', ''))
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    return jsonify({"ok": True, "item": item}), 201


@app.route('/api/clipboard/pause', methods=['POST'])
def api_clipboard_pause():
    data = request.json or {}
    paused = clipboard_service.set_paused(bool(data.get('paused', True)))
    return jsonify({"ok": True, "paused": paused})


@app.route('/api/clipboard/clear', methods=['POST'])
def api_clipboard_clear():
    removed = clipboard_service.clear_unpinned()
    return jsonify({"ok": True, "removed": removed})


@app.route('/api/clipboard/<item_id>', methods=['DELETE'])
def api_clipboard_delete(item_id):
    if not clipboard_service.delete_item(item_id):
        return jsonify({"ok": False, "message": "Clipboard item not found."}), 404
    return jsonify({"ok": True})


@app.route('/api/privacy', methods=['GET'])
def api_privacy_get():
    return jsonify({"enabled": hud_store.get_flag("privacy")})


@app.route('/api/privacy', methods=['POST'])
def api_privacy_set():
    data = request.json or {}
    enabled = clipboard_service.set_privacy(bool(data.get('enabled')))
    return jsonify({"ok": True, "enabled": enabled})


@app.route('/activity', methods=['GET'])
def activity_list():
    return jsonify({"activity": productivity_service.list_activity()})


@app.route('/activity/clear', methods=['POST'])
def activity_clear():
    productivity_service.clear_activity()
    return jsonify({"ok": True})


@app.route('/activity/focus', methods=['POST'])
def activity_focus():
    """Log focus session lifecycle events from the DI-5 timer (fixed types only)."""
    data = request.json or {}
    event = str(data.get('event', ''))
    if event == 'started':
        productivity_service.log_activity("focus", "Focus session started")
    elif event == 'completed':
        productivity_service.log_activity("focus", "Focus session completed")
    else:
        return jsonify({"ok": False, "message": "Unknown focus event."}), 400
    return jsonify({"ok": True})


@app.route('/get_telemetry', methods=['GET'])
def get_telemetry():
    """Returns live hardware metrics for the modernized cyberpunk HUD gauges."""
    try:
        cpu = psutil.cpu_percent(interval=None)
        ram = psutil.virtual_memory().percent
        battery = psutil.sensors_battery()
        bat_percent = battery.percent if battery else 100
        bat_plugged = battery.power_plugged if battery else True

        snapshot = state_machine.get_snapshot()
        return jsonify({
            "cpu": cpu,
            "ram": ram,
            "battery": bat_percent,
            "plugged": bat_plugged,
            "state": snapshot.get("state", "standby"),
            "groq_model": config.GROQ_MODEL,
            "gemini_model": config.GEMINI_MODEL,
            "is_expanded": is_expanded
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ==============================================================================
# DI-4: SYSTEM MONITOR — additive telemetry fields for the System view
# ==============================================================================

# Network speed baseline: first call primes the counters and returns null rates
# so the frontend never renders a misleading instant speed.
_net_last = {"bytes_sent": None, "bytes_recv": None, "ts": None}
_NET_LOCK = threading.Lock()


def _system_metrics() -> dict:
    """Collect additive metrics for the System view. Best-effort per metric:
    any single failing sensor yields null for that metric only."""
    metrics: dict = {
        "cpu_cores": None,
        "cpu_name": None,
        "mem_used": None,
        "mem_total": None,
        "mem_available": None,
        "battery_status": None,
        "battery_secsleft": None,
        "disks": [],
        "net_down": None,
        "net_up": None,
        "net_connected": None,
        "uptime_secs": None,
    }

    try:
        metrics["cpu_cores"] = psutil.cpu_count(logical=True)
    except Exception:
        pass

    try:
        if getattr(sys, "platform", "").startswith("win"):
            metrics["cpu_name"] = platform.processor() or None
        else:
            metrics["cpu_name"] = platform.processor() or None
    except Exception:
        pass

    try:
        mem = psutil.virtual_memory()
        metrics["mem_used"] = mem.used
        metrics["mem_total"] = mem.total
        metrics["mem_available"] = mem.available
    except Exception:
        pass

    try:
        battery = psutil.sensors_battery()
        if battery is not None:
            metrics["battery_status"] = "charging" if battery.power_plugged else "discharging"
            metrics["battery_secsleft"] = battery.secsleft if battery.secsleft and battery.secsleft > 0 else None
    except Exception:
        pass

    try:
        disks = []
        for part in psutil.disk_partitions(all=False):
            if 'cdrom' in part.opts or not part.fstype:
                continue
            try:
                usage = psutil.disk_usage(part.mountpoint)
                disks.append({
                    "device": part.device,
                    "mount": part.mountpoint,
                    "used": usage.used,
                    "total": usage.total,
                    "percent": usage.percent,
                })
            except (PermissionError, OSError):
                continue
        metrics["disks"] = disks[:4]
    except Exception:
        pass

    with _NET_LOCK:
        try:
            net = psutil.net_io_counters()
            now = time.monotonic()
            if _net_last["bytes_sent"] is not None:
                dt = now - _net_last["ts"]
                if dt >= 0.5:
                    down = max(0, net.bytes_recv - _net_last["bytes_recv"]) / dt
                    up = max(0, net.bytes_sent - _net_last["bytes_sent"]) / dt
                    metrics["net_down"] = down
                    metrics["net_up"] = up
                    _net_last["bytes_sent"] = net.bytes_sent
                    _net_last["bytes_recv"] = net.bytes_recv
                    _net_last["ts"] = now
            else:
                _net_last["bytes_sent"] = net.bytes_sent
                _net_last["bytes_recv"] = net.bytes_recv
                _net_last["ts"] = now
        except Exception:
            pass

    try:
        metrics["net_connected"] = psutil.net_if_stats() and any(s.isup for s in psutil.net_if_stats().values())
    except Exception:
        pass

    try:
        metrics["uptime_secs"] = max(0, time.time() - psutil.boot_time())
    except Exception:
        pass

    return metrics


@app.route('/system_metrics', methods=['GET'])
def system_metrics():
    """DI-4 additive endpoint for the System view (disks, network rates,
    uptime, memory details). Separate from /get_telemetry so the existing
    response and its consumers stay byte-identical."""
    return jsonify(_system_metrics())


# ==============================================================================
# STAGE 2B: HUD EVENT STREAM (SSE) — backend -> frontend state push
# ==============================================================================

@app.route('/hud_events')
def hud_events():
    """
    Server-Sent Events stream for HUD state notifications.

    One connection per frontend client. Events are fanned out by
    services.hud_events.publish_hud_event from arbitrary service threads
    (state machine, audio, speech) into this client's bounded queue, so a
    slow or disconnected frontend can never block a service thread: a slow
    client drops its own oldest pending events; a disconnected generator is
    pruned when its queue is unregistered (GeneratorExit/finally).

    Event format: data: {"type": "...", "data": {...}, "ts": ...}\n\n
    A comment heartbeat is emitted every ~15s so proxies keep the
    connection open and clients can detect a dead link via EventSource
    retry. Ordering is preserved (single FIFO per client).
    """
    q = register_subscriber()

    def generate() -> Generator[str, None, None]:
        try:
            # Initial hello so the client can confirm the stream is live.
            yield ": connected\n\n"
            while True:
                try:
                    event = q.get(timeout=15)
                    yield f"data: {json.dumps(event)}\n\n"
                except queue.Empty:
                    yield ": heartbeat\n\n"
        finally:
            unregister_subscriber(q)

    return Response(generate(), mimetype='text/event-stream')



# ==============================================================================
# MEDIA NOW-PLAYING BRIDGE (Windows GSMTC -> /hud_events "media")
# ==============================================================================
# Lightweight poller for the minimized pill's Now Playing slot. Runs only while
# at least one /hud_events subscriber is connected; emits on change and also on
# 0->>=1 subscriber transitions so an already-playing track appears immediately.
_media_watch_lock = threading.Lock()
_media_watch_started = False


def _media_signature(payload: Optional[dict[str, Any]]) -> tuple[str, str, bool]:
    if not payload:
        return ("", "", False)
    return (
        str(payload.get("title") or "").strip(),
        str(payload.get("artist") or "").strip(),
        bool(payload.get("playing")),
    )


def _normalize_media_payload(payload: Optional[dict[str, Any]]) -> dict[str, Any]:
    if payload:
        return {
            "title": str(payload.get("title") or ""),
            "artist": str(payload.get("artist") or ""),
            "playing": bool(payload.get("playing")),
            "app": str(payload.get("app") or ""),
        }
    return {"title": "", "artist": "", "playing": False}


def _start_media_watch() -> None:
    global _media_watch_started
    with _media_watch_lock:
        if _media_watch_started:
            return
        _media_watch_started = True

    def _loop() -> None:
        last_sig: Optional[tuple[str, str, bool]] = None
        last_subscribers = 0
        while True:
            try:
                subs = int(subscriber_count())
                if subs <= 0:
                    # No HUD listeners: don't poll media sessions; reset so the
                    # next connected client gets a fresh state.
                    last_sig = None
                    last_subscribers = 0
                    time.sleep(3.0)
                    continue

                # Re-emit current state on first poll after a 0->>=1 transition
                # (client connected/reloaded while media was already playing).
                force_emit = last_subscribers <= 0
                last_subscribers = subs

                current = _normalize_media_payload(pill_media_service.get_now_playing())
                sig = _media_signature(current)
                if force_emit or sig != last_sig:
                    last_sig = sig
                    publish_hud_event("media", current)
            except Exception:
                # Never let media polling impact the server.
                pass
            time.sleep(3.0)

    threading.Thread(target=_loop, daemon=True, name="leo-media-watch").start()


_start_media_watch()


# ==============================================================================
# WINDOW DRAG BRIDGE (frameless HUD repositioning)
# ==============================================================================
# The shipped Tauri shell exposes no core window permissions, so HTML drag
# regions (`data-tauri-drag-region`) cannot invoke `start_dragging`. Instead the
# backend repositions the real top-level HUD window with native Win32
# SetWindowPos while the left mouse button is held. The frontend only signals
# start/stop; this loop follows the OS cursor, so movement stays smooth and
# native-feeling without requiring a Tauri rebuild.
class _WinPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _WinRect(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


try:
    _WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
except Exception:  # pragma: no cover - non-Windows safety
    _WNDENUMPROC = None

_win32_lock = threading.Lock()
_win32_loaded = False
_win32_api: Optional[dict[str, Any]] = None

_drag_lock = threading.Lock()
_drag_stop = threading.Event()
_drag_thread: Optional[threading.Thread] = None

_HUD_WINDOW_TITLES = ("L.E.O.", "L.E.O. HUD")
_VK_LBUTTON = 0x01
_SWP_NOSIZE = 0x0001
_SWP_NOACTIVATE = 0x0010
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _win32() -> Optional[dict[str, Any]]:
    """Load user32/kernel32 once with safe 64-bit prototypes."""
    global _win32_api, _win32_loaded
    with _win32_lock:
        if _win32_loaded:
            return _win32_api
        _win32_loaded = True
        windll = getattr(ctypes, "windll", None)
        if windll is None:
            _win32_api = None
            return None
        try:
            user32 = windll.user32
            kernel32 = windll.kernel32
        except Exception:
            _win32_api = None
            return None

        try:
            user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
            user32.FindWindowW.restype = ctypes.c_void_p
            user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
            user32.GetWindowTextLengthW.restype = ctypes.c_int
            user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
            user32.GetWindowTextW.restype = ctypes.c_int
            user32.GetWindowThreadProcessId.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_ulong),
            ]
            user32.GetWindowThreadProcessId.restype = ctypes.c_ulong
            user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
            user32.IsWindowVisible.restype = ctypes.c_bool
            user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WinRect)]
            user32.GetWindowRect.restype = ctypes.c_bool
            user32.GetCursorPos.argtypes = [ctypes.POINTER(_WinPoint)]
            user32.GetCursorPos.restype = ctypes.c_bool
            user32.SetWindowPos.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_uint,
            ]
            user32.SetWindowPos.restype = ctypes.c_bool
            user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
            user32.GetAsyncKeyState.restype = ctypes.c_short
            user32.EnumWindows.restype = ctypes.c_bool

            kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.QueryFullProcessImageNameW.argtypes = [
                ctypes.c_void_p,
                ctypes.c_ulong,
                ctypes.c_wchar_p,
                ctypes.POINTER(ctypes.c_ulong),
            ]
            kernel32.QueryFullProcessImageNameW.restype = ctypes.c_bool
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_bool
        except Exception:
            # Prototypes are an optimization; keep the raw APIs usable.
            pass

        _win32_api = {"user32": user32, "kernel32": kernel32}
        return _win32_api


def _window_process_path(hwnd: int) -> str:
    api = _win32()
    if not api or not hwnd:
        return ""
    user32 = api["user32"]
    kernel32 = api["kernel32"]
    try:
        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_ulong(len(buf))
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value
            return ""
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return ""


def _find_hud_hwnd() -> int:
    """Locate the frameless Tauri HUD window (title, then process fallback)."""
    api = _win32()
    if not api:
        return 0
    user32 = api["user32"]

    for title in _HUD_WINDOW_TITLES:
        try:
            hwnd = int(user32.FindWindowW(None, title) or 0)
        except Exception:
            hwnd = 0
        if hwnd:
            return hwnd

    if _WNDENUMPROC is None:
        return 0
    matches: list[int] = []

    def _callback(hwnd: int, _lparam: int) -> bool:
        try:
            handle = int(hwnd or 0)
            if not handle or not user32.IsWindowVisible(handle):
                return True
            if _window_process_path(handle).lower().endswith("leo-hud.exe"):
                matches.append(handle)
        except Exception:
            pass
        return True

    try:
        user32.EnumWindows(_WNDENUMPROC(_callback), 0)
    except Exception:
        return 0
    return matches[0] if matches else 0


def _start_window_drag() -> bool:
    """Follow the OS cursor until the left button is released."""
    global _drag_stop, _drag_thread
    api = _win32()
    if not api:
        return False
    user32 = api["user32"]
    hwnd = _find_hud_hwnd()
    if not hwnd:
        return False

    try:
        cursor = _WinPoint()
        if not user32.GetCursorPos(ctypes.byref(cursor)):
            return False
        rect = _WinRect()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False
    except Exception:
        return False

    start_cursor = (int(cursor.x), int(cursor.y))
    start_pos = (int(rect.left), int(rect.top))

    with _drag_lock:
        # Cancel any previous drag before starting a new one.
        _drag_stop.set()
        if _drag_thread is not None and _drag_thread.is_alive():
            _drag_thread.join(timeout=0.15)
        stop_event = threading.Event()
        _drag_stop = stop_event

        def _loop() -> None:
            started_at = time.monotonic()
            hwnd_topmost = ctypes.c_void_p(-1)
            last_delta: Optional[tuple[int, int]] = None
            while not stop_event.is_set():
                if (time.monotonic() - started_at) > 30.0:
                    break
                try:
                    if not (int(user32.GetAsyncKeyState(_VK_LBUTTON)) & 0x8000):
                        break
                except Exception:
                    break
                try:
                    point = _WinPoint()
                    if not user32.GetCursorPos(ctypes.byref(point)):
                        break
                    dx = int(point.x) - start_cursor[0]
                    dy = int(point.y) - start_cursor[1]
                    if (dx, dy) != last_delta:
                        last_delta = (dx, dy)
                        user32.SetWindowPos(
                            hwnd,
                            hwnd_topmost,
                            start_pos[0] + dx,
                            start_pos[1] + dy,
                            0,
                            0,
                            _SWP_NOSIZE | _SWP_NOACTIVATE,
                        )
                except Exception:
                    break
                time.sleep(0.008)

        thread = threading.Thread(target=_loop, daemon=True, name="leo-window-drag")
        _drag_thread = thread
        thread.start()
    return True


def _stop_window_drag() -> None:
    try:
        _drag_stop.set()
    except Exception:
        pass


@app.route('/api/window/drag', methods=['POST'])
def api_window_drag():
    """Start/stop native repositioning of the collapsed HUD pill."""
    data = request.get_json(silent=True) or {}
    action = str(data.get('action') or '').strip().lower()
    if action == 'start':
        return jsonify({"ok": bool(_start_window_drag())})
    if action in ('stop', 'end'):
        _stop_window_drag()
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "unknown action"}), 400


@app.route('/api/media', methods=['GET'])
def api_media():
    """Return current Windows media playback state for pill hydration."""
    try:
        payload = pill_media_service.get_now_playing()
    except Exception:
        payload = None
    if not payload:
        payload = {"title": "", "artist": "", "playing": False}
    return jsonify({
        "title": str(payload.get("title") or ""),
        "artist": str(payload.get("artist") or ""),
        "playing": bool(payload.get("playing")),
        "app": str(payload.get("app") or ""),
    })


@app.route('/resize_hud', methods=['POST'])
def resize_hud():
    """Endpoint to trigger window minimization or expansion via hotkey or UI button."""
    data = request.json or {}
    req_expanded = data.get('expanded', not is_expanded)
    res_state = toggle_ui_mode(force_state=req_expanded)
    return jsonify({"status": "ok", "expanded": res_state})


# ==============================================================================
# MOTHERSHIP CONTROL PANEL — dedicated operations window (GET /control)
# ==============================================================================

@app.route('/control')
def control_panel():
    """Standalone Mothership Control Panel (separate window; NOT the pill)."""
    return render_template('control_panel.html')


@app.route('/api/control/state', methods=['GET'])
def control_state():
    """Panel bootstrap: masked secrets, settings, telemetry, fleet status.
    Raw API key values are NEVER included in this response."""
    try:
        state = settings_service.get_state()
        cpu = psutil.cpu_percent(interval=None)
        ram = psutil.virtual_memory().percent
        battery = psutil.sensors_battery()
        snapshot = state_machine.get_snapshot()
        state["telemetry"] = {
            "cpu": cpu,
            "ram": ram,
            "battery": battery.percent if battery else 100,
            "plugged": battery.power_plugged if battery else True,
            "state": snapshot.get("state", "standby"),
            "hud_clients": subscriber_count(),
            "is_expanded": is_expanded,
        }
        state["fleet"] = settings_service.fleet_status()
        return jsonify(state)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/control/settings', methods=['POST'])
def control_settings():
    """Validate + persist + hot-reload a partial settings update."""
    data = request.json or {}
    report = settings_service.apply_updates(data)
    return jsonify(report), (200 if report.get("ok") else 400)


@app.route('/api/control/test_voice', methods=['POST'])
def control_test_voice():
    """Speak a short sample with the ACTIVE voice/rate/pitch settings."""
    data = request.json or {}
    text = data.get("text")
    settings_service.test_voice(text)
    return jsonify({"status": "speaking"})


@app.route('/api/control/fleet', methods=['POST'])
def control_fleet():
    """Dispatch one Mothership fleet command (open panels, toggle pill, ...)."""
    data = request.json or {}
    result = settings_service.fleet_action(data.get("action", ""), data)
    return jsonify(result), (200 if result.get("ok") else 400)


@app.route('/api/control/keys', methods=['POST'])
def control_keys():
    """Multi-provider key vault ops: add / remove / reorder (promote).

    Accepts {"action": "add|remove|reorder", "provider": "groq|gemini|openrouter",
    "api_key": "...", "index": n}. Responses contain masked hints only — raw
    key values are NEVER echoed back."""
    data = request.json or {}
    result = settings_service.key_pool_action(
        data.get("action", ""),
        data.get("provider", ""),
        api_key=data.get("api_key"),
        index=data.get("index"),
    )
    return jsonify(result), (200 if result.get("ok") else 400)


@app.route('/api/control/api_profiles', methods=['POST'])
def control_api_profiles():
    """Surface API profile CRUD: add / promote / toggle / update / remove / test.

    Accepts {"action": "...", "surface": "hud|workspace|vision", "id": "...",
    plus add fields (label, provider, base_url, model, api_key)}. Responses
    carry masked key hints only — raw api_key values are NEVER echoed."""
    data = request.json or {}
    result = settings_service.profile_action(data)
    return jsonify(result), (200 if result.get("ok") else 400)


# ==============================================================================
# WORKSPACE — full-screen chat app + SQLite thread history
# ==============================================================================

@app.route('/workspace')
def workspace():
    """Standalone full-screen Workspace (Window 3; separate from pill/panel)."""
    return render_template('workspace.html')


@app.route('/api/chats', methods=['GET'])
def api_chats_list():
    """List chat threads + the active session id."""
    active = chat_store.get_or_create_active_session()
    return jsonify({"sessions": chat_store.list_sessions(),
                    "active_session_id": active["id"]})


@app.route('/api/chats', methods=['POST'])
def api_chats_create():
    """Create and activate a new chat thread."""
    data = request.json or {}
    session = chat_store.create_session(data.get("title") or "New Chat")
    return jsonify({"session": session,
                    "sessions": chat_store.list_sessions(),
                    "active_session_id": session["id"]}), 201


@app.route('/api/chats/<session_id>', methods=['GET'])
def api_chats_get(session_id: str):
    """Fetch a thread's messages and make it the active thread."""
    session = chat_store.get_session(session_id)
    if not session:
        return jsonify({"error": "session not found"}), 404
    chat_store.set_active_session(session_id)
    return jsonify({"session": session,
                    "messages": chat_store.get_messages(session_id),
                    "active_session_id": session_id})


@app.route('/api/chats/<session_id>', methods=['PATCH'])
def api_chats_rename(session_id: str):
    """Rename a thread."""
    data = request.json or {}
    title = (data.get("title") or "").strip()
    if not title:
        return jsonify({"error": "title required"}), 400
    if not chat_store.rename_session(session_id, title):
        return jsonify({"error": "session not found"}), 404
    return jsonify({"ok": True, "session": chat_store.get_session(session_id)})


@app.route('/api/chats/<session_id>', methods=['DELETE'])
def api_chats_delete(session_id: str):
    """Delete a thread (falling back to another thread or a fresh one)."""
    if not chat_store.get_session(session_id):
        return jsonify({"error": "session not found"}), 404
    new_active = chat_store.delete_session(session_id)
    return jsonify({"ok": True,
                    "active_session_id": new_active,
                    "sessions": chat_store.list_sessions()})


@app.route('/')
@app.route('/crest')
@app.route('/hud')
def index():
    """Render the main HUD HTML dashboard."""
    return render_template(config.FRONTEND_TEMPLATE)


def run_flask() -> None:
    """Run Flask HTTP server in a dedicated thread."""
    app.run(
        host=config.FLASK_HOST,
        port=config.FLASK_PORT,
        debug=config.DEBUG_MODE,
        use_reloader=False
    )
