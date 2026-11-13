"""
==============================================================================
PHASE 3: INTERRUPTIBLE AUDIO SYSTEM & THREAD-SAFE TTS
==============================================================================
Provides a non-blocking, interruptible Text-to-Speech pipeline.
Implements the global `stop_audio = False` interruption flag checked throughout
the playback loop. If Right Alt is pressed while speaking, the playback aborts
immediately and returns the state machine to Listening.

PHASE 1: PIPELINE OPTIMIZATION
==============================================================================
Sentence synthesis now runs through a bounded worker pool (default 2 concurrent
Edge-TTS requests) instead of a single sequential loop. Results are pushed into
an ordered gate so playback always follows the original sentence order, while
generation races ahead to keep the playback queue fed. Fixed inter-segment
sleeps were removed; a failed sentence is retried a bounded number of times
with exponential backoff and never breaks sentence ordering or deadlocks.
"""

import os
import re
import sys
import uuid
import queue
import asyncio
import tempfile
import threading
import time
from collections import OrderedDict
from typing import Callable, Optional

import edge_tts
import pygame

import config
from services.state_service import state_machine, AssistantState

# Fallback offline TTS engine import
try:
    import pyttsx3
    HAS_PYTTSX3 = True
except ImportError:
    HAS_PYTTSX3 = False

_window_instance = None
_playback_lock = threading.Lock()

# ============================================================================
# PHASE 3.2: GLOBAL INTERRUPT BOOLEAN FLAG
# ============================================================================
stop_audio: bool = False

# ============================================================================
# PHASE 1: PIPELINE TUNING CONSTANTS
# ============================================================================
# Maximum simultaneous Edge-TTS synthesis requests.
TTS_MAX_CONCURRENT_REQUESTS = 2
# Bounded retries per sentence (attempts = TTS_MAX_SYNTHESIS_ATTEMPTS + retries
# is expressed explicitly as TTS_MAX_SYNTHESIS_ATTEMPTS below).
TTS_MAX_SYNTHESIS_ATTEMPTS = 3
# Exponential backoff base delay in seconds (delays: 0.5, 1.0, 2.0, ... capped).
TTS_RETRY_BACKOFF_BASE = 0.5
# Upper bound on a single retry wait so interruption stays responsive.
TTS_RETRY_BACKOFF_MAX = 4.0
# How long the ordered gate waits for the next *expected* sentence before
# declaring starvation (generation should always be far ahead of playback).
TTS_GATE_TIMEOUT = 60.0
# Poll interval while waiting on the completion queue (keeps stop_audio checks
# responsive without busy-spinning).
TTS_QUEUE_POLL_INTERVAL = 0.02
# Safety join timeout for worker threads during shutdown/cleanup.
TTS_WORKER_JOIN_TIMEOUT = 10.0


def request_stop_audio() -> None:
    """
    PHASE 3.3: Set stop_audio = True and immediately halt active sound card output.
    Called when the user presses 'Right Alt' while State == Speaking.
    """
    global stop_audio
    print("\n[TTS Pipeline] >>> request_stop_audio() CALLED: Interruption flag raised. <<<")
    stop_audio = True
    try:
        if pygame.mixer.get_init():
            pygame.mixer.music.stop()
            pygame.mixer.music.unload()
    except Exception as e:
        print(f"[Stop Audio Error]: {e}")


def reset_stop_audio() -> None:
    """Reset the interrupt flag for subsequent playback runs."""
    global stop_audio
    stop_audio = False


def set_audio_hud_hooks(window=None) -> None:
    """Register window handle for direct JS state updates."""
    global _window_instance
    _window_instance = window


def ensure_audio_driver() -> bool:
    """Ensure Pygame audio mixer is active and ready for playback."""
    try:
        if not pygame.mixer.get_init():
            print("[Audio Driver] Initializing Pygame mixer (44100Hz, 16-bit, stereo)...")
            pygame.mixer.init(frequency=44100, size=-16, channels=2, buffer=2048)
            print("[Audio Driver] Mixer successfully initialized.")
        return True
    except Exception as e:
        print(f"[Audio Driver Error] Failed to initialize sound card driver: {e}")
        return False


def clean_tts_text(text: str) -> str:
    """Clean markdown markers, code symbols, and URLs for natural pronunciation."""
    if not text:
        return ""
    text = re.sub(r'[*_~`#>]', '', text)
    text = re.sub(r'https?://\S+', 'link', text)
    return re.sub(r'\s+', ' ', text).strip()


