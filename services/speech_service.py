"""
==============================================================================
PHASE 1 & 3: GLOBAL HOTKEYS & INTERRUPTIBLE PUSH-TO-TALK LISTENER
==============================================================================
Implements:
- `keyboard` module global hotkey listeners for F8 and F12.
- F8: Toggles between Base HUD (Floating Logo 150x150) and Maximized/Expanded HUD.
- F12 (Stage V1.2, replaces Right Alt):
  * If State == Speaking: Raises stop_audio=True, halts audio, instantly switches to Listening.
  * If State == Idle: Initiates Push-to-Talk.
- Thread-safe state transitions and offline wake-word monitoring.
"""

import io
import os
import re
import sys
import wave
import time
import threading
from typing import Callable, Optional

import numpy as np
import pyaudio
import speech_recognition as sr
import keyboard
from pynput import keyboard as pynput_keyboard
import openwakeword.utils
from openwakeword.model import Model

import config
from services.state_service import state_machine, AssistantState
from services.audio_service import request_stop_audio

# Initialize global speech recognizer
recognizer = sr.Recognizer()
recognizer.energy_threshold = config.SPEECH_ENERGY_THRESHOLD
recognizer.dynamic_energy_threshold = config.SPEECH_DYNAMIC_ENERGY

# F5 guard: the module-level recognizer is shared by the PTT transcription
# path and (if ever enabled) the wake-word listener; serialize access so the
# two can never interleave Recognizer internals.
_recognizer_lock = threading.Lock()

# STT engine: Groq Whisper primary (whisper-large-v3-turbo), Google web API
# fallback. The client is created from the primary key of the Groq pool at
# import; tests/overrides may set speech_service._groq_stt_client = None to
# force the Google fallback path.
from services import settings_service

_groq_stt_client = None
_groq_keys = settings_service.get_key_pool("groq")
if _groq_keys:
    try:
        from groq import Groq
        _groq_stt_client = Groq(api_key=_groq_keys[0])
        print(f"[STT] Groq Whisper STT active (model: {config.STT_MODEL}).")
    except Exception as e:
        print(f"[STT] Groq client unavailable ({e}); Google web STT will be used.")


def refresh_clients() -> bool:
    """Mothership hot-reload: (re)build the Groq Whisper STT client from the
    primary key of the live pool without restarting Python."""
    global _groq_stt_client
    keys = settings_service.get_key_pool("groq")
    key = keys[0] if keys else (getattr(config, "GROQ_API_KEY", "") or os.environ.get("GROQ_API_KEY", "") or "").strip()
    if not key or "your_" in key.lower():
        _groq_stt_client = None
        print("[STT] Groq Whisper STT disabled (no API key); Google web fallback active.")
        return False
    try:
        from groq import Groq
        _groq_stt_client = Groq(api_key=key)
        print(f"[STT] Groq Whisper STT re-initialized (model: {config.STT_MODEL}).")
        return True
    except Exception as e:
        print(f"[STT] Groq client unavailable ({e}); Google web STT will be used.")
        _groq_stt_client = None
        return False

# Per-request network timeout (seconds) for Groq transcription; on timeout or
# any error we fall back to recognizer.recognize_google().
STT_TIMEOUT_SECONDS = 8.0

# Per-key cached STT clients used by pool rotation in _transcribe_with_groq.
_stt_client_cache: dict[str, object] = {}

# Whisper/Google occasionally transcribe pure silence as punctuation (".",
# "...", "?!") — treat anything without a letter or digit as empty speech.
_STT_NO_WORDS_RE = re.compile(r"^[\W_]*$")


def _normalize_stt_text(text: str) -> str:
    """Strip whitespace and collapse punctuation-only transcripts to ''."""
    cleaned = (text or "").strip()
    if not cleaned or _STT_NO_WORDS_RE.match(cleaned):
        return ""
    return cleaned


