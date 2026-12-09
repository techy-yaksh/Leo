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

import io
import re
import sys
import uuid
import queue
import random
import asyncio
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
TTS_MAX_CONCURRENT_REQUESTS = 3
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

# ============================================================================
# DELAYED STARTER CUES (Option B): pre-cached JARVIS acknowledgments
# ============================================================================
# If the first response audio is not ready 600 ms after a turn starts, one of
# these short cues plays to eliminate dead air. Cues are synthesized ONCE at
# startup (background thread) into RAM; the query path never synthesizes one.
STARTER_CUE_DELAY = 0.60
_STARTER_CUE_PHRASES = (
    "One moment Sir.",
    "Let me check Sir.",
    "Looking into that Sir.",
    "Right away Sir.",
)
_starter_cues: dict[str, bytes] = {}
_starter_lock = threading.Lock()
_starter_last_phrase: Optional[str] = None
_starter_prewarm_started = False


def _starter_cues_enabled() -> bool:
    """Master switch (Control Panel) AND butler-persona behavior."""
    if not getattr(config, "STARTER_CUES_ENABLED", True):
        return False
    return (config.LEO_PERSONA_MODE or "butler").strip().lower() != "neutral"


def _prewarm_starter_cues_worker() -> None:
    """Synthesize every starter cue once, into memory. Never raises."""
    for phrase in _STARTER_CUE_PHRASES:
        try:
            audio = _synthesize_sentence_bytes(phrase, config.TTS_VOICE)
        except Exception as e:
            print(f"[TTS Cue] Starter cue synthesis error ({phrase!r}): {e}")
            continue
        if audio:
            with _starter_lock:
                _starter_cues[phrase] = audio
    with _starter_lock:
        cached = len(_starter_cues)
    print(f"[TTS Cue] Starter cues cached: {cached}/{len(_STARTER_CUE_PHRASES)} "
          f"(voice={config.TTS_VOICE}, rate={config.TTS_RATE}).")


def prewarm_starter_cues() -> None:
    """Kick off background starter-cue caching (non-blocking, idempotent).

    Graceful no-op when the persona is neutral or synthesis fails (offline):
    turns simply proceed without cues.
    """
    global _starter_prewarm_started
    if not _starter_cues_enabled():
        return
    with _starter_lock:
        if _starter_prewarm_started:
            return
        _starter_prewarm_started = True
    threading.Thread(target=_prewarm_starter_cues_worker,
                     name="leo-cue-prewarm", daemon=True).start()


def refresh_starter_cues() -> None:
    """Mothership hot-reload: drop cached cues and re-synthesize them with the
    CURRENT voice/rate/pitch in the background. Never raises."""
    global _starter_prewarm_started, _starter_last_phrase
    with _starter_lock:
        _starter_cues.clear()
        _starter_prewarm_started = False
        _starter_last_phrase = None
    prewarm_starter_cues()


def _play_starter_cue(abort_event: Optional[threading.Event] = None) -> None:
    """Play one cached cue (never the same one twice in a row)."""
    global _starter_last_phrase
    with _starter_lock:
        if not _starter_cues:
            return
        choices = [p for p in _starter_cues if p != _starter_last_phrase]
        if not choices:
            choices = list(_starter_cues)
        phrase = random.choice(choices)
        _starter_last_phrase = phrase
        audio = _starter_cues[phrase]
    print(f"[TTS Cue] Playing starter cue: {phrase!r}")
    _play_sound_bytes(audio, abort_event)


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


def _breakdown_summary() -> str:
    """Mode-aware spoken handoff cue for expanded-HUD structured answers."""
    butler = (config.LEO_PERSONA_MODE or "butler").strip().lower() != "neutral"
    return (
        "I've laid out the full breakdown on your display, Sir." if butler
        else "I've laid out the full breakdown on your display."
    )


# Structural Markdown break: a line starting a heading, list, numbered item,
# table row, blockquote, or fenced code block. Used by the expanded-HUD
# summary speech gate to stop reading after the opening prose.
_SUMMARY_STRUCT_RE = re.compile(
    r"(?:^|\n)\s*(?:#{1,6}\s|[-*]\s|\d+\.\s|\||```|~~~|>\s)"
)


def _summary_head(text: str) -> "tuple[str, bool]":
    """Return (opening 1-2 sentence summary, body_was_suppressed)."""
    body = (text or "").strip()
    if not body:
        return "", False
    match = _SUMMARY_STRUCT_RE.search(body)
    head = body[:match.start()] if match else body
    parts = re.split(r"(?<=[.!?])\s+", head.strip())
    truncated = len(parts) > 2
    head = " ".join(parts[:2]).strip()
    return head, bool(match or truncated)


