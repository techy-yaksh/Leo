"""
==============================================================================
PHASE 3: INTERRUPTIBLE AUDIO SYSTEM & THREAD-SAFE TTS
==============================================================================
Provides a non-blocking, interruptible Text-to-Speech pipeline.
Implements the global `stop_audio = False` interruption flag checked throughout
the playback loop. If F12 is pressed while speaking, the playback aborts
immediately and returns the state machine to Listening.

PHASE 1: PIPELINE OPTIMIZATION
==============================================================================
Sentence synthesis now runs through a bounded worker pool (default 2 concurrent
Edge-TTS requests) instead of a single sequential loop. Results are pushed into
an ordered gate so playback always follows the original sentence order, while
generation races ahead to keep the playback queue fed. Fixed inter-segment
sleeps were removed; a failed sentence is retried a bounded number of times
with exponential backoff and never breaks sentence ordering or deadlocks.

PHASE 2.0: INTERRUPTION RACE FIX
==============================================================================
The interrupt flag is re-checked immediately after acquiring the playback
lock; a turn queued behind an interrupted response exits without clearing the
flag or playing, so an explicit interruption is never resurrected by a pending
speech request.

PHASE 2.1: STREAMING SPEECH SESSIONS
==============================================================================
The pipeline core (_run_speech_pipeline) is now source-agnostic: it consumes
phrases from a FIFO queue terminated by an explicit end-of-stream sentinel.
speak() pre-fills the queue (one-shot, behavior unchanged); SpeechSession
allows incremental feeding (feed()/end()/cancel()) for future LLM streaming.
Synthesis concurrency is capped globally (not per turn) via a shared semaphore.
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
from services.hud_events import publish_hud_event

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

# ============================================================================
# PHASE 2.1: STREAMING SPEECH SESSION INFRASTRUCTURE
# ============================================================================
# End-of-stream marker placed on a session's phrase queue by SpeechSession.end().
_STREAM_END = object()

# Global synthesis concurrency cap, shared by every speech turn (one-shot
# speak() turns and SpeechSession instances), so at most
# TTS_MAX_CONCURRENT_REQUESTS Edge-TTS requests are in flight system-wide.
_SYNTHESIS_SEMAPHORE = threading.Semaphore(TTS_MAX_CONCURRENT_REQUESTS)


def request_stop_audio() -> None:
    """
    PHASE 3.3: Set stop_audio = True and immediately halt active sound card output.
    Called when the user presses 'F12' while State == Speaking.
    C3.2: also halts the dedicated Sound channel and discards its queued Sound.
    """
    global stop_audio
    print("\n[TTS Pipeline] >>> request_stop_audio() CALLED: Interruption flag raised. <<<")
    stop_audio = True
    try:
        if pygame.mixer.get_init():
            pygame.mixer.music.stop()
            pygame.mixer.music.unload()
            # C3.2: dedicated channel — stop() halts the playing Sound AND
            # discards the pending queued Sound in one SDL call.
            _get_playback_channel().stop()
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


def _code_block_summary() -> str:
    """Mode-aware spoken placeholder used in place of a fenced code block."""
    butler = (config.LEO_PERSONA_MODE or "butler").strip().lower() != "neutral"
    return (
        "I've placed the code snippet on your display, Sir." if butler
        else "I've placed the code snippet on your display."
    )


def clean_tts_text(text: str) -> str:
    """
    Sanitize LLM output for speech synthesis (UI text is untouched: the SSE
    stream feeds leo_frontend.html directly, this runs only inside the TTS
    paths speak() / SpeechSession.feed()).

    - Fenced code blocks become a brief spoken summary instead of raw code.
    - Markdown links/images collapse to their label; URLs become "link".
    - Inline code keeps its content, minus backticks.
    - Remaining markdown markers (*, _, ~, #, >) are stripped.
    - Sentence punctuation (. , ? !) is preserved for natural Edge TTS pauses.
    """
    if not text:
        return ""
    code_summary = _code_block_summary()
    # Fenced code blocks (``` or ~~~) -> spoken summary; an unclosed fence
    # (streaming tail) is treated as a code block too.
    text = re.sub(r"```.*?```", " " + code_summary + " ", text, flags=re.DOTALL)
    text = re.sub(r"~~~.*?~~~", " " + code_summary + " ", text, flags=re.DOTALL)
    text = re.sub(r"```.*$", " " + code_summary + " ", text, flags=re.DOTALL)
    # Markdown images/links -> their label text; bare URLs -> "link".
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[([^\]]*)\]\(([^)]*)\)", r"\1", text)
    text = re.sub(r"https?://\S+", "link", text)
    # Inline code: drop the backticks, keep the identifier itself.
    text = re.sub(r"`([^`]*)`", r"\1", text)
    # Strip residual markdown markers (bold/italic/headers/blockquotes) and
    # any lone backtick left after paired inline code was unwrapped.
    text = re.sub(r'[*_~#>`]+', '', text)
    return re.sub(r'\s+', ' ', text).strip()


# Sentence terminators followed by whitespace/end; avoids splitting on
# decimals ("3.14 is..."), single-letter initials ("J. K. Rowling"),
# common titles/abbreviations ("Dr.", "Mr.", "e.g.", "etc.") and technical
# abbreviations ("e.g.", "i.e.", "vs.", "Fig.", "No.", "approx.").
_ABBREV_PUNCT = "."
_ABBREV_TOKENS = frozenset(
    ["mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs", "etc",
     "e.g", "i.e", "fig", "no", "approx", "inc", "ltd", "co", "dept",
     "est", "min", "max", "sec", "hr", "seq", "al"]
)
_INITIAL_RE = re.compile(r'(?:^|[\s(])[^.!?()\s]{1}\.$')

# STAGE C3.1: Adaptive chunking tuning constants.
# Strong phrase boundaries (,;:) may split once the pending chunk reaches
# this length — long enough to keep short interjections ("Yes," "Sure,")
# attached to what follows, short enough to start speech noticeably earlier
# than waiting for the sentence end.
_PHRASE_SPLIT_MIN_CHARS = 40
# Hard cap: a chunk longer than this is split at the last whitespace even
# without punctuation, so a runaway clause can't stall speech or produce an
# oversized synthesis request.
_CHUNK_MAX_CHARS = 220

def _is_url_tail(buffer: str, end: int) -> bool:
    """True if the terminator at `end` sits inside a URL (e.g. 'example.com/'
    or '...path?q=1.'). clean_tts_text later masks URLs, but the splitter must
    not break them beforehand."""
    # Look back for a scheme or a domain-like token directly preceding.
    before = buffer[:end]
    if re.search(r'https?://\S*$', before):
        return True
    # www. or domain.tld pattern ending at the terminator
    return bool(re.search(r'(?:^|[\s(])[\w-]+(?:\.[\w-]+)+(?:/\S*)?$', before))

# STAGE C2 / C3.1: Incremental sentence extraction for streaming speech
# sessions. Returns (complete_chunks, remaining_buffer) without mutating the
# buffer. C3.1 adds phrase-boundary and max-length splitting.
def extract_complete_sentences(buffer: str) -> "tuple[list[str], str]":
    """Pop complete speech chunks off the front of a growing LLM text buffer.

    Lightweight streaming splitter with an adaptive boundary hierarchy:
      1. Sentence terminators (.!?) — always split (never inside a decimal,
         abbreviation, initial, or URL).
      2. Strong phrase boundaries (,;:) — split only when the pending chunk
         has reached _PHRASE_SPLIT_MIN_CHARS.
      3. _CHUNK_MAX_CHARS exceeded with no boundary — split at the last
         whitespace.

    Returns (list_of_complete_chunks, remainder). Never returns tiny
    fragments like "3." or "Mr.", and never splits mid-word or mid-URL.
    """
    sentences: list[str] = []
    search_from = 0
    while True:
        # --- Boundary 1: sentence terminators (original C2 logic) ---
        # Consume full terminator runs ("...", "?!", ".") as a single boundary
        # so an ellipsis is never split into fragments.
        match = re.search(r'[.!?]+(?=\s|$)', buffer[search_from:])
        if match:
            end = search_from + match.end()      # index after the terminator run
            term = buffer[end - 1]               # last terminator in the run

            # Streaming lookahead hold: if the terminator run is the last
            # thing in the buffer, more text may still arrive ("The value is
            # 3." + "14 ...", "The doctor is Dr." + " Smith..."). Defer this
            # boundary to the next extraction call — costs one token of
            # latency, never a wrong split. The unpunctuated-tail feed at
            # stream end covers this case. A phrase boundary earlier in the
            # buffer (Boundary 2 below) is still checked first.
            if end == len(buffer):
                match = None                     # fall through to Boundary 2

        if match:

            # Decimal protection: digit-terminator-digit (e.g. "3.14"). The
            # whitespace-tolerant variant also covers a decimal number that
            # arrived split across LLM token boundaries ("3. 14").
            if term == "." and end >= 2 and buffer[end - 2].isdigit():
                after = buffer[end:end + 2]
                if after[:1].isdigit() or (after[:1].isspace() and after[1:2].isdigit()):
                    search_from = end
                    continue

            # Abbreviation protection: word char + period, matching a known
            # abbreviation token ("Dr.", "e.g.", "etc.").
            if term == "." and end >= 2:
                prefix = re.search(r'([A-Za-z.]+)$', buffer[:end - 1])
                if prefix:
                    word = prefix.group(1).lower()
                    if word in _ABBREV_TOKENS or _INITIAL_RE.search(buffer[:end]):
                        search_from = end
                        continue

            # URL protection: never end a chunk inside a web address.
            if _is_url_tail(buffer, end):
                search_from = end
                continue

            # Real sentence boundary: emit everything up to and including it.
            chunk = buffer[:end].strip()
            if chunk:
                sentences.append(chunk)
            # lstrip is safe: inter-sentence whitespace never affects speech.
            buffer = buffer[end:].lstrip()
            search_from = 0
            continue

        # --- Boundary 2: strong phrase boundaries (C3.1) ---
        # A , ; : followed by whitespace is a natural pause; split there only
        # once the pending chunk is long enough to stand on its own.
        pmatch = re.search(r'[,;:](?=\s)', buffer[search_from:])
        if pmatch:
            pend = search_from + pmatch.end()
            if pend < len(buffer):                      # lookahead hold, as above
                if pend >= _PHRASE_SPLIT_MIN_CHARS:
                    chunk = buffer[:pend].strip()
                    if chunk:
                        sentences.append(chunk)
                    buffer = buffer[pend:].lstrip()
                    search_from = 0
                    continue
                # Too short to split on a comma yet — keep scanning past it
                # so a later, longer boundary can be found.
                search_from = pend
                continue

        # --- Boundary 3: maximum chunk length (C3.1) ---
        if len(buffer) > _CHUNK_MAX_CHARS:
            # Split at the last whitespace within the cap so words stay whole.
            window = buffer[:_CHUNK_MAX_CHARS]
            cut = window.rfind(" ")
            if cut > 0:
                chunk = buffer[:cut].strip()
                if chunk:
                    sentences.append(chunk)
                buffer = buffer[cut:].lstrip()
                search_from = 0
                continue
            # No space in the window (pathological); force-split at the cap.
            chunk = buffer[:_CHUNK_MAX_CHARS].strip()
            if chunk:
                sentences.append(chunk)
            buffer = buffer[_CHUNK_MAX_CHARS:].lstrip()
            search_from = 0
            continue

        # No boundary available yet: return the buffer for accumulation.
        break

    return sentences, buffer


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
            asyncio.run(edge_tts.Communicate(
                phrase, voice, rate=config.TTS_RATE, pitch=config.TTS_PITCH
            ).save(out_path))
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


def _play_audio_file(file_path: str, abort_event: Optional[threading.Event] = None) -> bool:
    """
    PHASE 3.1 / PHASE 1: Play a single audio file chunk via pygame.

    Loads and plays back-to-back with no fixed delay (the previous chunk has
    already fully finished before this is called, so SDL's load() cancelling the
    prior track is harmless). Polls get_busy() at ~30 FPS and checks the global
    stop_audio flag (plus an optional per-session abort event) for
    instantaneous interruption. Returns True if the file completed naturally,
    False if interrupted or it could not be played. Guarantees temp-file
    cleanup and mixer resource release on every path.
    """
    global stop_audio
    if not os.path.exists(file_path):
        return False

    if stop_audio:
        print("[TTS Interrupted] stop_audio=True detected before loading audio. Aborting.")
        return False

    def _halted() -> bool:
        return stop_audio or (abort_event is not None and abort_event.is_set())

    try:
        pygame.mixer.music.load(file_path)
        pygame.mixer.music.play()

        # PHASE 3.3: Interrupt check loop
        while pygame.mixer.music.get_busy():
            if _halted():
                print("[TTS Interrupted] stop/abort detected while playing! Halting audio.")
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


# ============================================================================
# STAGE C3.2: CONTINUOUS PLAYBACK VIA DEDICATED CHANNEL + Sound QUEUEING
# ============================================================================
# Edge TTS MP3 chunks are decoded into pygame.mixer.Sound objects and played
# on one dedicated mixer Channel using Channel.queue(), so the next chunk
# starts the instant the current one ends (SDL-level gapless). Empirically
# verified (pygame 2.6.1 / SDL_mixer):
#   - Sound(file=path or BytesIO) decodes fully at creation (~1ms per chunk);
#     the source file is NOT held open afterwards -> temp-file lifecycle and
#     cleanup are unchanged.
#   - Channel.queue() silently OVERWRITES an already-pending Sound, so the
#     gate must only queue when get_queue() is None (guarded below).
#   - stop() halts the playing Sound and discards the pending one.
_C3_CHANNEL_ID = 0


def _get_playback_channel() -> "pygame.mixer.Channel":
    """Return the dedicated playback channel, reserving it if needed."""
    ch = pygame.mixer.Channel(_C3_CHANNEL_ID)
    return ch


def _play_sound_file(file_path: str, abort_event: Optional[threading.Event] = None) -> bool:
    """
    C3.2: Decode one MP3 chunk into a Sound and play it on the dedicated
    channel. Returns True if playback completed naturally, False if
    interrupted or it could not be played. The Sound is decoded fully before
    playback, so the temp file may be deleted right after this returns.

    The gate plays chunk[0] via this function and chunk[n>0] via
    _queue_sound_file once the first is playing; both poll get_busy() so the
    ordering and interruption semantics match the legacy music path.
    """
    if not os.path.exists(file_path):
        return False
    if stop_audio:
        print("[TTS Interrupted] stop_audio=True detected before decoding audio. Aborting.")
        return False

    def _halted() -> bool:
        return stop_audio or (abort_event is not None and abort_event.is_set())

    sound = None
    try:
        sound = pygame.mixer.Sound(file=file_path)
    except Exception as e:
        print(f"[Audio Decode Error] {e}")
        _cleanup_temp_file(file_path)
        return False

    try:
        ch = _get_playback_channel()
        ch.stop()          # defensive: clear any stale audio from a prior turn
        ch.play(sound)
        while ch.get_busy():
            if _halted():
                print("[TTS Interrupted] stop/abort detected while playing! Halting audio.")
                ch.stop()
                return False
            time.sleep(0.02)
        return True
    except Exception as e:
        print(f"[Audio Playback Error] {e}")
        return False
    finally:
        sound = None       # release decoded PCM promptly
        _cleanup_temp_file(file_path)


def _queue_sound_file(file_path: str, abort_event: Optional[threading.Event] = None) -> bool:
    """
    C3.2: Queue one decoded Sound as the NEXT chunk on the dedicated channel.
    Must only be called while the channel is busy with the previous chunk.
    Because queue() would silently overwrite a pending Sound, this waits —
    interruptibly, without busy-spinning — until the queue slot is free.
    Returns True when the Sound is queued (or played directly if the channel
    went idle), False if interrupted/failed. Cleans up the temp file on every
    exit path.
    """
    if not os.path.exists(file_path):
        return False
    if stop_audio:
        print("[TTS Interrupted] stop_audio=True detected before queueing. Aborting.")
        return False

    def _halted() -> bool:
        return stop_audio or (abort_event is not None and abort_event.is_set())

    sound = None
    try:
        sound = pygame.mixer.Sound(file=file_path)
    except Exception as e:
        print(f"[Audio Decode Error] {e}")
        _cleanup_temp_file(file_path)
        return False

    try:
        ch = _get_playback_channel()
        # Interruptible wait for the single queue slot (SDL allows one
        # pending Sound; queueing again would silently overwrite it).
        while ch.get_queue() is not None:
            if _halted():
                ch.stop()
                return False
            time.sleep(0.02)
        if _halted():
            return False
        ch.queue(sound)
        return True
    except Exception as e:
        print(f"[Audio Queue Error] {e}")
        return False
    finally:
        sound = None
        _cleanup_temp_file(file_path)


def _wait_channel_idle(abort_event: Optional[threading.Event] = None) -> bool:
    """
    C3.2: Block until the dedicated channel finishes playing everything
    (current Sound + queued Sound). Returns False if interrupted/cancelled.
    Called by the gate after queueing so the turn ends only when all audio
    has actually been heard.
    """
    def _halted() -> bool:
        return stop_audio or (abort_event is not None and abort_event.is_set())

    try:
        ch = _get_playback_channel()
        while ch.get_busy():
            if _halted():
                ch.stop()
                return False
            time.sleep(0.02)
        return True
    except Exception as e:
        print(f"[Audio Playback Error] {e}")
        return False


def _run_speech_pipeline(
    phrase_queue: "queue.Queue",
    run_id: str,
    voice: str,
    fallback_text: Optional[str],
    abort_event: Optional[threading.Event],
    pool_size: int,
    t_ref: Optional[float] = None,
) -> str:
    """
    PHASE 1 / PHASE 2.1: Shared speech pipeline core, executed strictly under
    _playback_lock. Phrases arrive from phrase_queue in FIFO order; the stream
    terminates with a _STREAM_END sentinel. A bounded pool synthesizes phrases
    concurrently under the GLOBAL synthesis semaphore (at most
    TTS_MAX_CONCURRENT_REQUESTS requests in flight system-wide) while the
    ordered gate plays strictly in feed order. A temporarily empty queue is
    never treated as end-of-stream — only the sentinel is.

    C3.3a: t_ref is the command-received time.monotonic() timestamp (optional,
    backward-compatible default None). When supplied, one-shot [TTS Latency]
    events are emitted for first synthesis start/completion and first playback
    start, each measured from t_ref.

    Reused by:
      - one-shot speak() turns (queue pre-filled, fallback_text set), and
      - SpeechSession instances (incremental feeding, no offline fallback).

    Returns one of: "completed", "interrupted", "fallback", "driver_failed",
    "failed", "starved".
    """
    def _aborted() -> bool:
        return stop_audio or (abort_event is not None and abort_event.is_set())

    with _playback_lock:
        # PHASE 2.0: Re-check the interrupt flag now that this turn owns the
        # playback lock. If the user interrupted while this request was queued
        # behind an active response, exit without clearing the flag or starting
        # playback (otherwise Leo would speak again after an explicit interrupt).
        if stop_audio:
            print("[TTS Pipeline] Pending interruption at turn start; skipping queued speech.")
            return "interrupted"
        if abort_event is not None and abort_event.is_set():
            print("[TTS Pipeline] Turn already cancelled at start; skipping.")
            return "interrupted"

        # Reset interrupt flag for this new speech turn. Safe to do here because
        # we own the lock: no active turn can be mid-interruption, and any stale
        # flag from a previous turn was already consumed at request time
        # (speak() / SpeechSession.__init__).
        reset_stop_audio()

        # Ensure audio hardware is online
        if not ensure_audio_driver():
            print("[TTS Warning] Pygame mixer unavailable.")
            if fallback_text is not None:
                print("[TTS Warning] Falling back to pyttsx3.")
                _speak_offline_fallback(fallback_text)
            return "driver_failed"

        # ---- Shared turn state ----
        # completion_queue: (index, bool success) for finished chunks.
        completion_queue: "queue.Queue[tuple[int, bool]]" = queue.Queue()
        # ordered: index -> bool success for finished-but-not-yet-played chunks.
        ordered: "OrderedDict[int, bool]" = OrderedDict()
        order_lock = threading.Lock()
        # claim_lock guards the phrase counter and the temp-path list.
        claim_lock = threading.Lock()
        claim_state = {"count": 0}
        chunk_paths: "list[str]" = []
        # Set when the _STREAM_END sentinel has been pulled (stream finished).
        stream_closed = threading.Event()
        # Lazy SPEAKING transition: exactly once, at the first claimed phrase,
        # so an empty or never-fed session never flickers the state machine.
        state_lock = threading.Lock()
        state_state = {"speaking_started": False}
        # Set when the playback turn ends early (interruption, cancel, or
        # first-chunk fallback) so workers stop claiming new sentences without
        # wasting further synthesis calls.
        turn_abort = threading.Event()

        # ---- C3.3a: one-shot latency instrumentation (command-relative) ----
        # Static labels only; never logs phrase or response text. Dict-based
        # flags so nested worker/gate closures can mutate them safely.
        _lat_state = {"synth_started": False, "synth_done": False, "playback_started": False}

        def _lat(event: str) -> None:
            if t_ref is not None:
                print(f"[TTS Latency] {event}: +{(time.monotonic() - t_ref) * 1000:.0f}ms")

        def _start_speaking_state() -> None:
            with state_lock:
                if state_state["speaking_started"]:
                    return
                state_state["speaking_started"] = True
            # PHASE 2: State Machine transition to SPEAKING
            state_machine.transition_to(AssistantState.SPEAKING, "audio_playback_started")
            publish_hud_event("state", {"state": "speaking"})
            if _window_instance:
                try:
                    _window_instance.evaluate_js("window.setHudState && window.setHudState('speaking');")
                except Exception:
                    pass

        def _generation_worker() -> None:
            """Pulls phrases from the queue (FIFO) and synthesizes them."""
            while True:
                if _aborted() or turn_abort.is_set():
                    return
                try:
                    item = phrase_queue.get(timeout=0.1)
                except queue.Empty:
                    # A temporarily empty queue is normal for streaming
                    # sessions; only exit once the stream is closed and the
                    # queue is drained.
                    if stream_closed.is_set():
                        return
                    continue
                if item is _STREAM_END:
                    stream_closed.set()
                    return
                with claim_lock:
                    index = claim_state["count"]
                    claim_state["count"] += 1
                    # Unique temp file per sentence index so concurrent workers
                    # never collide on the same path.
                    path = os.path.join(tempfile.gettempdir(), f"leo_{run_id}_p{index}.mp3")
                    chunk_paths.append(path)
                _start_speaking_state()
                _SYNTHESIS_SEMAPHORE.acquire()
                try:
                    if _aborted() or turn_abort.is_set():
                        # Skip synthesis on interruption/cancel; still publish
                        # the slot so the gate can settle and workers can exit
                        # cleanly.
                        completion_queue.put((index, False))
                        return
                    if index == 0 and t_ref is not None and not _lat_state["synth_started"]:
                        _lat_state["synth_started"] = True
                        _lat("first synthesis started")
                    ok = _synthesize_sentence(item, voice, path)
                    if index == 0 and t_ref is not None and not _lat_state["synth_done"]:
                        _lat_state["synth_done"] = True
                        _lat("first synthesis completed" if ok else "first synthesis failed")
                    completion_queue.put((index, ok))
                finally:
                    _SYNTHESIS_SEMAPHORE.release()

        # Start the bounded pool (minimum 1).
        workers = [
            threading.Thread(target=_generation_worker, name=f"leo-tts-gen-{n}", daemon=True)
            for n in range(max(1, pool_size))
        ]
        for w in workers:
            w.start()

        # ---- Ordered playback gate (no fixed sleeps) ----
        play_cursor = 0
        starvation_deadline = None
        first_chunk_handled = False
        reason = "completed"

        try:
            while True:
                # Interruption/cancel check: bail immediately if requested.
                if _aborted():
                    print("[TTS Pipeline] Interruption flag active during playback. Breaking.")
                    reason = "interrupted"
                    break

                # Stream finished and every produced phrase has been resolved:
                # done. workers_alive guards the tiny window in which a worker
                # has pulled a phrase but not yet claimed it.
                with claim_lock:
                    claimed = claim_state["count"]
                if (stream_closed.is_set() and phrase_queue.empty()
                        and play_cursor >= claimed
                        and not any(w.is_alive() for w in workers)):
                    # C3.2: everything synthesized has been PLAYED or QUEUED.
                    # If a queued Sound is still pending/playing on the
                    # channel, wait for it before declaring completion.
                    if play_cursor > 0:
                        if not _wait_channel_idle(abort_event):
                            reason = "interrupted" if _aborted() else "failed"
                            break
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
                            first_chunk_handled = True
                            turn_abort.set()
                            if fallback_text is not None:
                                # Legacy one-shot behavior: if the *first* chunk
                                # fails to synthesize, fall back to the offline
                                # engine for the entire text so the user still
                                # gets a spoken reply rather than silence.
                                print("[TTS Pipeline] First chunk synthesis failed; falling back to offline TTS.")
                                if not stop_audio:
                                    _speak_offline_fallback(fallback_text)
                                reason = "fallback"
                                break
                            # Streaming session: more sentences are still
                            # incoming, so skip the failed first sentence and
                            # keep going instead of falling back offline.
                            print("[TTS Pipeline] First sentence failed synthesis; skipping (session).")
                        else:
                            first_chunk_handled = True
                            print(f"[TTS Pipeline] Sentence {chunk_index} failed synthesis; skipping.")
                        continue
                    first_chunk_handled = True

                    chunk_path = chunk_paths[chunk_index]
                    # C3.2 continuous playback: chunk 0 starts the dedicated
                    # channel; subsequent chunks are queued (gapless, SDL
                    # starts them at the exact end of the previous Sound).
                    # The gate blocks in _wait_channel_idle only after the
                    # stream is fully queued, keeping synthesis ahead of
                    # playback. If queueing fails, fall back to the legacy
                    # load/play path for this chunk so audio still plays.
                    if chunk_index == 0:
                        if t_ref is not None and not _lat_state["playback_started"]:
                            _lat_state["playback_started"] = True
                            _lat("first playback call (channel play)")
                        if not _play_sound_file(chunk_path, abort_event):
                            reason = "interrupted" if _aborted() else "failed"
                            break
                    else:
                        if not _queue_sound_file(chunk_path, abort_event):
                            if _aborted():
                                reason = "interrupted"
                                break
                            # Queue attempt failed for a non-interrupt
                            # reason; fall back to legacy playback so the
                            # chunk is still heard.
                            if not _play_audio_file(chunk_path, abort_event):
                                reason = "interrupted" if _aborted() else "failed"
                                break
                    continue

                # Expected sentence not ready yet -> wait on the completion queue.
                # Bounded timeout keeps the gate responsive to stop_audio/cancel
                # and to a stalled producer (prevents deadlock).
                try:
                    index, success = completion_queue.get(timeout=TTS_QUEUE_POLL_INTERVAL)
                except queue.Empty:
                    # Poll timeout: track starvation for diagnostics, and break
                    # if the gate has waited far too long for the next expected
                    # sentence (producer stalled or worker anomaly).
                    now = time.time()
                    if starvation_deadline is None:
                        starvation_deadline = now
                    elif now - starvation_deadline > TTS_GATE_TIMEOUT:
                        print("[TTS Pipeline] Gate starvation timeout; aborting playback.")
                        reason = "starved"
                        break
                    continue

                with order_lock:
                    ordered[index] = success

            # Drain any remaining completions so no worker is left blocked on a
            # full queue (unbounded in practice, so this is quick).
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
            # Release mixer resources regardless of exit path. C3.2: also
            # stop the dedicated channel so no stale Sound leaks into the
            # next response turn.
            try:
                if pygame.mixer.get_init():
                    pygame.mixer.music.stop()
                    pygame.mixer.music.unload()
                    _get_playback_channel().stop()
            except Exception:
                pass

        if reason == "completed":
            print("[TTS Pipeline] Speech playback completed.")
        _reset_hud_state()
        return reason


def _execute_speech_worker(clean_text: str, voice: str, t_ref: Optional[float] = None) -> None:
    """
    PHASE 3.1 / PHASE 1: One-shot speech turn entry point (used by speak()).
    Splits the full response into sentences, pre-fills the shared pipeline's
    phrase queue, and runs the Phase 1/2.1 pipeline core. Interrupt handling
    (stop_audio re-check under the lock, per-sentence interrupt checks, offline
    first-chunk fallback, temp cleanup) lives in the shared pipeline and is
    unchanged from Phase 1/2.0.
    """
    # Split into sentence chunks for instant zero-lag start
    raw_chunks = re.split(r'(?<=[.!?])\s+', clean_text)
    phrases = [c.strip() for c in raw_chunks if len(c.strip()) > 0]
    if not phrases:
        phrases = [clean_text]

    print(f"\n[TTS Pipeline] Processing speech ({len(clean_text)} chars): \"{clean_text[:60]}...\"")
    print(f"[TTS Pipeline] Split text into {len(phrases)} sentence chunk(s).")

    run_id = uuid.uuid4().hex[:6]
    phrase_queue: "queue.Queue" = queue.Queue()
    for phrase in phrases:
        phrase_queue.put(phrase)
    phrase_queue.put(_STREAM_END)

    _run_speech_pipeline(
        phrase_queue=phrase_queue,
        run_id=run_id,
        voice=voice,
        fallback_text=clean_text,
        abort_event=None,
        pool_size=max(1, min(TTS_MAX_CONCURRENT_REQUESTS, len(phrases))),
        t_ref=t_ref,
    )


class SpeechSession:
    """
    PHASE 2.1: Incremental speech session.

    Feed completed sentences as they become available, then end the stream:

        session = SpeechSession()
        session.feed("First sentence.")
        session.feed("Second sentence.")
        session.end()

    The session is serialized with speak() turns and other sessions via the
    shared playback lock, plays strictly in feed order, synthesizes under the
    global concurrency cap, and holds a single SPEAKING state for the whole
    session. cancel() discards queued sentences, stops active playback, and
    prevents any further synthesis or playback. A finished or cancelled
    session cannot be re-fed or resumed.
    """

    def __init__(self, voice: Optional[str] = None, t_ref: Optional[float] = None) -> None:
        self.run_id = uuid.uuid4().hex[:6]
        self._voice = voice or config.TTS_VOICE
        # C3.3a: optional command-receipt monotonic timestamp for latency logs.
        self._t_ref = t_ref
        self._phrase_queue: "queue.Queue" = queue.Queue()
        self._abort_event = threading.Event()
        self._done_event = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._finished = False
        self._ended = False
        self._cancelled = False
        # Streaming code-fence guard state: a fenced block (``` ... ```) can
        # span many SSE token chunks, so the suppression flag and any partial
        # fence (a trailing ` or ``) must persist across feed() calls.
        self._in_code_block = False
        self._fence_hold = ""
        # PHASE 2.0 compatibility: creating a session is fresh user intent, so
        # consume any stale interrupt flag left over from a previous turn.
        # The pipeline re-checks the flag under the playback lock, so an
        # interrupt raised after this point is still honored.
        reset_stop_audio()

    def _filter_code_stream(self, text: str) -> str:
        """
        Stateful streaming code-fence guard (multi-chunk safe).

        Suppresses everything between an opening ``` fence and its closing
        ``` fence across any number of feed() calls, emitting the spoken
        code-block placeholder exactly once per block. A trailing ` or `` at
        a chunk boundary is held back until the next feed so a fence split
        across SSE tokens is still detected. Returns the speakable text for
        this chunk (possibly empty).
        """
        out: list[str] = []
        buffer = self._fence_hold + text
        self._fence_hold = ""
        while buffer:
            if self._in_code_block:
                idx = buffer.find("```")
                if idx == -1:
                    # Suppress the chunk; hold back a possible partial
                    # closing fence at the tail.
                    hold = 2 if buffer.endswith("``") else (1 if buffer.endswith("`") else 0)
                    self._fence_hold = buffer[-hold:] if hold else ""
                    return "".join(out)
                # Closing fence: drop through it and resume normal text.
                self._in_code_block = False
                buffer = buffer[idx + 3:]
                continue
            idx = buffer.find("```")
            if idx == -1:
                # Normal text; hold back a possible partial opening fence.
                hold = 2 if buffer.endswith("``") else (1 if buffer.endswith("`") else 0)
                if hold:
                    self._fence_hold = buffer[-hold:]
                    buffer = buffer[:-hold]
                out.append(buffer)
                return "".join(out)
            # Opening fence: speak what came before it, then the placeholder
            # exactly once, and start suppressing.
            out.append(buffer[:idx])
            out.append(" " + _code_block_summary() + " ")
            self._in_code_block = True
            buffer = buffer[idx + 3:]
        return "".join(out)

    def feed(self, sentence: str) -> None:
        """Queue one completed sentence (FIFO). Ignored after end()/cancel().
        Fenced code blocks spanning multiple streamed chunks are suppressed
        here and replaced by the spoken placeholder (once per block)."""
        if not sentence:
            return
        text = clean_tts_text(self._filter_code_stream(sentence)).strip()
        if not text:
            return
        with self._lock:
            if self._finished or self._ended:
                return
            self._ensure_worker()
        self._phrase_queue.put(text)

    def end(self) -> None:
        """Mark end of stream. A final unpunctuated fragment is still spoken.
        Ignored after a prior end() or cancel()."""
        with self._lock:
            if self._finished or self._ended:
                return
            self._ended = True
            self._ensure_worker()
        # Flush the partial-fence hold: inside a code block it is code (drop);
        # outside, it is at most a stray backtick that clean_tts_text removes.
        if self._fence_hold and not self._in_code_block:
            text = clean_tts_text(self._fence_hold).strip()
            if text:
                self._phrase_queue.put(text)
        self._fence_hold = ""
        self._in_code_block = False
        self._phrase_queue.put(_STREAM_END)

    def cancel(self) -> None:
        """Abort the session: discard queued sentences, stop active playback,
        and prevent further synthesis. Idempotent. Does not raise the global
        stop_audio flag (that belongs to user interruptions). The session is
        finalized by _execute_session_worker once the pipeline's cleanup
        (worker join + temp-file sweep) has fully completed, so wait() only
        returns after the turn is truly done."""
        with self._lock:
            if self._finished:
                return
            self._cancelled = True
        # Reset the streaming code-fence guard so an interrupted session can
        # never leak suppression state into a new turn.
        self._in_code_block = False
        self._fence_hold = ""
        self._abort_event.set()
        # Discard queued sentences (and the sentinel, if any).
        while True:
            try:
                self._phrase_queue.get_nowait()
            except queue.Empty:
                break
        # If the worker never started (cancelled before any feed/end), finalize
        # here; otherwise the running worker finalizes after pipeline cleanup.
        with self._lock:
            not_started = self._worker is None
            if not_started:
                self._finished = True
        if not_started:
            self._done_event.set()

    def wait(self, timeout: Optional[float] = None) -> bool:
        """Block until the session fully finishes (played, cancelled, or failed)."""
        return self._done_event.wait(timeout)

    @property
    def is_finished(self) -> bool:
        return self._finished

    @property
    def is_cancelled(self) -> bool:
        return self._cancelled

    def _ensure_worker(self) -> None:
        """Start the session worker thread. Called with self._lock held."""
        if self._worker is None:
            self._worker = threading.Thread(
                target=_execute_session_worker,
                args=(self,),
                name=f"leo-tts-session-{self.run_id}",
                daemon=True,
            )
            self._worker.start()

    def _finalize(self, reason: str) -> None:
        """Mark the session finished; any non-completed outcome permanently
        prevents further playback on this session."""
        with self._lock:
            self._finished = True
            if reason != "completed":
                self._cancelled = True
        self._done_event.set()


def _execute_session_worker(session: "SpeechSession") -> None:
    """Session turn entry point: runs the shared pipeline over the session's
    phrase queue, then finalizes the session with the outcome."""
    print(f"\n[TTS Session] Starting speech session ({session.run_id}).")
    reason = _run_speech_pipeline(
        phrase_queue=session._phrase_queue,
        run_id=session.run_id,
        voice=session._voice,
        fallback_text=None,
        abort_event=session._abort_event,
        pool_size=TTS_MAX_CONCURRENT_REQUESTS,
        t_ref=getattr(session, "_t_ref", None),
    )
    session._finalize(reason)


def _reset_hud_state() -> None:
    """Reset HUD state back to IDLE / Standby if not actively listening."""
    global _window_instance
    # Only reset to IDLE if the state wasn't switched to LISTENING during interruption
    if state_machine.current_state == AssistantState.SPEAKING:
        state_machine.transition_to(AssistantState.IDLE, "audio_playback_finished")
        publish_hud_event("state", {"state": "standby"})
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

    # PHASE 2.0: A new speak() request is fresh user intent, so consume any
    # stale interrupt flag left over from a previous turn (otherwise the next
    # command after an interruption would be silently skipped). The worker
    # re-checks the flag under the playback lock, so an interrupt raised after
    # this point is still honored.
    reset_stop_audio()

    if non_blocking:
        worker_thread = threading.Thread(
            target=_execute_speech_worker,
            args=(clean_text, target_voice, time.monotonic()),
            daemon=True
        )
        worker_thread.start()
    else:
        _execute_speech_worker(clean_text, target_voice, time.monotonic())