def _transcribe_with_groq(wav_buffer: io.BytesIO) -> str:
    """Transcribe a 16 kHz mono WAV buffer via the Groq Whisper endpoint.

    The configured primary client is tried first; on HTTP 429 the remaining
    keys in the Groq pool are tried in order. Raises on any failure
    (unconfigured client, timeout, API error) so the caller can fall back to
    recognizer.recognize_google().
    """
    keys = settings_service.get_key_pool("groq")
    attempts: list[object] = []
    if _groq_stt_client is not None:
        attempts.append(_groq_stt_client)
        rotation_keys = keys[1:]  # pool[0] is already the primary client
    else:
        rotation_keys = keys
    for key in rotation_keys:
        client = _stt_client_cache.get(key)
        if client is None:
            from groq import Groq
            client = Groq(api_key=key)
            _stt_client_cache[key] = client
        attempts.append(client)
    if not attempts:
        raise RuntimeError("Groq STT client not configured")

    last_err: Exception | None = None
    for client in attempts:
        try:
            wav_buffer.seek(0)
            result = client.with_options(timeout=STT_TIMEOUT_SECONDS).audio.transcriptions.create(
                model=config.STT_MODEL,
                file=("ptt.wav", wav_buffer.read(), "audio/wav"),
                language=config.STT_LANGUAGE,
                temperature=0.0,
                response_format="text",
            )
            text = result if isinstance(result, str) else getattr(result, "text", "")
            return (text or "").strip()
        except Exception as e:
            last_err = e
            status = getattr(e, "status_code", None) or getattr(
                getattr(e, "response", None), "status_code", None)
            print(f"[STT] Groq transcription attempt failed (HTTP {status}).")
            if status == 429:
                continue  # rate-limited: rotate to the next key in the pool
            break
    raise last_err if last_err else RuntimeError("Groq STT client not configured")

# PTT Audio State
is_ptt_recording: bool = False
ptt_audio_frames: list[bytes] = []
ptt_stream = None
ptt_pyaudio = pyaudio.PyAudio()

# ============================================================================
# STAGE V1: PUSH-TO-TALK SESSION GUARDS
# ============================================================================
# A single lock serialises start/stop so concurrent key events (or the
# watchdog) can never open two microphone sessions.
_ptt_lock = threading.Lock()
_ptt_started_at: Optional[float] = None
_ptt_watchdog: Optional[threading.Timer] = None
_voice_shutdown: bool = False

PTT_SAMPLE_RATE = 16000
PTT_CHUNK_FRAMES = 1024
# Recordings shorter than this are treated as accidental taps / AltGr combos
# and discarded without invoking speech recognition.
PTT_MIN_RECORD_SECONDS = 0.35
# Safety cap: if a key-up is ever lost (focus loss, hook failure), the watchdog
# force-stops the microphone so it can never remain stuck open.
PTT_MAX_RECORD_SECONDS = 60.0

# Minimum number of 1024-frame chunks that represent a usable recording.
_PTT_MIN_CHUNKS = max(1, int(PTT_MIN_RECORD_SECONDS * PTT_SAMPLE_RATE / PTT_CHUNK_FRAMES))

# ============================================================================
# STAGE F1: CONTINUOUS RING-BUFFER MICROPHONE
# ============================================================================
# One input stream is opened RUNNING at startup and a daemon reader thread
# drains it continuously. An F12 press only flips is_ptt_recording: the reader
# copies frames into ptt_audio_frames while it is True. There is NO
# stop_stream()/start_stream() cycling on the OS handle — cycling a recycled
# handle can stall or yield silence on Windows MME/WASAPI devices (Intel SST).
# If the continuous stream cannot be opened, start_ptt() falls back to the
# legacy per-press open()/close() path.
_continuous_stream = None
_continuous_reader_alive = False
_continuous_failed = False
_CONTINUOUS_REOPEN_DELAY = 1.0