def summarize_for_speech(text: str) -> str:
    """Opening 1-2 sentences plus one crisp handoff cue (expanded HUD).

    Used by the one-shot speak() path (voice commands / intercepts) so
    expanded-mode replies are never read out in full.
    """
    head, suppressed = _summary_head(text)
    if not suppressed:
        return head
    cue = _breakdown_summary()
    return (head + " " + cue).strip() if head else cue


def clean_tts_text(text: str) -> str:
    """
    Sanitize LLM output for speech synthesis (UI text is untouched: the SSE
    stream feeds leo_frontend.html directly, this runs only inside the TTS
    paths speak() / SpeechSession.feed()).

    - Fenced code blocks become a brief spoken summary instead of raw code.
    - Markdown links/images collapse to their label; URLs become "link".
    - Inline code keeps its content, minus backticks.
    - Remaining markdown markers (*, _, ~, #, >) are stripped.
    - Pre-vocative commas before "Sir" are dropped so Edge TTS speaks it in
      stride instead of inserting a clause pause and downward drop.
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
    # Pre-vocative comma smoothing: ", Sir" -> " Sir" (case-insensitive) so
    # the vocative flows in-stride rather than as a separate clause.
    text = re.sub(r",\s*(Sir\b)", r" \1", text, flags=re.IGNORECASE)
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
# First spoken chunk of a response may split on a clause boundary much
# earlier: getting SOME audio playing fast matters more than cadence for
# the very first words the user hears.
_FIRST_CHUNK_SPLIT_MIN_CHARS = 24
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
def extract_complete_sentences(buffer: str, first_chunk: bool = False) -> "tuple[list[str], str]":
    """Pop complete speech chunks off the front of a growing LLM text buffer.

    Lightweight streaming splitter with an adaptive boundary hierarchy:
      1. Sentence terminators (.!?) — always split (never inside a decimal,
         abbreviation, initial, or URL).
      2. Strong phrase boundaries (,;:) — split only when the pending chunk
         has reached _PHRASE_SPLIT_MIN_CHARS (or _FIRST_CHUNK_SPLIT_MIN_CHARS
         when first_chunk is True, i.e. nothing has been spoken yet in this
         response, so the first audible words start as early as possible).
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
        # once the pending chunk is long enough to stand on its own. The very
        # first chunk of a response uses a lower threshold for faster
        # first-audio latency.
        phrase_min = _FIRST_CHUNK_SPLIT_MIN_CHARS if first_chunk else _PHRASE_SPLIT_MIN_CHARS
        pmatch = re.search(r'[,;:](?=\s)', buffer[search_from:])
        if pmatch:
            pend = search_from + pmatch.end()
            if pend < len(buffer):                      # lookahead hold, as above
                if pend >= phrase_min:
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


def _synthesize_sentence_bytes(phrase: str, voice: str) -> Optional[bytes]:
    """
    Synthesize a single sentence to an in-memory MP3 buffer (io.BytesIO-free:
    raw bytes collected straight from edge_tts.Communicate.stream()) with
    bounded retries and exponential backoff. No temp disk file is touched on
    the synthesis critical path. Returns the MP3 bytes on success, None on
    terminal failure. Honors stop_audio between attempts.
    """
    if stop_audio:
        return None

    last_error: Optional[Exception] = None
    for attempt in range(TTS_MAX_SYNTHESIS_ATTEMPTS):
        if stop_audio:
            return None
        try:
            mp3_buffer = bytearray()

            async def _collect_audio() -> None:
                async for chunk in edge_tts.Communicate(
                    phrase, voice, rate=config.TTS_RATE, pitch=config.TTS_PITCH
                ).stream():
                    if chunk["type"] == "audio":
                        mp3_buffer.extend(chunk["data"])

            asyncio.run(_collect_audio())
            # Guard against a service returning empty/invalid audio.
            if len(mp3_buffer) > 0:
                return bytes(mp3_buffer)
            last_error = RuntimeError("synthesis produced empty audio")
        except Exception as exc:
            last_error = exc

        if attempt < TTS_MAX_SYNTHESIS_ATTEMPTS - 1:
            delay = _retry_backoff_delay(attempt)
            print(f"[TTS Retry] Sentence attempt {attempt + 1} failed ({last_error}). Retrying in {delay:.2f}s...")
            if not _interruptible_sleep(delay):
                return None

    print(f"[TTS Error] Sentence synthesis failed after {TTS_MAX_SYNTHESIS_ATTEMPTS} attempts: {last_error}")
    return None