def _speak_offline_fallback(clean_text: str) -> None:
    """Offline fallback using Windows SAPI / pyttsx3."""
    global stop_audio
    if stop_audio:
        return

    print("[TTS Fallback] Executing offline local speech synthesis via pyttsx3/SAPI...")
    if not HAS_PYTTSX3:
        print("[TTS Fallback Error] pyttsx3 is not installed. Unable to speak offline.")
        return

    try:
        engine = pyttsx3.init()
        engine.setProperty('rate', 185)
        voices = engine.getProperty('voices')
        if voices:
            engine.setProperty('voice', voices[0].id)
        engine.say(clean_text)
        engine.runAndWait()
        print("[TTS Fallback] Offline speech playback completed.")
    except Exception as ex:
        print(f"[TTS Fallback Critical Error] Failed to speak with pyttsx3: {ex}")


def _cleanup_temp_file(file_path: str) -> None:
    """Delete a temporary audio file, retrying briefly on Windows file locks."""
    if not file_path:
        return
    for _ in range(5):
        try:
            if os.path.exists(file_path):
                os.remove(file_path)
            return
        except PermissionError:
            time.sleep(0.04)
        except Exception:
            return


def _retry_backoff_delay(attempt: int) -> float:
    """Compute the bounded exponential backoff delay for a given retry attempt."""
    delay = TTS_RETRY_BACKOFF_BASE * (2 ** max(0, attempt))
    return min(delay, TTS_RETRY_BACKOFF_MAX)


def _interruptible_sleep(seconds: float) -> bool:
    """
    Sleep in small slices so interruption stays responsive.
    Returns True if the full sleep completed, False if stop_audio was raised.
    """
    deadline = time.time() + seconds
    while time.time() < deadline:
        if stop_audio:
            return False
        remaining = deadline - time.time()
        if remaining <= 0:
            break
        time.sleep(min(0.02, remaining))
    return not stop_audio


def _synthesize_sentence(phrase: str, voice: str, out_path: str) -> bool:
    """
    Synthesize a single sentence to `out_path` with bounded retries and
    exponential backoff. Returns True on success, False on terminal failure.
    Temp file is cleaned up on failure. Honors stop_audio between attempts.
    """
    if stop_audio:
        return False

    last_error: Optional[Exception] = None
    for attempt in range(TTS_MAX_SYNTHESIS_ATTEMPTS):
        if stop_audio:
            return False
        try:
            asyncio.run(edge_tts.Communicate(phrase, voice, rate=config.TTS_RATE).save(out_path))
            # Guard against a service returning an empty/invalid file.
            if os.path.exists(out_path) and os.path.getsize(out_path) > 0:
                return True
            last_error = RuntimeError("synthesis produced empty audio file")
        except Exception as exc:
            last_error = exc
            _cleanup_temp_file(out_path)

        if attempt < TTS_MAX_SYNTHESIS_ATTEMPTS - 1:
            delay = _retry_backoff_delay(attempt)
            print(f"[TTS Retry] Sentence attempt {attempt + 1} failed ({last_error}). Retrying in {delay:.2f}s...")
            if not _interruptible_sleep(delay):
                _cleanup_temp_file(out_path)
                return False

    print(f"[TTS Error] Sentence synthesis failed after {TTS_MAX_SYNTHESIS_ATTEMPTS} attempts: {last_error}")
    _cleanup_temp_file(out_path)
    return False


def _play_audio_file(file_path: str) -> bool:
    """
    PHASE 3.1 / PHASE 1: Play a single audio file chunk via pygame.

    Loads and plays back-to-back with no fixed delay (the previous chunk has
    already fully finished before this is called, so SDL's load() cancelling the
    prior track is harmless). Polls get_busy() at ~30 FPS and checks the global
    stop_audio flag for instantaneous interruption. Returns True if the file
    completed naturally, False if interrupted or it could not be played.
    Guarantees temp-file cleanup and mixer resource release on every path.
    """
    global stop_audio
    if not os.path.exists(file_path):
        return False

    if stop_audio:
        print("[TTS Interrupted] stop_audio=True detected before loading audio. Aborting.")
        return False

    try:
        pygame.mixer.music.load(file_path)
        pygame.mixer.music.play()

        # PHASE 3.3: Interrupt check loop
        while pygame.mixer.music.get_busy():
            if stop_audio:
                print("[TTS Interrupted] stop_audio=True detected while playing! Halting audio.")
                pygame.mixer.music.stop()
                pygame.mixer.music.unload()
                return False
            pygame.time.Clock().tick(30)

        pygame.mixer.music.unload()
        return True
    except Exception as e:
        print(f"[Audio Playback Error] {e}")
        return False
    finally:
        _cleanup_temp_file(file_path)