def _open_continuous_stream() -> bool:
    """Open the always-on input stream (idempotent). Returns success."""
    global _continuous_stream, _continuous_failed
    if _voice_shutdown:
        return False
    if _continuous_stream is not None:
        return True
    try:
        _continuous_stream = ptt_pyaudio.open(
            format=pyaudio.paInt16,
            channels=1,
            rate=PTT_SAMPLE_RATE,
            input=True,
            frames_per_buffer=PTT_CHUNK_FRAMES,
            start=True,
        )
        _continuous_failed = False
        print("[PTT] Continuous mic stream open (ring buffer active; zero-latency PTT).")
        return True
    except Exception as e:
        _continuous_failed = True
        print(f"[PTT] Continuous mic open failed ({e}); F12 will open on demand.")
        return False


def _ring_reader_loop() -> None:
    """Drain the continuous stream, copying frames while PTT is recording."""
    global _continuous_stream, _continuous_reader_alive
    _continuous_reader_alive = True
    print("[PTT] Ring-buffer mic reader started.")
    while not _voice_shutdown:
        stream = _continuous_stream
        if stream is None:
            time.sleep(0.05)
            continue
        try:
            data = stream.read(PTT_CHUNK_FRAMES, exception_on_overflow=False)
        except Exception as e:
            print(f"[PTT] Ring reader read error ({e}); reopening mic stream...")
            with _ptt_lock:
                _continuous_stream = None
            try:
                stream.close()
            except Exception:
                pass
            if not _voice_shutdown:
                time.sleep(_CONTINUOUS_REOPEN_DELAY)
                _open_continuous_stream()
            continue
        if is_ptt_recording and ptt_stream is None:
            ptt_audio_frames.append(data)
    _continuous_reader_alive = False


def _start_continuous_stream() -> None:
    """Open the continuous stream and spawn its reader (startup; idempotent)."""
    global _continuous_reader_alive
    if _voice_shutdown or _continuous_reader_alive:
        return
    _open_continuous_stream()
    threading.Thread(target=_ring_reader_loop, name="leo-ptt-ring", daemon=True).start()


def _close_continuous_stream() -> None:
    """Stop and close the continuous stream (application shutdown)."""
    global _continuous_stream
    with _ptt_lock:
        stream = _continuous_stream
        _continuous_stream = None
    if stream is not None:
        try:
            stream.stop_stream()
        except Exception:
            pass
        try:
            stream.close()
        except Exception:
            pass
        print("[PTT] Continuous mic stream closed.")


def _open_fresh_stream():
    """Legacy fallback: open a started input stream for one PTT session."""
    return ptt_pyaudio.open(
        format=pyaudio.paInt16,
        channels=1,
        rate=PTT_SAMPLE_RATE,
        input=True,
        frames_per_buffer=PTT_CHUNK_FRAMES,
    )

# Intent dispatch callback, UI toggle callback, and window reference
_command_callback: Optional[Callable[[str], str]] = None
_toggle_ui_callback: Optional[Callable[[], bool]] = None
_window_ref = None


def set_speech_callbacks(
    command_callback: Callable[[str], str],
    toggle_ui_callback: Optional[Callable[[], bool]] = None,
    window=None
) -> None:
    """Register callbacks for intent execution, F8 UI geometry toggling, and UI window handle."""
    global _command_callback, _toggle_ui_callback, _window_ref
    _command_callback = command_callback
    _toggle_ui_callback = toggle_ui_callback
    _window_ref = window