def _play_audio_bytes(mp3_bytes: bytes, abort_event: Optional[threading.Event] = None) -> bool:
    """
    PHASE 3.1 / PHASE 1 (in-memory): Play a single MP3 chunk via pygame's
    legacy music path, decoding from an io.BytesIO wrapper — no temp file.

    Plays back-to-back with no fixed delay (the previous chunk has already
    fully finished before this is called, so music.load() cancelling the
    prior track is harmless). Polls get_busy() at ~30 FPS and checks the
    global stop_audio flag (plus an optional per-session abort event) for
    instantaneous interruption. Returns True if the chunk completed
    naturally, False if interrupted or it could not be played.
    """
    global stop_audio
    if not mp3_bytes:
        return False

    if stop_audio:
        print("[TTS Interrupted] stop_audio=True detected before loading audio. Aborting.")
        return False

    def _halted() -> bool:
        return stop_audio or (abort_event is not None and abort_event.is_set())

    try:
        pygame.mixer.music.load(io.BytesIO(mp3_bytes), "mp3")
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


def _play_sound_bytes(mp3_bytes: bytes, abort_event: Optional[threading.Event] = None) -> bool:
    """
    C3.2 (in-memory): Decode one MP3 chunk into a Sound via
    pygame.mixer.Sound(file=io.BytesIO(...)) and play it on the dedicated
    channel. Returns True if playback completed naturally, False if
    interrupted or it could not be played.

    The gate plays chunk[0] via this function and chunk[n>0] via
    _queue_sound_bytes once the first is playing; both poll get_busy() so the
    ordering and interruption semantics match the legacy music path.
    """
    if not mp3_bytes:
        return False
    if stop_audio:
        print("[TTS Interrupted] stop_audio=True detected before decoding audio. Aborting.")
        return False

    def _halted() -> bool:
        return stop_audio or (abort_event is not None and abort_event.is_set())

    sound = None
    try:
        sound = pygame.mixer.Sound(file=io.BytesIO(mp3_bytes))
    except Exception as e:
        print(f"[Audio Decode Error] {e}")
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


