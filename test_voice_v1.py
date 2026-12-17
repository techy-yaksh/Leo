"""
Stage V1 tests: Push-to-Talk voice activation + disabled always-on wake word.

These are MOCKED unit tests. They exercise the real control flow of
services/speech_service.py and main.py with fake keyboard hooks, fake PyAudio
streams and a fake speech recognizer. They do NOT touch real hardware.

Mocked here (not verified): Windows F12 key delivery, the actual
microphone capture device, and real Google speech recognition.

Run:  python -m unittest test_voice_v1 -v
"""

import os
import sys
import time
import types
import queue
import threading
import contextlib
import unittest
from unittest import mock


# ==============================================================================
# HARDWARE / OS MODULE STUBS (installed BEFORE importing the app modules)
# ==============================================================================

class _FakeStream:
    def __init__(self):
        self.stopped = True
        self.closed = False

    def start_stream(self):
        self.stopped = False

    def read(self, n, exception_on_overflow=False):
        if self.closed:
            raise IOError("stream closed")
        time.sleep(0.004)
        return b"\x00\x00" * (n // 2)

    def stop_stream(self):
        self.stopped = True

    def close(self):
        self.closed = True


class _FakePyAudio:
    instances = []

    def __init__(self):
        _FakePyAudio.instances.append(self)
        self.opened = []
        self.streams = []

    def open(self, **kwargs):
        if kwargs.get("input"):
            self.opened.append(kwargs)
            stream = _FakeStream()
            self.streams.append(stream)
            return stream
        return _FakeStream()

    def get_sample_size(self, fmt):
        return 2


class _UnknownValueError(Exception):
    pass


class _FakeRecognizer:
    def __init__(self):
        self.energy_threshold = 0
        self.dynamic_energy_threshold = False
        self.recorded = []
        self.google_calls = 0
        self.result = "open notepad"
        self.raise_unknown = False

    def record(self, source):
        self.recorded.append(source)
        return b"fake-audio"

    def recognize_google(self, audio, language="en-IN"):
        self.google_calls += 1
        self.google_language = language
        if self.raise_unknown:
            raise _UnknownValueError()
        return self.result


class _FakeAudioFile:
    def __init__(self, path):
        self.path = path

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeMicrophone:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def adjust_for_ambient_noise(self, *a, **k):
        pass

    def listen(self, *a, **k):
        raise RuntimeError("no microphone in unit test")


def _make_pyaudio():
    m = types.ModuleType("pyaudio")
    m.paInt16 = 8
    m.PyAudio = _FakePyAudio
    return m


def _make_speech_recognition():
    m = types.ModuleType("speech_recognition")
    m.Recognizer = _FakeRecognizer
    m.AudioFile = _FakeAudioFile
    m.Microphone = _FakeMicrophone
    m.UnknownValueError = _UnknownValueError
    return m


class _FakeKbEvent:
    def __init__(self, event_type, name="", scan_code=0, is_keypad=False):
        self.event_type = event_type
        self.name = name
        self.scan_code = scan_code
        self.is_keypad = is_keypad


class _KeyboardStub(types.ModuleType):
    def __init__(self):
        super().__init__("keyboard")
        self.handlers = {}
        self.key_hooks = {}
        self.fail = False
        self.KEY_DOWN = "down"
        self.KEY_UP = "up"

    def add_hotkey(self, name, fn):
        if self.fail:
            raise RuntimeError("hook backend unavailable")
        self.handlers["hotkey:" + name] = fn

    def on_press_key(self, name, fn):
        if self.fail:
            raise RuntimeError("hook backend unavailable")
        self.handlers["press:" + name] = fn

    def on_release_key(self, name, fn):
        if self.fail:
            raise RuntimeError("hook backend unavailable")
        self.handlers["release:" + name] = fn

    # Scan-code map mirroring the REAL keyboard library on Windows
    # (verified via key_to_scan_codes): F12 = (88,), F8 = (66,), F11 = (87,),
    # 'right alt' = (56, 57400) [56 is LEFT ALT], 'alt gr' = (541,).
    SCAN_CODES = {
        "f12": (88,),
        "f8": (66,),
        "f11": (87,),
        "right alt": (56, 57400),
        "left alt": (56,),
        "alt gr": (541,),
    }

    def key_to_scan_codes(self, key):
        if isinstance(key, int):
            return (key,)
        if key in self.SCAN_CODES:
            return self.SCAN_CODES[key]
        raise ValueError(f"Key name {key!r} is not mapped in stub")

    def hook_key(self, key, fn):
        if self.fail:
            raise RuntimeError("hook backend unavailable")
        codes = self.key_to_scan_codes(key)
        for code in codes:
            self.key_hooks.setdefault(code, []).append(fn)

    def fire(self, scan_code, event_type, name="", is_keypad=False):
        for fn in self.key_hooks.get(scan_code, []):
            fn(_FakeKbEvent(event_type, name, scan_code, is_keypad))

    def is_pressed(self, name):
        return False


def _make_pynput():
    kb = types.ModuleType("pynput.keyboard")

    class Key:
        alt_r = object()
        alt_l = object()
        alt_gr = object()
        f8 = object()
        f12 = object()

    class Listener:
        instances = []

        def __init__(self, on_press=None, on_release=None):
            self.on_press = on_press
            self.on_release = on_release
            self.daemon = False
            Listener.instances.append(self)

        def start(self):
            pass

    kb.Key = Key
    kb.Listener = Listener
    pkg = types.ModuleType("pynput")
    pkg.keyboard = kb
    return pkg, kb


def _make_openwakeword():
    utils = types.ModuleType("openwakeword.utils")
    utils.download_models = lambda: None

    model = types.ModuleType("openwakeword.model")

    class Model:
        def __init__(self, *a, **k):
            pass

        def predict(self, frame):
            return {}

        def reset(self):
            pass

    model.Model = Model
    pkg = types.ModuleType("openwakeword")
    pkg.utils = utils
    pkg.model = model
    return pkg, utils, model


def _make_webview():
    m = types.ModuleType("webview")
    m.Window = object
    m.create_window = lambda *a, **k: mock.MagicMock()
    m.start = lambda *a, **k: None
    return m


pyaudio_stub = _make_pyaudio()
sr_stub = _make_speech_recognition()
keyboard_stub = _KeyboardStub()
pynput_pkg, pynput_kb = _make_pynput()
oww_pkg, oww_utils, oww_model = _make_openwakeword()
webview_stub = _make_webview()

sys.modules.update({
    "pyaudio": pyaudio_stub,
    "speech_recognition": sr_stub,
    "keyboard": keyboard_stub,
    "pynput": pynput_pkg,
    "pynput.keyboard": pynput_kb,
    "openwakeword": oww_pkg,
    "openwakeword.utils": oww_utils,
    "openwakeword.model": oww_model,
    "webview": webview_stub,
})

import config  # noqa: E402
from services import hud_events  # noqa: E402
from services.state_service import state_machine, AssistantState  # noqa: E402
import services.speech_service as ss  # noqa: E402
import services.audio_service as audio_service  # noqa: E402


def _wait_for(cond, timeout=2.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


class _ThreadRecorder:
    instances = []

    def __init__(self, target=None, args=(), kwargs=None, daemon=None, name=None):
        self.target = target
        self.args = args
        self.kwargs = kwargs or {}
        self.daemon = daemon
        self.name = name
        _ThreadRecorder.instances.append(self)

    def start(self):
        pass

    def is_alive(self):
        return False

    def join(self, *a):
        pass


class VoiceV1Tests(unittest.TestCase):
    def setUp(self):
        ss._voice_shutdown = False
        ss.is_ptt_recording = False
        ss.ptt_audio_frames = []
        ss.ptt_stream = None
        ss._ptt_started_at = None
        if ss._ptt_watchdog is not None:
            try:
                ss._ptt_watchdog.cancel()
            except Exception:
                pass
        ss._ptt_watchdog = None
        ss._continuous_stream = None
        ss._continuous_reader_alive = False
        ss._continuous_failed = False
        ss._groq_stt_client = None
        _FakePyAudio.instances.clear()
        ss.ptt_pyaudio = _FakePyAudio()
        ss.recognizer = _FakeRecognizer()
        ss._command_callback = None
        ss._window_ref = None
        state_machine.transition_to(AssistantState.IDLE, "test_reset")

    def tearDown(self):
        try:
            ss.shutdown_voice()
        except Exception:
            pass
        time.sleep(0.06)          # let the ring reader observe the shutdown flag
        ss._voice_shutdown = False
        ss._ptt_watchdog = None
        ss._continuous_stream = None
        ss._continuous_reader_alive = False

    # ---- helpers ----
    def _press_with_usable_audio(self, seconds=1.0):
        """Start PTT and make it look like a long, non-empty recording."""
        ss.handle_ptt_press()
        self.assertTrue(ss.is_ptt_recording)
        ss.ptt_audio_frames.extend([b"\x00\x00" * 1024] * 10)
        ss._ptt_started_at = time.time() - seconds

    def _cue_env(self, synth_delay, timeline):
        """Patch the TTS pipeline for deterministic starter-cue tests.

        Synthesis returns b"CHUNK" (optionally after synth_delay seconds).
        Playback is simulated: b"CUE" lasts 0.3 s (interruptible via
        stop_audio), b"CHUNK" lasts 0.02 s; (data, start, end) is recorded.
        """
        def fake_synth(phrase, voice):
            if synth_delay:
                time.sleep(synth_delay)
            return b"CHUNK"

        def fake_play(data, abort_event=None):
            start = time.monotonic()
            if data == b"CUE":
                deadline = start + 0.3
                while time.monotonic() < deadline:
                    if audio_service.stop_audio or (abort_event is not None and abort_event.is_set()):
                        break
                    time.sleep(0.01)
            else:
                time.sleep(0.02)
            timeline.append((data, start, time.monotonic()))
            return True

        stack = contextlib.ExitStack()
        for patcher in (
            mock.patch.object(audio_service, "_starter_cues", {"One moment Sir.": b"CUE"}),
            mock.patch.object(audio_service, "_starter_last_phrase", None),
            mock.patch.object(audio_service, "_starter_cues_enabled", lambda: True),
            mock.patch.object(audio_service, "ensure_audio_driver", lambda: True),
            mock.patch.object(audio_service, "_synthesize_sentence_bytes", side_effect=fake_synth),
            mock.patch.object(audio_service, "_play_sound_bytes", side_effect=fake_play),
            mock.patch.object(audio_service, "_queue_sound_bytes", lambda data, ev=None: True),
            mock.patch.object(audio_service, "_wait_channel_idle", lambda ev=None: True),
        ):
            stack.enter_context(patcher)
        self.addCleanup(audio_service.reset_stop_audio)
        return stack

    def _run_main(self, wake_enabled):
        import main as main_mod
        importlib = __import__("importlib")
        importlib.reload(main_mod)
        _ThreadRecorder.instances = []
        captured = []

        def fake_sleep(*_a, **_k):
            raise KeyboardInterrupt

        with mock.patch.object(main_mod.threading, "Thread", _ThreadRecorder), \
             mock.patch.object(main_mod.pygame.mixer, "init", lambda *a, **k: None), \
             mock.patch.object(main_mod.server_service.productivity_service,
                               "start_scheduler", lambda: None), \
             mock.patch.object(main_mod, "set_window_instance", lambda *a, **k: None), \
             mock.patch.object(main_mod, "set_audio_hud_hooks", lambda *a, **k: None), \
             mock.patch.object(main_mod, "set_speech_callbacks", lambda *a, **k: None), \
             mock.patch.object(main_mod, "shutdown_voice", lambda: captured.append("shutdown")), \
             mock.patch.object(main_mod.time, "sleep", fake_sleep), \
             mock.patch.object(main_mod.config, "WAKE_WORD_ENABLED", wake_enabled), \
             mock.patch.dict(os.environ, {"LEO_TAURI_SHELL": "1"}):
            main_mod.main()
        return list(_ThreadRecorder.instances)

    # ==========================================================================
    # Wake-word: disabled by default, intact, re-enableable, no mic capture
    # ==========================================================================
    def test_01_wake_word_not_started_by_default(self):
        self.assertFalse(config.WAKE_WORD_ENABLED)
        threads = self._run_main(wake_enabled=False)
        targets = [t.target for t in threads]
        self.assertIn(ss.run_global_hotkeys_listener, targets)
        self.assertNotIn(ss.wake_word_listener, targets)

    def test_02_wake_word_implementation_intact(self):
        import inspect
        self.assertTrue(callable(ss.wake_word_listener))
        src = inspect.getsource(ss.wake_word_listener)
        self.assertIn("oww_model.predict", src)
        self.assertIn("openwakeword.utils.download_models", src)
        self.assertIs(ss.Model, oww_model.Model)
        self.assertTrue(hasattr(config, "DEFAULT_WAKE_WORD_MODEL"))
        self.assertTrue(hasattr(config, "WAKE_WORD_CONFIDENCE_THRESHOLD"))

    def test_03_wake_word_can_be_reenabled(self):
        threads = self._run_main(wake_enabled=True)
        targets = [t.target for t in threads]
        self.assertIn(ss.wake_word_listener, targets)

    def test_04_no_wake_mic_capture_when_disabled(self):
        self._run_main(wake_enabled=False)
        opened_inputs = sum(len(inst.opened) for inst in _FakePyAudio.instances)
        self.assertEqual(opened_inputs, 0)
        self.assertFalse(ss.is_ptt_recording)

    def test_04b_startup_standby_mic_closed_no_ptt(self):
        """V1.1: full startup with wake word disabled must leave the state
        machine in Standby, with no PTT session and no open mic stream."""
        self._run_main(wake_enabled=False)
        self.assertEqual(state_machine.current_state, AssistantState.IDLE)
        self.assertFalse(ss.is_ptt_recording)
        self.assertIsNone(ss.ptt_stream)
        self.assertIsNone(ss._ptt_started_at)
        self.assertIsNone(ss._ptt_watchdog)
        self.assertEqual(sum(len(i.opened) for i in _FakePyAudio.instances), 0)
        self.assertFalse(config.WAKE_WORD_ENABLED)

    def test_04c_hud_receives_standby_initial_state(self):
        """V1.1: the state endpoint the HUD polls must report standby before
        any voice activity, so the pill never initializes as Listening."""
        from services import server_service
        client = server_service.app.test_client()
        data = client.get("/get_telemetry").get_json()
        self.assertEqual(data.get("state"), "standby")

    # ==========================================================================
    # F12 PTT lifecycle (V1.2: F12 replaces Right Alt)
    # ==========================================================================
    def test_05_f12_press_starts_recording(self):
        sub = hud_events.register_subscriber()
        try:
            ss.handle_ptt_press()
            self.assertTrue(ss.is_ptt_recording)
            self.assertEqual(state_machine.current_state, AssistantState.LISTENING)
            self.assertEqual(len(ss.ptt_pyaudio.opened), 1)
            self.assertEqual(ss.ptt_pyaudio.opened[0]["rate"], 16000)
            states = []
            while not sub.empty():
                evt = sub.get_nowait()
                if evt["type"] == "state":
                    states.append(evt["data"]["state"])
            self.assertIn("listening", states)
        finally:
            hud_events.unregister_subscriber(sub)

    def test_06_f12_release_stops_recording(self):
        received = []
        ss._command_callback = received.append
        self._press_with_usable_audio()
        ss.handle_ptt_release()
        self.assertFalse(ss.is_ptt_recording)
        self.assertIsNone(ss.ptt_stream)
        self.assertTrue(_wait_for(lambda: ss.recognizer.google_calls == 1))
        self.assertTrue(_wait_for(lambda: received == ["open notepad"]))

    def test_07_alt_keys_do_not_activate_ptt(self):
        """V1.2: the pynput fallback must react to F12 only. Neither Left Alt,
        Right Alt, nor AltGr may start PTT."""
        keyboard_stub.fail = True
        try:
            with mock.patch.object(ss.time, "sleep", lambda *a, **k: None):
                ss.run_global_hotkeys_listener()
        finally:
            keyboard_stub.fail = False
        self.assertTrue(pynput_kb.Listener.instances)
        listener = pynput_kb.Listener.instances[-1]

        for alt_key in (pynput_kb.Key.alt_l, pynput_kb.Key.alt_r, pynput_kb.Key.alt_gr):
            listener.on_press(alt_key)
            self.assertFalse(ss.is_ptt_recording, f"{alt_key} press must not start PTT")
            listener.on_release(alt_key)
            self.assertFalse(ss.is_ptt_recording, f"{alt_key} release must not stop PTT")

        listener.on_press(pynput_kb.Key.f12)
        self.assertTrue(ss.is_ptt_recording)
        listener.on_release(pynput_kb.Key.f12)
        self.assertFalse(ss.is_ptt_recording)

    def test_07b_keyboard_module_binds_f12_only(self):
        """V1.2 regression: the keyboard-module hook must fire ONLY on F12
        (scan code 88). Left Alt (56), Right Alt (57400), the synthetic
        Ctrl+Alt 'alt gr' code (541), and other function keys (66=F8, 87=F11)
        must never start PTT."""
        with mock.patch.object(ss.time, "sleep", lambda *a, **k: None):
            ss.run_global_hotkeys_listener()

        # F12 must be hooked and start recording exactly once per press.
        self.assertIn(88, keyboard_stub.key_hooks)
        keyboard_stub.fire(88, keyboard_stub.KEY_DOWN, name="f12")
        self.assertTrue(ss.is_ptt_recording)
        keyboard_stub.fire(88, keyboard_stub.KEY_UP, name="f12")
        self.assertFalse(ss.is_ptt_recording)

        # Right Alt must be fully removed as a trigger (both scan codes).
        keyboard_stub.fire(57400, keyboard_stub.KEY_DOWN, name="right alt")
        self.assertFalse(ss.is_ptt_recording)
        keyboard_stub.fire(56, keyboard_stub.KEY_DOWN, name="left alt")
        self.assertFalse(ss.is_ptt_recording)

        # Ctrl+Alt synthetic code and other function keys must not trigger.
        keyboard_stub.fire(541, keyboard_stub.KEY_DOWN, name="alt gr")
        self.assertFalse(ss.is_ptt_recording)
        keyboard_stub.fire(66, keyboard_stub.KEY_DOWN, name="f8")
        self.assertFalse(ss.is_ptt_recording)
        keyboard_stub.fire(87, keyboard_stub.KEY_DOWN, name="f11")
        self.assertFalse(ss.is_ptt_recording)

    def test_07c_ptt_key_resolves_from_library(self):
        """The PTT scan code must come from the keyboard library itself
        (verified mapping), not a hardcoded guess."""
        codes = ss._resolve_ptt_scan_codes()
        self.assertEqual(codes, keyboard_stub.key_to_scan_codes('f12'))

    def test_08_duplicate_keydown_single_session(self):
        ss.handle_ptt_press()
        ss.handle_ptt_press()
        ss.handle_ptt_press()
        self.assertTrue(ss.is_ptt_recording)
        self.assertEqual(len(ss.ptt_pyaudio.opened), 1)

    def test_09_duplicate_keyup_harmless(self):
        received = []
        ss._command_callback = received.append
        self._press_with_usable_audio()
        ss.handle_ptt_release()
        ss.handle_ptt_release()
        ss.handle_ptt_release()
        self.assertFalse(ss.is_ptt_recording)
        self.assertTrue(_wait_for(lambda: ss.recognizer.google_calls == 1))
        self.assertEqual(ss.recognizer.google_calls, 1)

    def test_10_very_short_press_safe(self):
        ss.handle_ptt_press()
        ss.handle_ptt_release()
        self.assertFalse(ss.is_ptt_recording)
        self.assertEqual(ss.recognizer.google_calls, 0)
        self.assertEqual(state_machine.current_state, AssistantState.IDLE)

    def test_11_empty_recording_no_processing(self):
        ss.handle_ptt_press()
        ss.ptt_audio_frames = []
        ss._ptt_started_at = time.time() - 1.0
        ss.handle_ptt_release()
        self.assertFalse(ss.is_ptt_recording)
        self.assertEqual(ss.recognizer.google_calls, 0)
        self.assertEqual(state_machine.current_state, AssistantState.IDLE)

    def test_12_recording_not_active_after_release(self):
        self._press_with_usable_audio()
        ss.handle_ptt_release()
        self.assertFalse(ss.is_ptt_recording)
        self.assertIsNone(ss.ptt_stream)
        self.assertIsNone(ss._ptt_started_at)
        self.assertIsNone(ss._ptt_watchdog)

    def test_13_shutdown_cleans_up_recording(self):
        ss.handle_ptt_press()
        stream = ss.ptt_stream
        ss.shutdown_voice()
        self.assertTrue(ss._voice_shutdown)
        self.assertFalse(ss.is_ptt_recording)
        self.assertIsNone(ss.ptt_stream)
        self.assertTrue(stream.stopped and stream.closed)
        self.assertIsNone(ss._ptt_watchdog)
        self.assertEqual(ss.recognizer.google_calls, 0)

    def test_13b_key_events_ignored_after_shutdown(self):
        ss.shutdown_voice()
        ss.handle_ptt_press()
        self.assertFalse(ss.is_ptt_recording)
        self.assertEqual(len(ss.ptt_pyaudio.opened), 0)

    # ==========================================================================
    # F1/F2/F3: warm mic, Groq Whisper STT, PROCESSING->IDLE race guard
    # ==========================================================================
    def test_13c_ring_buffer_capture_zero_cycling(self):
        """F1: with the continuous ring stream running, F12 capture needs NO
        PyAudio.open() and NO stop/start cycling; frames land in the buffer."""
        ss._continuous_stream = _FakeStream()
        reader = threading.Thread(target=ss._ring_reader_loop, daemon=True)
        reader.start()
        self.assertTrue(_wait_for(lambda: ss._continuous_reader_alive))
        ss.handle_ptt_press()
        self.assertTrue(ss.is_ptt_recording)
        self.assertIsNone(ss.ptt_stream)             # ring mode, no per-press stream
        self.assertEqual(len(ss.ptt_pyaudio.opened), 0)
        self.assertTrue(_wait_for(lambda: len(ss.ptt_audio_frames) >= 3, timeout=1.0))
        ss._ptt_started_at = time.time() - 1.0
        ss.handle_ptt_release()
        self.assertIsNotNone(ss._continuous_stream)  # stream kept running
        self.assertFalse(ss._continuous_stream.closed)
        self.assertFalse(ss.is_ptt_recording)

    def test_13d_shutdown_closes_continuous_stream(self):
        """F1: shutdown must stop and close the always-on ring stream."""
        stream = _FakeStream()
        ss._continuous_stream = stream
        ss._continuous_reader_alive = True
        ss.shutdown_voice()
        self.assertIsNone(ss._continuous_stream)
        self.assertTrue(stream.closed)

    def test_13e_no_speech_race_guard_skips_idle(self):
        """F3: an in-flight PROCESSING outcome must NOT clobber a new F12
        session back to IDLE (the guard inside _ptt_no_speech_feedback)."""
        ss.handle_ptt_press()
        self.assertTrue(ss.is_ptt_recording)
        ss._ptt_no_speech_feedback("ptt_empty_command")
        self.assertEqual(state_machine.current_state, AssistantState.LISTENING)
        # Without an active new session (normal PROCESSING state) the same
        # outcome returns to IDLE as before.
        ss.is_ptt_recording = False
        state_machine.transition_to(AssistantState.PROCESSING, "test_processing")
        ss._ptt_no_speech_feedback("ptt_empty_command")
        self.assertEqual(state_machine.current_state, AssistantState.IDLE)

    def test_14_groq_whisper_primary_stt(self):
        """F2: with a Groq client configured, transcription goes through the
        Groq endpoint (correct model/language/format) and Google is skipped."""
        received = []
        captured_kwargs = {}

        class _FakeTranscriptions:
            def create(self, **kwargs):
                captured_kwargs.update(kwargs)
                return "Hello There"

        class _FakeAudio:
            transcriptions = _FakeTranscriptions()

        class _FakeGroqClient:
            audio = _FakeAudio()

            def with_options(self, **kwargs):
                captured_kwargs.update(kwargs)
                return self

        ss._groq_stt_client = _FakeGroqClient()
        ss._command_callback = received.append
        self._press_with_usable_audio()
        ss.handle_ptt_release()
        self.assertTrue(_wait_for(lambda: received == ["hello there"]))
        self.assertEqual(ss.recognizer.google_calls, 0)
        self.assertEqual(captured_kwargs.get("model"), config.STT_MODEL)
        self.assertEqual(captured_kwargs.get("language"), config.STT_LANGUAGE)
        self.assertEqual(captured_kwargs.get("response_format"), "text")

    def test_14b_groq_failure_falls_back_to_google(self):
        """F2: a Groq endpoint error/timeout must transparently fall back to
        recognizer.recognize_google(language='en-IN')."""
        received = []

        class _FakeTranscriptions:
            def create(self, **kwargs):
                raise RuntimeError("simulated groq outage")

        class _FakeAudio:
            transcriptions = _FakeTranscriptions()

        class _FakeGroqClient:
            audio = _FakeAudio()

            def with_options(self, **kwargs):
                return self

        ss._groq_stt_client = _FakeGroqClient()
        ss._command_callback = received.append
        self._press_with_usable_audio()
        ss.handle_ptt_release()
        self.assertTrue(_wait_for(lambda: received == ["open notepad"]))
        self.assertEqual(ss.recognizer.google_calls, 1)

    def test_14c_empty_speech_publishes_notice_event(self):
        """F3: unintelligible/empty speech publishes a lightweight HUD notice
        (no silent drop, no TTS round-trip)."""
        sub = hud_events.register_subscriber()
        try:
            ss.recognizer.result = ""
            self._press_with_usable_audio()
            ss.handle_ptt_release()
            self.assertTrue(_wait_for(lambda: not sub.empty()))
            notices = []
            while not sub.empty():
                evt = sub.get_nowait()
                if evt["type"] == "notice":
                    notices.append(evt["data"]["message"])
            self.assertTrue(notices)
        finally:
            hud_events.unregister_subscriber(sub)

    def test_14d_first_chunk_split_lower_threshold(self):
        """TTS latency: the FIRST chunk of a response may split on a clause
        boundary (,;:) once it reaches 24 chars; later chunks still require
        the 40-char phrase threshold."""
        buf = "Absolutely right away then, I will open the notepad application for you."
        first, remainder = audio_service.extract_complete_sentences(buf, first_chunk=True)
        self.assertEqual(first, ["Absolutely right away then,"])
        self.assertTrue(remainder.startswith("I will"))
        later, remainder2 = audio_service.extract_complete_sentences(buf, first_chunk=False)
        self.assertEqual(later, [])                       # 27 chars < 40: held
        self.assertEqual(remainder2, buf)

        buf2 = "I will open the notepad application for you right now, and then check the weather for you."
        chunks, _ = audio_service.extract_complete_sentences(buf2, first_chunk=False)
        self.assertEqual(chunks, ["I will open the notepad application for you right now,"])

    # ==========================================================================
    # Sir prosody + delayed starter cues
    # ==========================================================================
    def test_14e_sir_comma_smoothing(self):
        """Pre-vocative commas before 'Sir' are dropped for in-stride speech."""
        self.assertEqual(
            audio_service.clean_tts_text("All systems nominal, Sir."),
            "All systems nominal Sir.",
        )
        self.assertEqual(
            audio_service.clean_tts_text("Right away, sir - opening VS Code."),
            "Right away sir - opening VS Code.",
        )

    def test_14f_butler_prompt_compact_no_trailing_sir(self):
        """The butler prompt must forbid trailing ', Sir.' and stay compact."""
        from services.agent_service import get_system_prompt
        from services.vision_service import _vision_persona_prefix
        prompt = get_system_prompt("butler")
        self.assertIn("NEVER append", prompt)
        self.assertIn('", Sir."', prompt)
        self.assertLess(len(prompt) / 4.2, 210)     # ~<210 tokens (len/4.2 estimate)
        vision = _vision_persona_prefix()
        self.assertIn("never as a trailing", vision)

    def test_15a_starter_cue_skipped_on_fast_response(self):
        """Chunk 0 within 600 ms -> timer cancelled, no cue plays."""
        timeline = []
        with self._cue_env(synth_delay=0.05, timeline=timeline):
            audio_service._execute_speech_worker("Hello there.", config.TTS_VOICE)
        self.assertFalse([t for t in timeline if t[0] == b"CUE"])
        self.assertTrue([t for t in timeline if t[0] == b"CHUNK"])

    def test_15b_starter_cue_plays_once_then_chunk0_no_overlap(self):
        """Chunk 0 after 600 ms -> exactly one cue; chunk 0 waits for it."""
        timeline = []
        with self._cue_env(synth_delay=0.9, timeline=timeline):
            audio_service._execute_speech_worker("Hello there.", config.TTS_VOICE)
        cues = [t for t in timeline if t[0] == b"CUE"]
        chunks = [t for t in timeline if t[0] == b"CHUNK"]
        self.assertEqual(len(cues), 1)
        self.assertTrue(chunks)
        # Cue fully finished (end) before chunk 0 started (zero overlap).
        self.assertLessEqual(cues[0][2], chunks[0][1] + 0.02)

    def test_15c_starter_cue_aborted_by_f12(self):
        """request_stop_audio() during the cue aborts cue + chunk 0."""
        timeline = []
        result = {}
        phrase_queue: "queue.Queue" = queue.Queue()
        phrase_queue.put("Hello there.")
        phrase_queue.put(audio_service._STREAM_END)
        with self._cue_env(synth_delay=0.9, timeline=timeline):
            worker = threading.Thread(
                target=lambda: result.update(reason=audio_service._run_speech_pipeline(
                    phrase_queue, "t", config.TTS_VOICE, None, None, 1, None)),
                daemon=True,
            )
            worker.start()
            time.sleep(0.7)                      # cue is now playing
            audio_service.request_stop_audio()
            worker.join(timeout=8)
        self.assertEqual(result.get("reason"), "interrupted")
        self.assertFalse([t for t in timeline if t[0] == b"CHUNK"])

    # ==========================================================================
    # Expanded HUD: structured prompts + smart summary speech
    # ==========================================================================
    def test_16a_expanded_prompt_is_structured_collapsed_is_concise(self):
        from services.agent_service import get_system_prompt
        expanded = get_system_prompt("butler", is_expanded=True)
        collapsed = get_system_prompt("butler", is_expanded=False)
        for marker in ("###", "**", "|", "```python", "```bash"):
            self.assertIn(marker, expanded)
        self.assertIn("NEVER append", expanded)
        self.assertLess(len(expanded) / 4.2, 260)     # ~220-260 tokens max
        self.assertNotIn("###", collapsed)
        self.assertNotIn("| Column", collapsed)

    def test_16b_summary_only_speech_gate(self):
        """Expanded HUD: speak only the opening summary + ONE handoff cue."""
        stream = (
            "Here is how it works Sir.\n\n### Steps\n- **Step 1:** Do X\n"
            "```python\nprint(1)\n```"
        )
        with mock.patch.object(audio_service.SpeechSession, "_ensure_worker", lambda self: None):
            session = audio_service.SpeechSession(summary_only=True)
            session.feed(stream)
            session.end()
        items = []
        while not session._phrase_queue.empty():
            item = session._phrase_queue.get_nowait()
            if item is not audio_service._STREAM_END:
                items.append(item)
        spoken = " ".join(items)
        # The handoff cue goes through clean_tts_text(), so the pre-vocative
        # comma is smoothed away ("...display Sir.") - that is the desired
        # in-stride delivery.
        self.assertEqual(
            spoken,
            "Here is how it works Sir. I've laid out the full breakdown on your display Sir.",
        )
        self.assertNotIn("Step 1", spoken)
        self.assertNotIn("print(1)", spoken)
        self.assertNotIn("code snippet", spoken)       # no double cue

    def test_16c_full_speech_mode_speaks_everything(self):
        """Collapsed mode (or read-all): full text with the code-block cue."""
        stream = (
            "Here is how it works Sir.\n\n### Steps\n- **Step 1:** Do X\n"
            "```python\nprint(1)\n```"
        )
        with mock.patch.object(audio_service.SpeechSession, "_ensure_worker", lambda self: None):
            session = audio_service.SpeechSession(summary_only=False)
            session.feed(stream)
            session.end()
        items = []
        while not session._phrase_queue.empty():
            item = session._phrase_queue.get_nowait()
            if item is not audio_service._STREAM_END:
                items.append(item)
        spoken = " ".join(items)
        self.assertIn("Step 1", spoken)
        self.assertIn("code snippet", spoken)
        self.assertNotIn("print(1)", spoken)
        self.assertNotIn("full breakdown", spoken)

    def test_16d_summarize_for_speech_helper(self):
        text = "Sir, the build is green.\n\n### Details\n- **Tests:** 42 passed"
        self.assertEqual(
            audio_service.summarize_for_speech(text),
            "Sir, the build is green. I've laid out the full breakdown on your display, Sir.",
        )

    def test_16e_execute_intent_expanded_speaks_summary_only(self):
        from services import server_service
        response = "All good Sir.\n\n### Details\n- **A:** b"
        with mock.patch.object(server_service, "process_agent_command",
                               return_value=response) as agent_mock, \
             mock.patch.object(server_service, "speak") as speak_mock:
            reply = server_service.execute_intent("status report", expanded=True)
        self.assertEqual(reply, response)
        agent_mock.assert_called_once_with("status report", is_expanded=True, surface="pill", profile_id=None)
        speak_mock.assert_called_once()
        spoken = speak_mock.call_args[0][0]
        self.assertIn("full breakdown on your display, Sir.", spoken)
        self.assertNotIn("###", spoken)

    def test_16f_read_all_override_speaks_full_text(self):
        from services import server_service
        response = "All good Sir.\n\n### Details\n- **A:** b"
        with mock.patch.object(server_service, "process_agent_command",
                               return_value=response), \
             mock.patch.object(server_service, "speak") as speak_mock:
            server_service.execute_intent("read it all aloud", expanded=True)
        speak_mock.assert_called_once_with(response, non_blocking=True)

    def test_16g_stream_command_propagates_expanded_and_summary(self):
        """SSE endpoint: body flag -> agent is_expanded + SpeechSession summary_only."""
        from services import server_service
        recorded = {}

        class FakeSession:
            def __init__(self, t_ref=None, summary_only=False):
                recorded["summary_only"] = summary_only
                self.fed = []
                self.is_finished = False
            def feed(self, sentence):
                self.fed.append(sentence)
            def end(self):
                self.is_finished = True

        def fake_stream(user_text, is_expanded=False, surface="pill", profile_id=None):
            recorded["user_text"] = user_text
            recorded["is_expanded"] = is_expanded
            recorded["surface"] = surface
            yield {"type": "token", "data": "Hello Sir.\n\n### Steps\n"}
            yield {"type": "token", "data": "- **Step 1:** Go."}
            yield {"type": "final", "data": "Hello Sir.\n\n### Steps\n- **Step 1:** Go."}

        with mock.patch.object(server_service, "SpeechSession", FakeSession), \
             mock.patch.object(server_service, "process_agent_command_stream", fake_stream):
            client = server_service.app.test_client()
            resp = client.post("/stream_command",
                               json={"command": "status", "expanded": True})
            body = resp.get_data(as_text=True)
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(recorded["is_expanded"])
            self.assertTrue(recorded["summary_only"])
            self.assertIn('"type": "final"', body)
            self.assertIn("### Steps", body)

            recorded.clear()
            client.post("/stream_command", json={"command": "status", "expanded": False})
            self.assertFalse(recorded["is_expanded"])
            self.assertFalse(recorded["summary_only"])

            recorded.clear()
            client.post("/stream_command",
                        json={"command": "read it all aloud", "expanded": True})
            self.assertTrue(recorded["is_expanded"])
            self.assertFalse(recorded["summary_only"])   # explicit read-all wins

    # ==========================================================================
    # Preserved pipelines
    # ==========================================================================
    def test_14_speaking_interruption_preserved(self):
        state_machine.transition_to(AssistantState.SPEAKING, "test_speaking")
        with mock.patch.object(ss, "request_stop_audio") as stop_mock:
            ss.handle_ptt_press()
        stop_mock.assert_called_once()
        self.assertTrue(ss.is_ptt_recording)
        self.assertEqual(state_machine.current_state, AssistantState.LISTENING)

    def test_15_recognition_pipeline_receives_finalized_audio(self):
        received = []
        ss._command_callback = received.append
        ss.recognizer.result = "what is the weather"
        self._press_with_usable_audio()
        ss.handle_ptt_release()
        self.assertTrue(_wait_for(lambda: ss.recognizer.google_calls == 1))
        self.assertTrue(_wait_for(lambda: received == ["what is the weather"]))
        self.assertTrue(ss.recognizer.recorded)
        self.assertIsInstance(ss.recognizer.recorded[0], _FakeAudioFile)

    def test_16_tts_and_response_pipeline_unchanged(self):
        from services import server_service
        self.assertTrue(callable(audio_service.speak))
        self.assertTrue(hasattr(audio_service, "SpeechSession"))
        with mock.patch.object(server_service, "process_agent_command",
                               mock.MagicMock(return_value="Test reply.")) as agent_mock, \
             mock.patch.object(server_service, "speak") as speak_mock:
            reply = server_service.execute_intent("hello there")
        agent_mock.assert_called_once_with("hello there", is_expanded=False, surface="pill", profile_id=None)
        self.assertEqual(reply, "Test reply.")
        speak_mock.assert_called_once_with("Test reply.", non_blocking=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