# ============================================================================
# PHASE 3: INTERRUPTIBLE PUSH-TO-TALK & SPEECH ENGINE
# ============================================================================
def start_ptt() -> bool:
    """
    Open microphone stream and begin recording audio frames for push-to-talk.

    Idempotent: a second key-down (OS auto-repeat, duplicate hook event) while
    a session is already active is ignored and returns False. Returns True only
    when a NEW recording session was started.
    """
    global is_ptt_recording, ptt_audio_frames, ptt_stream, _ptt_started_at, _ptt_watchdog

    if _voice_shutdown:
        return False

    with _ptt_lock:
        if is_ptt_recording:
            return False
        is_ptt_recording = True
        ptt_audio_frames = []
        _ptt_started_at = time.time()

    state_machine.transition_to(AssistantState.LISTENING, "push_to_talk_active")
    from services.hud_events import publish_hud_event
    publish_hud_event("state", {"state": "listening"})
    if _window_ref:
        try:
            _window_ref.evaluate_js("window.setHudState && window.setHudState('listening');")
        except Exception:
            pass

    # Ring mode: the always-on stream is already running, so capture starts
    # the instant is_ptt_recording is set (no stream cycling at all).
    ring_active = _continuous_stream is not None and _continuous_reader_alive
    stream = None
    if not ring_active:
        try:
            stream = _open_fresh_stream()
        except Exception as e:
            print(f"[PTT Error]: Could not open mic: {e}")
            with _ptt_lock:
                is_ptt_recording = False
                _ptt_started_at = None
            state_machine.transition_to(AssistantState.IDLE, "ptt_mic_open_error")
            return False

    with _ptt_lock:
        # The release handler may have run while the stream was opening; honour
        # it by closing immediately instead of leaving a stale session open.
        if not is_ptt_recording:
            if stream is not None:
                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass
            return False
        ptt_stream = stream

    if ring_active:
        print("[PTT] F12 pressed -> recording started (ring buffer).")
    else:
        print("[PTT] F12 pressed -> recording started (fresh stream).")

        def record_loop() -> None:
            while is_ptt_recording and ptt_stream:
                try:
                    data = ptt_stream.read(PTT_CHUNK_FRAMES, exception_on_overflow=False)
                except Exception as e:
                    print(f"[PTT] Record loop read error: {e}")
                    break
                if not is_ptt_recording:
                    break
                ptt_audio_frames.append(data)

        threading.Thread(target=record_loop, name="leo-ptt-record", daemon=True).start()

    # Watchdog: if the key-up event is ever lost, force-stop the mic.
    watchdog = threading.Timer(PTT_MAX_RECORD_SECONDS, _ptt_watchdog_fire)
    watchdog.daemon = True
    with _ptt_lock:
        _ptt_watchdog = watchdog
    watchdog.start()
    return True


def _ptt_watchdog_fire() -> None:
    """Force-stop a recording that outlived the safety cap (lost key-up)."""
    print(f"[PTT Watchdog] Recording exceeded {PTT_MAX_RECORD_SECONDS:.0f}s; force-stopping mic.")
    stop_ptt(transcribe=False, reason="ptt_watchdog_timeout")


def _ptt_no_speech_feedback(reason: str) -> None:
    """F3: Surface a lightweight HUD notice when a PTT capture produced no
    usable speech, then return to IDLE — UNLESS a new F12 hold has already
    started (the PROCESSING->IDLE race guard: never clobber an active
    LISTENING session). No TTS round-trip; the notice is non-blocking."""
    print(f"[PTT] No usable speech ({reason}); notifying user via HUD.")
    try:
        from services.hud_events import publish_hud_event
        publish_hud_event("notice", {
            "message": "No speech captured — hold F12, speak, then release."
        })
    except Exception:
        pass
    with _ptt_lock:
        new_session_active = is_ptt_recording
    if new_session_active or state_machine.current_state == AssistantState.LISTENING:
        print(f"[PTT] Skipping IDLE transition ({reason}): new F12 session already active.")
        return
    state_machine.transition_to(AssistantState.IDLE, reason)