def _queue_sound_bytes(mp3_bytes: bytes, abort_event: Optional[threading.Event] = None) -> bool:
    """
    C3.2 (in-memory): Queue one decoded Sound as the NEXT chunk on the
    dedicated channel. Must only be called while the channel is busy with the
    previous chunk. Because queue() would silently overwrite a pending Sound,
    this waits — interruptibly, without busy-spinning — until the queue slot
    is free. Returns True when the Sound is queued (or played directly if the
    channel went idle), False if interrupted/failed.
    """
    if not mp3_bytes:
        return False
    if stop_audio:
        print("[TTS Interrupted] stop_audio=True detected before queueing. Aborting.")
        return False

    def _halted() -> bool:
        return stop_audio or (abort_event is not None and abort_event.is_set())

    sound = None
    try:
        sound = pygame.mixer.Sound(file=io.BytesIO(mp3_bytes))
    except Exception as e:
        print(f"[Audio Decode Error] {e}")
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
        # claim_lock guards the phrase counter and the synthesized-audio store.
        claim_lock = threading.Lock()
        claim_state = {"count": 0}
        # In-memory MP3 bytes per claimed sentence index (no temp files).
        chunk_audio: "dict[int, bytes]" = {}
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

        # ---- Delayed starter cue (Option B) ----
        # If no response audio has started 600 ms into the turn, one cached
        # JARVIS cue plays. cue_lock makes the "gate cancels vs timer fires"
        # decision atomic, so chunk 0 can never talk over the cue.
        cue_lock = threading.Lock()
        cue_ctl = {"cancelled": False, "fired": False}
        cue_done = threading.Event()
        cue_done.set()
        starter_timer: Optional[threading.Timer] = None
        with _starter_lock:
            cues_ready = bool(_starter_cues)
        if cues_ready and _starter_cues_enabled():
            cue_done.clear()

            def _fire_cue() -> None:
                with cue_lock:
                    if cue_ctl["cancelled"] or _aborted() or turn_abort.is_set():
                        cue_done.set()
                        return
                    cue_ctl["fired"] = True
                try:
                    _play_starter_cue(abort_event)
                except Exception as e:
                    print(f"[TTS Cue Error] {e}")
                finally:
                    cue_done.set()

            starter_timer = threading.Timer(STARTER_CUE_DELAY, _fire_cue)
            starter_timer.daemon = True
            starter_timer.start()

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
                    audio_bytes = _synthesize_sentence_bytes(item, voice)
                    ok = audio_bytes is not None
                    if ok:
                        with claim_lock:
                            chunk_audio[index] = audio_bytes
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
                            # First audio is coming from the fallback engine (or
                            # not at all): a pending starter cue must not fire.
                            with cue_lock:
                                cue_ctl["cancelled"] = True
                            if starter_timer is not None:
                                starter_timer.cancel()
                                starter_timer = None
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

                    chunk_bytes = chunk_audio.pop(chunk_index, b"")
                    # C3.2 continuous playback: chunk 0 starts the dedicated
                    # channel; subsequent chunks are queued (gapless, SDL
                    # starts them at the exact end of the previous Sound).
                    # The gate blocks in _wait_channel_idle only after the
                    # stream is fully queued, keeping synthesis ahead of
                    # playback. If queueing fails, fall back to the legacy
                    # load/play path for this chunk so audio still plays.
                    if chunk_index == 0:
                        # Starter cue sync: atomically decide cancel-vs-wait.
                        # If the timer has not fired yet, cancel it (fast
                        # response -> no cue). If it already fired, wait for
                        # the cue to finish so chunk 0 never overlaps it.
                        with cue_lock:
                            if not cue_ctl["fired"]:
                                cue_ctl["cancelled"] = True
                                if starter_timer is not None:
                                    starter_timer.cancel()
                                    starter_timer = None
                            cue_was_fired = cue_ctl["fired"]
                        if cue_was_fired:
                            while not cue_done.is_set():
                                if _aborted():
                                    break
                                cue_done.wait(0.02)
                        if _aborted():
                            reason = "interrupted"
                            break
                        if t_ref is not None and not _lat_state["playback_started"]:
                            _lat_state["playback_started"] = True
                            _lat("first playback call (channel play)")
                        if not _play_sound_bytes(chunk_bytes, abort_event):
                            reason = "interrupted" if _aborted() else "failed"
                            break
                    else:
                        if not _queue_sound_bytes(chunk_bytes, abort_event):
                            if _aborted():
                                reason = "interrupted"
                                break
                            # Queue attempt failed for a non-interrupt
                            # reason; fall back to legacy playback so the
                            # chunk is still heard.
                            if not _play_audio_bytes(chunk_bytes, abort_event):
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
            # terminate. Synthesized audio lives in memory only, so nothing to
            # reclaim on disk.
            turn_abort.set()
            # Never let a pending starter cue outlive its turn.
            with cue_lock:
                cue_ctl["cancelled"] = True
            if starter_timer is not None:
                starter_timer.cancel()
                starter_timer = None
            if not cue_done.is_set():
                cue_done.wait(0.5)
            for w in workers:
                w.join(timeout=TTS_WORKER_JOIN_TIMEOUT)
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

    def __init__(self, voice: Optional[str] = None, t_ref: Optional[float] = None,
                 summary_only: bool = False) -> None:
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
        # Expanded-HUD smart summary speech: speak only the opening 1-2
        # sentences, suppress the structured body, then emit ONE handoff cue.
        self._summary_only = summary_only
        self._summary_done = False
        self._summary_sentences_spoken = 0
        self._body_suppressed = False
        self._code_cue_emitted = False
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

    def _feed_spoken(self, sentence: str) -> None:
        """Internal: sanitize + fence-filter one phrase and queue it."""
        if not sentence:
            return
        filtered = self._filter_code_stream(sentence)
        if _code_block_summary() in filtered:
            # Remember a code-block cue was spoken so the expanded-HUD handoff
            # cue is never emitted twice on the same turn.
            self._code_cue_emitted = True
        text = clean_tts_text(filtered).strip()
        if not text:
            return
        with self._lock:
            if self._finished or self._ended:
                return
            self._ensure_worker()
        self._phrase_queue.put(text)

    def feed(self, sentence: str) -> None:
        """Queue one completed sentence (FIFO). Ignored after end()/cancel().
        Fenced code blocks spanning multiple streamed chunks are suppressed
        here and replaced by the spoken placeholder (once per block).

        summary_only=True (expanded HUD): only the opening 1-2 sentences are
        spoken; the structured body (headings, bullets, tables, code) is
        suppressed, and end() emits one handoff cue if body content was
        dropped."""
        if not sentence:
            return
        if not self._summary_only:
            self._feed_spoken(sentence)
            return
        if self._summary_done:
            if sentence.strip():
                self._body_suppressed = True
            return
        head, suppressed = _summary_head(sentence)
        if head:
            remaining = 2 - self._summary_sentences_spoken
            parts = [p for p in re.split(r"(?<=[.!?])\s+", head.strip()) if p]
            if remaining <= 0:
                self._body_suppressed = True
                self._summary_done = True
                return
            take = parts[:remaining]
            text = " ".join(take).strip()
            if text:
                self._feed_spoken(text)
            self._summary_sentences_spoken += len(take)
            if len(parts) > remaining:
                suppressed = True
        if suppressed:
            self._body_suppressed = True
        if suppressed or self._summary_sentences_spoken >= 2:
            self._summary_done = True

    def end(self) -> None:
        """Mark end of stream. A final unpunctuated fragment is still spoken.
        Ignored after a prior end() or cancel().

        summary_only sessions emit exactly one handoff cue when structured
        body content was suppressed (never alongside a code-block cue)."""
        if self._summary_only and self._body_suppressed and not self._code_cue_emitted:
            self._feed_spoken(_breakdown_summary())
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
