"""
Configuration module for L.E.O. Assistant.
Loads environment variables safely from .env and exposes strongly typed application settings.
"""

import os
from pathlib import Path
from dotenv import load_dotenv

# Define base directory (directory of this file)
BASE_DIR = Path(__file__).resolve().parent

# Load environment variables from .env file
ENV_PATH = BASE_DIR / ".env"
load_dotenv(dotenv_path=ENV_PATH, override=True)

# Ensure WebView2 transparent background
os.environ["WEBVIEW2_DEFAULT_BACKGROUND_COLOR"] = "00000000"

# ==============================================================================
# AI & GROQ CONFIGURATION
# ==============================================================================
def _key_list(pool_env: str, legacy_key: str = "") -> list[str]:
    """Multi-key pool: comma-separated values from <pool_env>, with the legacy
    single key (when still set) promoted to primary for backward compatibility.
    Duplicates are dropped while preserving order."""
    keys: list[str] = []
    for part in os.getenv(pool_env, "").split(","):
        k = part.strip()
        if k and k not in keys:
            keys.append(k)
    legacy = (legacy_key or "").strip()
    if legacy and legacy not in keys:
        keys.insert(0, legacy)
    return keys


GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "").strip()
GROQ_API_KEYS: list[str] = _key_list("GROQ_API_KEYS", GROQ_API_KEY)
GROQ_MODEL: str = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip()
GROQ_MAX_TOKENS: int = int(os.getenv("GROQ_MAX_TOKENS", "2048"))
# Expanded (1280x800 HUD) responses get a larger completion budget so
# structured Markdown answers (headings, tables, code) are not truncated.
GROQ_MAX_TOKENS_EXPANDED: int = int(os.getenv("GROQ_MAX_TOKENS_EXPANDED", "4096"))
MAX_CONVERSATION_HISTORY: int = int(os.getenv("MAX_CONVERSATION_HISTORY", "10"))

# ==============================================================================
# GEMINI MULTIMODAL VISION CONFIGURATION
# ==============================================================================
GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_API_KEYS: list[str] = _key_list("GEMINI_API_KEYS", GEMINI_API_KEY)
GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip()
# Mothership operations flag: screen-vision pipeline master switch (editable
# at runtime from the Control Panel; gates direct vision triggers only).
VISION_ENABLED: bool = os.getenv("VISION_ENABLED", "True").lower() in ("true", "1", "yes")

# ==============================================================================
# OPENROUTER CONFIGURATION (multi-key pool; heavy/long Workspace tasks)
# ==============================================================================
OPENROUTER_API_KEYS: list[str] = _key_list("OPENROUTER_API_KEYS", "")
OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"

# ==============================================================================
# SURFACE ROUTING (Island Pill vs Workspace vs Vision)
# ==============================================================================
_PROVIDER_NAMES = ("groq", "gemini", "openrouter")


def _provider_env(name: str, default: str) -> str:
    value = os.getenv(name, default).strip().lower()
    return value if value in _PROVIDER_NAMES else default


# Island Pill (Voice & Quick HUD): fast, short answers.
PILL_PROVIDER: str = _provider_env("PILL_PROVIDER", "groq")
PILL_MODEL: str = os.getenv("PILL_MODEL", "openai/gpt-oss-120b").strip()
PILL_FALLBACK_PROVIDER: str = _provider_env("PILL_FALLBACK_PROVIDER", "gemini")

# Full-Screen Workspace (Heavy Tasks & Long Responses).
WORKSPACE_PROVIDER: str = _provider_env("WORKSPACE_PROVIDER", "openrouter")
WORKSPACE_MODEL: str = os.getenv("WORKSPACE_MODEL", "openrouter/free").strip()
WORKSPACE_FALLBACK_PROVIDER: str = _provider_env("WORKSPACE_FALLBACK_PROVIDER", "gemini")

# Screen Capture / Vision.
VISION_PROVIDER: str = _provider_env("VISION_PROVIDER", "gemini")
VISION_MODEL: str = os.getenv("VISION_MODEL", "gemini-3.8-flash").strip()

# ==============================================================================
# SPOTIFY API CONFIGURATION
# ==============================================================================
SPOTIPY_CLIENT_ID: str = os.getenv("SPOTIPY_CLIENT_ID", "").strip()
SPOTIPY_CLIENT_SECRET: str = os.getenv("SPOTIPY_CLIENT_SECRET", "").strip()
SPOTIPY_REDIRECT_URI: str = os.getenv("SPOTIPY_REDIRECT_URI", "http://127.0.0.1:8888/callback").strip()