def _execute_speech_worker(clean_text: str, voice: str) -> None:
    """
    PHASE 3.1 / PHASE 1: Internal synchronous speech execution routine run
    strictly inside its own dedicated background thread to prevent GUI
    freezing. Continually inspects `stop_audio` to enable instant interruption.

    PHASE 1 pipeline: a bounded pool of worker threads synthesizes sentences
    concurrently (up to TTS_MAX_CONCURRENT_REQUESTS in flight), pushing results
    into an ordered gate. The playback loop consumes the gate strictly in
    original sentence order, so out-of-order generation can never reorder
    speech. Failed sentences are retried with bounded exponential backoff and,
    if they ultimately fail, skipped without breaking order or deadlocking.
    """
    global _window_instance, stop_audio

    # Reset interrupt flag before starting new speech turn
    reset_stop_audio()

    with _playback_lock:
        print(f"\n[TTS Pipeline] Processing speech ({len(clean_text)} chars): \"{clean_text[:60]}...\"")

        # PHASE 2: State Machine transition to SPEAKING
        state_machine.transition_to(AssistantState.SPEAKING, "audio_playback_started")
        if _window_instance:
            try:
                _window_instance.evaluate_js("window.setHudState && window.setHudState('speaking');")
            except Exception:
                pass

        # Split into sentence chunks for instant zero-lag start
        raw_chunks = re.split(r'(?<=[.!?])\s+', clean_text)
        phrases = [c.strip() for c in raw_chunks if len(c.strip()) > 0]
        if not phrases:
            phrases = [clean_text]
        phrase_count = len(phrases)

        print(f"[TTS Pipeline] Split text into {phrase_count} sentence chunk(s).")

        # Ensure audio hardware is online
        if not ensure_audio_driver():
            print("[TTS Warning] Pygame mixer unavailable. Falling back to pyttsx3.")
            _speak_offline_fallback(clean_text)
            _reset_hud_state()
            return

        # ---- PHASE 1: Concurrent generation with ordered playback gate ----
        # Unique temp file per sentence index so concurrent workers never
        # collide on the same path.
        run_id = uuid.uuid4().hex[:6]
        chunk_paths = [
            os.path.join(tempfile.gettempdir(), f"leo_{run_id}_p{idx}.mp3")
            for idx in range(phrase_count)
        ]

        # completion_queue: (index, bool success). Bounded only by phrase_count
        # so it can never grow unbounded or deadlock.
        completion_queue: "queue.Queue[tuple[int, bool]]" = queue.Queue()
        # ordered: index -> bool success for finished-but-not-yet-played chunks.
        ordered: "OrderedDict[int, bool]" = OrderedDict()
        order_lock = threading.Lock()

        # Bounded concurrency: shared semaphore caps in-flight requests at 2.
        gen_semaphore = threading.Semaphore(TTS_MAX_CONCURRENT_REQUESTS)
        # Mutual-exclusion gate so exactly one worker advances the phrase cursor.
        dispatch_lock = threading.Lock()
        next_dispatch = {"i": 0}
        # Set when the playback turn ends early (interruption or first-chunk
        # fallback) so workers stop claiming new sentences without wasting
        # further synthesis calls.
        turn_abort = threading.Event()

        def _generation_worker() -> None:
            """Pulls the next unclaimed phrase and synthesizes it concurrently."""
            while True:
                if stop_audio or turn_abort.is_set():
                    return
                with dispatch_lock:
                    if next_dispatch["i"] >= phrase_count:
                        return
                    index = next_dispatch["i"]
                    next_dispatch["i"] += 1

                gen_semaphore.acquire()
                try:
                    if stop_audio or turn_abort.is_set():
                        # Skip synthesis on interruption/abort; still publish the
                        # slot so the gate can settle and workers can exit cleanly.
                        completion_queue.put((index, False))
                        return
                    ok = _synthesize_sentence(phrases[index], voice, chunk_paths[index])
                    completion_queue.put((index, ok))
                finally:
                    gen_semaphore.release()

        # Start the bounded pool (capped at phrase_count, minimum 1).
        pool_size = max(1, min(TTS_MAX_CONCURRENT_REQUESTS, phrase_count))
        workers = [
            threading.Thread(target=_generation_worker, name=f"leo-tts-gen-{n}", daemon=True)
            for n in range(pool_size)
        ]
        for w in workers:
            w.start()

        # ---- PHASE 1: Playback loop with ordered gate (no fixed sleeps) ----
        play_cursor = 0
        starvation_deadline = None
        first_chunk_handled = False
        playback_ok = True

        try:
            while play_cursor < phrase_count:
                # Interruption check: bail immediately if requested.
                if stop_audio:
                    print("[TTS Pipeline] Interruption flag active during playback. Breaking.")
                    break

                # Try to hand the expected sentence to playback immediately if
                # it has already finished generating (fast path, no sleep).
                with order_lock:
                    ready = play_cursor in ordered
                if ready:
                    with order_lock:
                        success = ordered.pop(play_cursor, False)
                    chunk_index = play_cursor
                    play_cursor += 1
                    starvation_deadline = None

                    if not success:
                        # Preserve order: a failed sentence is skipped, and we
                        # continue with the next one (workers already advanced).
                        if chunk_index == 0 and not first_chunk_handled:
                            # Legacy behavior: if the *first* chunk fails to
                            # synthesize, fall back to the offline engine for
                            # the entire text so the user still gets a spoken
                            # reply rather than silence.
                            first_chunk_handled = True
                            turn_abort.set()
                            print("[TTS Pipeline] First chunk synthesis failed; falling back to offline TTS.")
                            if not stop_audio:
                                _speak_offline_fallback(clean_text)
                            playback_ok = False
                            break
                        first_chunk_handled = True
                        print(f"[TTS Pipeline] Sentence {chunk_index} failed synthesis; skipping.")
                        continue
                    first_chunk_handled = True

                    chunk_path = chunk_paths[chunk_index]
                    # Flushed handoff: load+play back-to-back with no sleep. SDL
                    # cancels the prior track on load(), which is safe here because
                    # the previous track already finished (get_busy() == False).
                    if not _play_audio_file(chunk_path):
                        playback_ok = False
                        break
                    continue

                # Expected sentence not ready yet -> wait on the completion queue.
                # Bounded timeout keeps the gate responsive to stop_audio and to
                # terminal worker failure (prevents deadlock).
                try:
                    index, success = completion_queue.get(timeout=TTS_QUEUE_POLL_INTERVAL)
                except queue.Empty:
                    # Poll timeout: track starvation for diagnostics, and break
                    # once generation is provably fully drained and the expected
                    # sentence is still absent (it must have failed and been
                    # consumed already, or no worker is alive to publish it).
                    now = time.time()
                    if starvation_deadline is None:
                        starvation_deadline = now

                    generation_drained = False
                    with dispatch_lock:
                        if next_dispatch["i"] >= phrase_count:
                            generation_drained = True
                    if generation_drained:
                        with order_lock:
                            pending_expected = play_cursor in ordered
                        workers_alive = any(w.is_alive() for w in workers)
                        if not pending_expected and not workers_alive:
                            print("[TTS Pipeline] Generation drained without expected sentence; ending gate.")
                            break

                    if now - starvation_deadline > TTS_GATE_TIMEOUT:
                        print("[TTS Pipeline] Gate starvation timeout; aborting playback.")
                        break
                    continue

                with order_lock:
                    ordered[index] = success

            # Clean completion: drain any remaining completions so workers are
            # never left blocked on a full queue (bounded, so no unbounded work).
            while True:
                try:
                    completion_queue.get_nowait()
                except queue.Empty:
                    break

        finally:
            # Signal workers to stop claiming new sentences, then guarantee they
            # terminate and all temp files are reclaimed.
            turn_abort.set()
            for w in workers:
                w.join(timeout=TTS_WORKER_JOIN_TIMEOUT)
            for p in chunk_paths:
                _cleanup_temp_file(p)
            # Release mixer resources regardless of exit path.
            try:
                if pygame.mixer.get_init():
                    pygame.mixer.music.stop()
                    pygame.mixer.music.unload()
            except Exception:
                pass

        if playback_ok:
            print("[TTS Pipeline] Speech playback completed.")
        _reset_hud_state()


def _reset_hud_state() -> None:
    """Reset HUD state back to IDLE / Standby if not actively listening."""
    global _window_instance
    # Only reset to IDLE if the state wasn't switched to LISTENING during interruption
    if state_machine.current_state == AssistantState.SPEAKING:
        state_machine.transition_to(AssistantState.IDLE, "audio_playback_finished")
        if _window_instance:
            try:
                _window_instance.evaluate_js("window.setHudState && window.setHudState('standby');")
            except Exception:
                pass


def speak(text: str, non_blocking: bool = True, voice: Optional[str] = None) -> None:
    """
    PHASE 3.1: Main TTS entry point.
    Runs strictly in a background thread by default so the caller/UI NEVER freezes.
    """
    target_voice = voice or config.TTS_VOICE
    clean_text = clean_tts_text(text).replace('\n', ' ')

    if not clean_text:
        return

    if non_blocking:
        worker_thread = threading.Thread(
            target=_execute_speech_worker,
            args=(clean_text, target_voice),
            daemon=True
        )
        worker_thread.start()
    else:
        _execute_speech_worker(clean_text, target_voice)