def stop_ptt(transcribe: bool = True, reason: str = "ptt_transcribing") -> None:
    """
    Close microphone stream, save recorded audio to temp WAV, and transcribe.

    Idempotent: a duplicate key-up (or a stop after the watchdog already ran)
    is a harmless no-op. Set transcribe=False to abort capture without running
    speech recognition (watchdog / application shutdown).
    """
    global is_ptt_recording, ptt_stream, ptt_audio_frames, _ptt_started_at, _ptt_watchdog

    with _ptt_lock:
        if not is_ptt_recording:
            return
        is_ptt_recording = False
        started_at = _ptt_started_at
        _ptt_started_at = None
        watchdog = _ptt_watchdog
        _ptt_watchdog = None
        stream = ptt_stream
        ptt_stream = None

    if watchdog is not None:
        watchdog.cancel()

    duration = (time.time() - started_at) if started_at else 0.0

    if stream is not None:
        # Legacy fallback path only: the per-press stream is closed here.
        # In ring mode ptt_stream is None and the continuous stream keeps
        # running untouched (no stop_stream/start_stream cycling).
        try:
            stream.stop_stream()
        except Exception:
            pass
        try:
            stream.close()
        except Exception:
            pass

    frames = list(ptt_audio_frames)
    ptt_audio_frames = []
    mode = "ring" if stream is None else "fresh"
    print(f"[PTT] F12 released -> captured {duration:.2f}s / {len(frames)} frames ({mode} stream).")

    if not transcribe:
        state_machine.transition_to(AssistantState.IDLE, reason)
        return

    # Empty or very short capture: discard quietly, never hit the recognizer.
    if not frames or duration < PTT_MIN_RECORD_SECONDS or len(frames) < _PTT_MIN_CHUNKS:
        print("[PTT] Recording too short; discarding (no recognition).")
        state_machine.transition_to(AssistantState.IDLE, "ptt_too_short")
        return

    state_machine.transition_to(AssistantState.PROCESSING, reason)

    # 1. Encode raw PCM frames into an in-memory 16 kHz mono WAV buffer
    #    (F2: no temp disk file on the transcription critical path).
    wav_buffer = io.BytesIO()
    try:
        wf = wave.open(wav_buffer, 'wb')
        wf.setnchannels(1)
        wf.setsampwidth(ptt_pyaudio.get_sample_size(pyaudio.paInt16))
        wf.setframerate(PTT_SAMPLE_RATE)
        wf.writeframes(b''.join(frames))
        wf.close()
    except Exception as e:
        print(f"[PTT Save Error]: {e}")
        _ptt_no_speech_feedback("ptt_wav_save_error")
        return

    # 2. Transcribe asynchronously in a background thread to prevent UI lockup
    def process_audio() -> None:
        try:
            command = ""
            if _groq_stt_client is not None:
                try:
                    command = _normalize_stt_text(_transcribe_with_groq(wav_buffer)).lower()
                    if command:
                        print(f"[PTT Recognized (Groq {config.STT_MODEL})]: {command}")
                except Exception as e:
                    print(f"[STT] Groq transcription failed ({e}); falling back to Google web STT.")
            if not command:
                wav_buffer.seek(0)
                with sr.AudioFile(wav_buffer) as source:
                    audio_data = recognizer.record(source)
                with _recognizer_lock:
                    command = _normalize_stt_text(
                        recognizer.recognize_google(audio_data, language="en-IN")
                    ).lower()
                if command:
                    print(f"[PTT Recognized (Google)]: {command}")

            if command and _command_callback:
                _command_callback(command)
            elif not command:
                _ptt_no_speech_feedback("ptt_empty_command")
            else:
                # Transcript is valid but no handler is registered (bare
                # harness / early boot): never leave the machine stuck in
                # PROCESSING.
                print(f"[PTT] Recognized {command!r} but no command callback is registered.")
                state_machine.transition_to(AssistantState.IDLE, "ptt_no_command_callback")
        except sr.UnknownValueError:
            print("[PTT] Could not understand audio")
            _ptt_no_speech_feedback("ptt_unknown_speech")
        except Exception as e:
            print(f"[PTT Transcribe Error]: {e}")
            _ptt_no_speech_feedback("ptt_transcribe_error")

    threading.Thread(target=process_audio, name="leo-ptt-transcribe", daemon=True).start()


def shutdown_voice() -> None:
    """
    Release voice-input resources on application shutdown.

    Stops any in-progress PTT capture (without transcribing), cancels the
    watchdog, and latches a shutdown flag so late key events cannot reopen the
    microphone. Safe to call multiple times.
    """
    global _voice_shutdown
    _voice_shutdown = True
    try:
        stop_ptt(transcribe=False, reason="ptt_shutdown")
    except Exception:
        pass
    # F1: the continuous ring-buffer stream must be closed on shutdown.
    _close_continuous_stream()