# ==============================================================================
# FLASK & SERVER CONFIGURATION
# ==============================================================================
FLASK_HOST: str = os.getenv("FLASK_HOST", "127.0.0.1").strip()
FLASK_PORT: int = int(os.getenv("FLASK_PORT", "5000"))
DEBUG_MODE: bool = os.getenv("DEBUG_MODE", "False").lower() in ("true", "1", "yes")
FRONTEND_TEMPLATE: str = "leo_frontend.html"

# ==============================================================================
# AUDIO & NEURAL TTS CONFIGURATION
# ==============================================================================
TTS_VOICE: str = os.getenv("TTS_VOICE", "en-GB-RyanNeural").strip()
TTS_RATE: str = os.getenv("TTS_RATE", "+10%").strip()
TTS_PITCH: str = os.getenv("TTS_PITCH", "-3Hz").strip()
# Expanded-HUD smart summary speech (speak opening sentences + one handoff
# cue instead of reading the full structured answer aloud).
AUTO_SUMMARY_SPEECH: bool = os.getenv("AUTO_SUMMARY_SPEECH", "True").lower() in ("true", "1", "yes")
# Pre-cached JARVIS starter cues master switch (butler persona only).
STARTER_CUES_ENABLED: bool = os.getenv("STARTER_CUES_ENABLED", "True").lower() in ("true", "1", "yes")
SPEECH_ENERGY_THRESHOLD: int = int(os.getenv("SPEECH_ENERGY_THRESHOLD", "150"))
SPEECH_DYNAMIC_ENERGY: bool = os.getenv("SPEECH_DYNAMIC_ENERGY", "False").lower() in ("true", "1", "yes")

# ==============================================================================
# SPEECH-TO-TEXT CONFIGURATION (Groq Whisper primary, Google web fallback)
# ==============================================================================
STT_MODEL: str = os.getenv("STT_MODEL", "whisper-large-v3-turbo").strip()
STT_LANGUAGE: str = os.getenv("STT_LANGUAGE", "en").strip()

# ==============================================================================
# PERSONA CONFIGURATION
# ==============================================================================
# "butler" (default): JARVIS-style persona - addresses the user as "Sir",
# calm dry wit, speakable replies. "neutral": plain assistant, no persona.
_persona_mode_env = os.getenv("LEO_PERSONA_MODE", "butler").strip().lower()
LEO_PERSONA_MODE: str = _persona_mode_env if _persona_mode_env in ("butler", "neutral") else "butler"

# ==============================================================================
# WAKE-WORD CONFIGURATION
# ==============================================================================
# Stage V1: the always-on wake-word listener is DISABLED by default; voice
# input is Push-to-Talk only (hold F12). Set WAKE_WORD_ENABLED=True in
# the environment/.env to restore always-on wake detection. The wake-word
# implementation, models and settings below are preserved and remain usable.
WAKE_WORD_ENABLED: bool = os.getenv("WAKE_WORD_ENABLED", "False").lower() in ("true", "1", "yes")
WAKE_WORD_MODEL_FILE = BASE_DIR / "leo.onnx"
DEFAULT_WAKE_WORD_MODEL: str = "leo.onnx" if WAKE_WORD_MODEL_FILE.exists() else "hey_jarvis"
WAKE_WORD_CONFIDENCE_THRESHOLD: float = float(os.getenv("WAKE_WORD_CONFIDENCE_THRESHOLD", "0.3"))

# ==============================================================================
# DESKTOP HUD WINDOW CONFIGURATION
# ==============================================================================
WINDOW_MIN_SIZE: tuple[int, int] = (1024, 600)
WINDOW_DEFAULT_SIZE: tuple[int, int] = (1440, 900)
WINDOW_MAXIMIZED: bool = True
WINDOW_TITLE: str = "L.E.O. ORCHESTRATOR // CYBERNETIC HUD"

# ==============================================================================
# COLLAPSED "DYNAMIC ISLAND" PILL GEOMETRY (Phase 1)
# ==============================================================================
# Actual pywebview window size while collapsed. The window must equal the
# visible pill so that transparent areas outside the pill do not intercept
# desktop clicks (click-through is handled in main.py via WM_NCHITTEST).
PILL_WIDTH: int = 260
PILL_HEIGHT: int = 44
PILL_TOP_MARGIN: int = 14          # top-centre offset from the top of the primary display
PILL_RADIUS: int = PILL_HEIGHT // 2  # capsule ends (fully rounded)

# Expanded conversational interface (Phase 1 Dynamic Island drop-down).
EXPANDED_WIDTH: int = 580
EXPANDED_HEIGHT: int = 440