# ============================================================================
# PHASE 1 & 3: HOTKEY EVENT HANDLERS (F12 & F8)
# ============================================================================
def handle_ptt_press() -> None:
    """
    STAGE V1.2: F12 (Push-to-Talk) keypress handler.
    - If State == Speaking: sets stop_audio = True, halts audio, instantly switches to Listening.
    - If State == Idle: initiates standard Push-to-Talk.
    Duplicate key-downs are absorbed by start_ptt()'s session guard.
    """
    if _voice_shutdown:
        return

    current_state = state_machine.current_state

    if current_state == AssistantState.SPEAKING:
        print("\n[Hotkey] F12 pressed during SPEAKING -> INTERRUPTING AUDIO OUTPUT!")
        request_stop_audio()
        state_machine.transition_to(AssistantState.LISTENING, "speech_interrupted_by_user")
        start_ptt()
    elif current_state in (AssistantState.IDLE, AssistantState.LISTENING):
        start_ptt()


def handle_ptt_release() -> None:
    """F12 release handler: concludes audio recording (idempotent)."""
    if _voice_shutdown:
        return
    if is_ptt_recording:
        stop_ptt()


def handle_f8_press() -> None:
    """
    PHASE 1.3: F8 keypress handler.
    Toggles the UI geometry and visibility between Floating Logo (150x150)
    and Maximized/Expanded HUD.
    """
    print("\n[Hotkey] F8 pressed -> Toggling UI between Floating Logo and Maximized HUD.")
    if _toggle_ui_callback:
        _toggle_ui_callback()


# ============================================================================
# STAGE V1.2: F12 PUSH-TO-TALK BINDING
# ============================================================================
# V1.2: PTT moved from Right Alt to F12. Right Alt was unreliable on the HP
# EliteBook (and the library's name mapping for 'right alt' is over-broad,
# see V1.1 history). F12 has a clean single scan-code mapping in the
# `keyboard` library (verified: key_to_scan_codes('f12') == (88,)), is bound
# by no other L.E.O. action (only F8 is used), and resolves at runtime below
# so no scan code is hardcoded blindly.
_PTT_KEY_NAME = 'f12'


def _resolve_ptt_scan_codes() -> tuple[int, ...]:
    """Resolve the PTT key's scan code(s) from the keyboard library itself."""
    codes = keyboard.key_to_scan_codes(_PTT_KEY_NAME)
    return tuple(codes)


def _keyboard_module_key_event(event) -> None:
    """Dispatch one hooked F12 key event (down -> press, up -> release)."""
    if event.event_type == keyboard.KEY_DOWN:
        handle_ptt_press()
    elif event.event_type == keyboard.KEY_UP:
        handle_ptt_release()


def run_global_hotkeys_listener() -> None:
    """
    Register and run global low-level hooks for F8 and F12 using the `keyboard` module,
    with pynput as a resilient secondary fallback hook.
    """
    time.sleep(1.0)
    print("[Global Hotkeys] Initializing 'keyboard' module listeners for F8 and F12...")

    # F1: start the always-on stream + ring reader so an F12 press captures
    # with zero startup delay. Failure is non-fatal: on-demand open remains.
    _start_continuous_stream()

    try:
        # Register F8 for UI toggle
        keyboard.add_hotkey('f8', handle_f8_press)

        # Hook F12 by its library-resolved scan code(s). Verified mapping:
        # key_to_scan_codes('f12') == (88,) — a single unambiguous code, so
        # unlike 'right alt' there is no Left Alt / synthetic-code over-match.
        ptt_codes = _resolve_ptt_scan_codes()
        for code in ptt_codes:
            keyboard.hook_key(code, _keyboard_module_key_event)

        print(f"[Global Hotkeys] 'keyboard' listeners active: [F8 -> Toggle HUD] | [F12 -> PTT/Interrupt] (scan codes: {ptt_codes}).")
    except Exception as e:
        print(f"[Keyboard Module Hook Error]: {e}. Activating pynput hook fallback...")

        # Resilient fallback with pynput. pynput_keyboard.Key.f12 maps to
        # VK_F12 exactly, so no other key can activate PTT.
        def pynput_on_press(key):
            if key == pynput_keyboard.Key.f8:
                handle_f8_press()
            elif key == pynput_keyboard.Key.f12:
                handle_ptt_press()

        def pynput_on_release(key):
            if key == pynput_keyboard.Key.f12:
                handle_ptt_release()

        listener = pynput_keyboard.Listener(on_press=pynput_on_press, on_release=pynput_on_release)
        listener.daemon = True
        listener.start()


def wake_word_listener(speak_func: Optional[Callable[..., None]] = None) -> None:
    """Continuously monitor microphone for the wake word using openWakeWord."""
    global _command_callback, _window_ref
    try:
        openwakeword.utils.download_models()
        model_name = config.DEFAULT_WAKE_WORD_MODEL
        oww_model = Model(wakeword_models=[model_name], inference_framework="onnx")

        format_type, channels, rate, chunk = pyaudio.paInt16, 1, 16000, 1280
        audio = pyaudio.PyAudio()
        stream = audio.open(format=format_type, channels=channels, rate=rate, input=True, frames_per_buffer=chunk)

        print(f"\n[L.E.O.] Wake-word listener active (Listening for: '{model_name}')...")
        spinner, frame_count = ['|', '/', '-', '\\'], 0

        while True:
            data = stream.read(chunk, exception_on_overflow=False)
            audio_frame = np.frombuffer(data, dtype=np.int16)

            frame_count += 1
            if frame_count % 5 == 0:
                symbol = spinner[(frame_count // 5) % len(spinner)]
                sys.stdout.write(f"\r[Listening {symbol}] Mic active...")
                sys.stdout.flush()

            prediction = oww_model.predict(audio_frame)
            for _, score in prediction.items():
                if score > config.WAKE_WORD_CONFIDENCE_THRESHOLD:
                    sys.stdout.write(f"\n\n[Triggered] Wake word detected!\n")
                    sys.stdout.flush()

                    state_machine.transition_to(AssistantState.LISTENING, "wake_word_detected")
                    # Stage 2D: in Tauri mode the shell consumes this event and
                    # ensures the pill is visible/un-minimized (no-activate).
                    from services.hud_events import publish_hud_event
                    publish_hud_event("hud_visibility", {"action": "show"})
                    if _window_ref:
                        try:
                            _window_ref.show()
                            _window_ref.restore()
                        except Exception:
                            pass

                    stream.stop_stream()
                    if speak_func:
                        try:
                            speak_func("Online.", non_blocking=False)
                        except TypeError:
                            speak_func("Online.")

                    consecutive_silence_count = 0
                    while True:
                        state_machine.transition_to(AssistantState.LISTENING, "awaiting_speech_phrase")
                        with _recognizer_lock:
                            with sr.Microphone() as source:
                                recognizer.adjust_for_ambient_noise(source, duration=0.3)
                                try:
                                    recorded_audio = recognizer.listen(source, timeout=5, phrase_time_limit=10)
                                    command = recognizer.recognize_google(recorded_audio).lower()
                                except Exception:
                                    command = ""

                        if command:
                            consecutive_silence_count = 0
                            clean_cmd = command.lower().strip()
                            if any(term in clean_cmd for term in ["sleep", "go to sleep", "nevermind", "that's all", "bye"]):
                                if _command_callback:
                                    _command_callback(command)
                                break
                            if _command_callback:
                                state_machine.transition_to(AssistantState.PROCESSING, "voice_command_dispatched")
                                _command_callback(command)
                        else:
                            consecutive_silence_count += 1
                            if consecutive_silence_count >= 3:
                                if speak_func:
                                    try:
                                        speak_func("Going to standby.", non_blocking=False)
                                    except TypeError:
                                        speak_func("Going to standby.")
                                state_machine.transition_to(AssistantState.IDLE, "voice_timeout_standby")
                                break

                    oww_model.reset()
                    state_machine.transition_to(AssistantState.IDLE, "resuming_wake_word_stream")
                    stream.start_stream()
    except Exception as e:
        print(f"\n[Wake-word Error]: {e}")
        state_machine.transition_to(AssistantState.IDLE, "wake_word_exception")
