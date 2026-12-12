"""
==============================================================================
MOTHERSHIP SETTINGS & OPERATIONS SERVICE // hot-reload runtime configuration
==============================================================================
Safe read/write/hot-reload of runtime configuration for the Control Panel:

- Secrets (GROQ_API_KEY, GEMINI_API_KEY) are persisted via dotenv.set_key into
  .env, reloaded into os.environ via load_dotenv(override=True), applied to the
  config module, and pushed into live service clients WITHOUT restarting
  Python. Raw key values are NEVER returned by read APIs and NEVER logged:
  only `is_set: bool` and a masked hint (e.g. "gsk_••••abcd").
- Voice settings (TTS_VOICE/TTS_RATE/TTS_PITCH) are applied to config at
  runtime; audio_service reads config at synthesis time, so changes take
  effect immediately. Starter cues are re-synthesized in the background so
  cached JARVIS cues match the new voice/speed.
- Operations flags gate vision triggers, smart summary speech, and starter
  cues. WAKE_WORD_ENABLED is persisted and applied on next launch (the
  always-on listener thread cannot be safely stopped mid-loop).

This module imports config + hud_events only at module scope; heavier
services (agent/speech/audio) are imported lazily inside functions to keep
import order safe for tests.
"""

import json
import os
import re
import subprocess
import threading
import uuid
from pathlib import Path
from typing import Any, Optional

import dotenv

import config
from services.hud_events import publish_hud_event

# Overridable by tests: settings_service.ENV_PATH = tmp_path / ".env"
ENV_PATH: Path = Path(config.ENV_PATH)

# ==============================================================================
# EDITABLE KEY REGISTRY
# ==============================================================================

SECRET_KEYS: tuple[str, ...] = ("GROQ_API_KEY", "GEMINI_API_KEY")

# Multi-provider key pools: .env stores comma-separated key lists per provider.
# The legacy single GROQ_API_KEY / GEMINI_API_KEY remain supported (they are
# promoted to primary automatically when their pool env is absent).
PROVIDERS: tuple[str, ...] = ("groq", "gemini", "openrouter")
PROVIDER_POOL_ENVS: dict[str, str] = {
    "groq": "GROQ_API_KEYS",
    "gemini": "GEMINI_API_KEYS",
    "openrouter": "OPENROUTER_API_KEYS",
}
PROVIDER_CONFIG_ATTRS: dict[str, str] = {
    "groq": "GROQ_API_KEYS",
    "gemini": "GEMINI_API_KEYS",
    "openrouter": "OPENROUTER_API_KEYS",
}
PROVIDER_LEGACY_KEYS: dict[str, str] = {
    "groq": "GROQ_API_KEY",
    "gemini": "GEMINI_API_KEY",
}

VOICE_PRESETS: tuple[str, ...] = (
    "en-GB-RyanNeural",
    "en-GB-ThomasNeural",
    "en-IN-PrabhatNeural",
    "en-US-GuyNeural",
    "en-US-AriaNeural",
)

BOOL_KEYS: tuple[str, ...] = (
    "STARTER_CUES_ENABLED",
    "WAKE_WORD_ENABLED",
    "VISION_ENABLED",
    "AUTO_SUMMARY_SPEECH",
)

STR_KEYS: tuple[str, ...] = (
    "TTS_VOICE",
    "TTS_RATE",
    "TTS_PITCH",
    "LEO_PERSONA_MODE",
    "GROQ_MODEL",
    "GEMINI_MODEL",
    "STT_MODEL",
    # Surface routing (Island Pill vs Workspace vs Vision)
    "PILL_PROVIDER",
    "PILL_MODEL",
    "PILL_FALLBACK_PROVIDER",
    "WORKSPACE_PROVIDER",
    "WORKSPACE_MODEL",
    "WORKSPACE_FALLBACK_PROVIDER",
    "VISION_PROVIDER",
    "VISION_MODEL",
)

PROVIDER_SETTING_KEYS: tuple[str, ...] = (
    "PILL_PROVIDER",
    "PILL_FALLBACK_PROVIDER",
    "WORKSPACE_PROVIDER",
    "WORKSPACE_FALLBACK_PROVIDER",
    "VISION_PROVIDER",
)

MODEL_SETTING_KEYS: tuple[str, ...] = (
    "GROQ_MODEL",
    "GEMINI_MODEL",
    "STT_MODEL",
    "PILL_MODEL",
    "WORKSPACE_MODEL",
    "VISION_MODEL",
)

EDITABLE_KEYS: tuple[str, ...] = SECRET_KEYS + STR_KEYS + BOOL_KEYS

RATE_MIN, RATE_MAX = -15, 30       # percent, e.g. "-15%" .. "+30%"
PITCH_MIN, PITCH_MAX = -10, 10     # Hz, e.g. "-10Hz" .. "+10Hz"

_VOICE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]{1,60}$")
_RATE_RE = re.compile(r"^([+-]?\d{1,3})\s*%$")
_PITCH_RE = re.compile(r"^([+-]?\d{1,3})\s*Hz$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}$")
_SECRET_RE = re.compile(r"^\S{1,200}$")

_lock = threading.RLock()

# Fleet runtime state (pill visibility is toggled via hud_visibility events;
# the shell owns the real window state, this is just the last intent sent).
_pill_visible = True


# ==============================================================================
# SECRETS: masked reads only — raw values never leave this module
# ==============================================================================

def mask_secret(value: str) -> Optional[str]:
    """Masked hint like "gsk_••••abcd". Returns None when unset."""
    value = (value or "").strip()
    if not value:
        return None
    if len(value) <= 8:
        return "••••"
    return value[:4] + "••••" + value[-4:]


def _env_value(key: str) -> str:
    """Live value: config attribute first (hot-reloaded), then os.environ."""
    return str(getattr(config, key, "") or os.environ.get(key, "") or "")


def get_secret_status() -> dict:
    """is_set + masked hint per secret key. NEVER includes raw values."""
    return {
        key: {
            "is_set": bool(_env_value(key)),
            "hint": mask_secret(_env_value(key)),
        }
        for key in SECRET_KEYS
    }


# ==============================================================================
# MULTI-KEY VAULT (per-provider pools with rotation support)
# ==============================================================================

def get_key_pool(provider: str) -> list[str]:
    """Raw key pool for a provider (in-memory module use only; never returned
    over HTTP). Order matters: index 0 is the primary key.

    Reads os.environ directly: the config attributes for pool envs are lists
    (str() of them would corrupt parsing). Each comma segment is stripped of
    list-repr artifacts ([, ], ', ") for robustness.
    """
    env_name = PROVIDER_POOL_ENVS.get(provider)
    if not env_name:
        return []
    raw = os.environ.get(env_name, "") or ""
    keys: list[str] = []
    for part in raw.split(","):
        k = part.strip().strip("[]'\"").strip()
        if k and k not in keys:
            keys.append(k)
    legacy_name = PROVIDER_LEGACY_KEYS.get(provider)
    if legacy_name:
        legacy = _env_value(legacy_name).strip()
        if legacy and legacy not in keys:
            keys.insert(0, legacy)
    return keys


def get_key_status() -> dict:
    """Masked chip list per provider: [{"index": 0, "hint": "gsk_••••abcd"}]."""
    return {
        provider: [
            {"index": i, "hint": mask_secret(key)}
            for i, key in enumerate(get_key_pool(provider))
        ]
        for provider in PROVIDERS
    }


def _save_key_pool(provider: str, keys: list[str]) -> None:
    """Persist the pool to .env and push live values into config + environ."""
    with _lock:
        dotenv.set_key(str(ENV_PATH), PROVIDER_POOL_ENVS[provider], ",".join(keys), quote_mode="always")
        dotenv.load_dotenv(dotenv_path=ENV_PATH, override=True)
        joined = ",".join(keys)
        os.environ[PROVIDER_POOL_ENVS[provider]] = joined
        setattr(config, PROVIDER_CONFIG_ATTRS[provider], list(keys))
        # Keep the legacy single-key attributes in lockstep (index 0 = primary)
        # so services that still read them keep working.
        legacy_name = PROVIDER_LEGACY_KEYS.get(provider)
        if legacy_name:
            primary = keys[0] if keys else ""
            os.environ[legacy_name] = primary
            setattr(config, legacy_name, primary)


def key_pool_action(action: str, provider: str, api_key: Optional[str] = None,
                    index: Optional[int] = None) -> dict:
    """Vault operations: add / remove / reorder (promote to primary).

    Returns masked chips only. Hot-reloads live service clients on change and
    broadcasts settings_updated (key NAMES only, never values).
    """
    provider = (provider or "").strip().lower()
    if provider not in PROVIDERS:
        return {"ok": False, "error": f"unknown provider: {provider!r}"}

    with _lock:
        keys = get_key_pool(provider)
        if action == "add":
            key = (api_key or "").strip()
            if not key or not _SECRET_RE.match(key):
                return {"ok": False, "error": "api_key: invalid key format (no whitespace allowed)."}
            if key in keys:
                return {"ok": False, "error": "key already in pool."}
            keys.append(key)
        elif action == "remove":
            if index is None or not (0 <= index < len(keys)):
                return {"ok": False, "error": f"index out of range (pool has {len(keys)} keys)."}
            keys.pop(int(index))
        elif action == "reorder":
            if index is None or not (0 <= index < len(keys)):
                return {"ok": False, "error": f"index out of range (pool has {len(keys)} keys)."}
            keys.insert(0, keys.pop(int(index)))
        else:
            return {"ok": False, "error": f"unknown vault action: {action!r}"}

        try:
            _save_key_pool(provider, keys)
        except Exception as e:
            return {"ok": False, "error": f".env persistence failed: {e}"}

        # Hot-reload live clients (agent/speech/vision) for this provider.
        try:
            from services import agent_service
            from services import speech_service
            from services import vision_service
            agent_service.refresh_clients()
            speech_service.refresh_clients()
            vision_service.refresh_clients()
            clients_reloaded = True
        except Exception:
            clients_reloaded = False

    publish_hud_event("settings_updated", {
        "applied": [PROVIDER_POOL_ENVS[provider]],
        "clients_reloaded": clients_reloaded,
        "cues_refreshed": False,
        "needs_restart": [],
    })
    return {
        "ok": True,
        "provider": provider,
        "keys": [{"index": i, "hint": mask_secret(k)} for i, k in enumerate(keys)],
    }


# ==============================================================================
# SURFACE API PROFILES (data/api_profiles.json)
# ==============================================================================
# Structured, unlimited per-surface API entries. Replaces the rigid 3-provider
# layout while .env legacy keys stay synchronized for backward compatibility.
# Raw api_key values live ONLY in this file (gitignored under data/) and in
# memory; GET/SSE surfaces expose masked hints only.

API_PROFILES_PATH: Path = Path(config.BASE_DIR) / "data" / "api_profiles.json"

SURFACES: tuple[str, ...] = ("hud", "workspace", "vision")
PROFILE_PROVIDERS: tuple[str, ...] = ("groq", "gemini", "openrouter", "custom")

_DEFAULT_PROFILE_MODELS: dict[str, str] = {
    "groq": "openai/gpt-oss-120b",
    "gemini": "gemini-3.8-flash",
    "openrouter": "openrouter/free",
    "custom": "gpt-4o-mini",
}
_DEFAULT_PROFILE_BASE_URLS: dict[str, str] = {
    "groq": "",
    "gemini": "",
    "openrouter": config.OPENROUTER_BASE_URL,
    "custom": "",
}

_profiles_lock = threading.Lock()
_profiles_cache: Optional[dict] = None


def _empty_profiles() -> dict:
    return {surface: [] for surface in SURFACES}


def _new_profile(surface: str, provider: str, api_key: str, label: str = "",
                 model: str = "", base_url: str = "") -> dict:
    return {
        "id": uuid.uuid4().hex[:8],
        "surface": surface,
        "label": (label or f"{provider.title()} API")[:60],
        "provider": provider,
        "base_url": base_url or _DEFAULT_PROFILE_BASE_URLS.get(provider, ""),
        "model": model or _DEFAULT_PROFILE_MODELS.get(provider, ""),
        "api_key": api_key,
        "enabled": True,
    }


def _seed_profiles_from_env() -> dict:
    """Seed hud/workspace profiles from legacy .env keys (first run only)."""
    profiles = _empty_profiles()
    for i, key in enumerate(get_key_pool("groq")):
        profiles["hud"].append(_new_profile("hud", "groq", key, label=f"Groq Fast #{i + 1}"))
    for i, key in enumerate(get_key_pool("openrouter")):
        profiles["workspace"].append(_new_profile("workspace", "openrouter", key, label=f"OpenRouter #{i + 1}"))
    for i, key in enumerate(get_key_pool("gemini")):
        profiles["workspace"].append(_new_profile("workspace", "gemini", key, label=f"Gemini #{i + 1}"))
    return profiles


def _sanitize_profiles(data: dict) -> dict:
    clean = _empty_profiles()
    for surface in SURFACES:
        entries = data.get(surface) if isinstance(data.get(surface), list) else []
        for e in entries:
            if not isinstance(e, dict):
                continue
            provider = str(e.get("provider", "")).strip().lower()
            if provider not in PROFILE_PROVIDERS:
                continue
            api_key = str(e.get("api_key", "") or "").strip()
            if not api_key:
                continue
            clean[surface].append({
                "id": str(e.get("id") or uuid.uuid4().hex[:8])[:16],
                "surface": surface,
                "label": str(e.get("label", "") or f"{provider.title()} API")[:60],
                "provider": provider,
                "base_url": str(e.get("base_url", "") or _DEFAULT_PROFILE_BASE_URLS.get(provider, "")),
                "model": str(e.get("model", "") or _DEFAULT_PROFILE_MODELS.get(provider, "")),
                "api_key": api_key,
                "enabled": bool(e.get("enabled", True)),
            })
    return clean


def _load_profiles() -> dict:
    global _profiles_cache
    if _profiles_cache is not None:
        return _profiles_cache
    data: Any = None
    try:
        if API_PROFILES_PATH.is_file():
            data = json.loads(API_PROFILES_PATH.read_text(encoding="utf-8"))
    except Exception:
        data = None
    if not isinstance(data, dict):
        data = _seed_profiles_from_env()
        _profiles_cache = _sanitize_profiles(data)
        _save_profiles(_profiles_cache)
        return _profiles_cache
    _profiles_cache = _sanitize_profiles(data)
    return _profiles_cache


def _sync_legacy_env_from_profiles(data: dict) -> None:
    """Mirror profiles into .env legacy key pools (backward compatibility)."""
    by_provider: dict[str, list[str]] = {p: [] for p in ("groq", "gemini", "openrouter")}
    for surface in SURFACES:
        for e in data.get(surface, []):
            provider = e.get("provider")
            key = e.get("api_key")
            if provider in by_provider and key and key not in by_provider[provider]:
                by_provider[provider].append(key)
    for provider, keys in by_provider.items():
        env_name = PROVIDER_POOL_ENVS[provider]
        joined = ",".join(keys)
        try:
            dotenv.set_key(str(ENV_PATH), env_name, joined, quote_mode="always")
        except Exception:
            pass
        os.environ[env_name] = joined
        setattr(config, PROVIDER_CONFIG_ATTRS[provider], list(keys))
        legacy_name = PROVIDER_LEGACY_KEYS.get(provider)
        if legacy_name:
            primary = keys[0] if keys else ""
            os.environ[legacy_name] = primary
            setattr(config, legacy_name, primary)


def _save_profiles(data: dict) -> None:
    global _profiles_cache
    _profiles_cache = data
    try:
        API_PROFILES_PATH.parent.mkdir(parents=True, exist_ok=True)
        API_PROFILES_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception as e:
        print(f"[API Profiles] persist failed: {e}")
    _sync_legacy_env_from_profiles(data)


def _mask_profile(entry: dict) -> dict:
    out = {k: v for k, v in entry.items() if k != "api_key"}
    out["key_hint"] = mask_secret(entry.get("api_key", ""))
    return out


def get_api_profiles_masked() -> dict:
    """Masked surface profile lists for the Control Panel (no raw keys)."""
    data = _load_profiles()
    return {surface: [_mask_profile(e) for e in data[surface]] for surface in SURFACES}


def get_enabled_profiles(surface: str) -> list[dict]:
    """Enabled raw profiles for a surface in priority order (module use only)."""
    data = _load_profiles()
    return [dict(e) for e in data.get(surface, []) if e.get("enabled", True)]


def _find_profile(profile_id: str) -> tuple[Optional[str], Optional[dict]]:
    data = _load_profiles()
    for surface in SURFACES:
        for entry in data[surface]:
            if entry.get("id") == profile_id:
                return surface, entry
    return None, None


def _test_profile(entry: dict) -> dict:
    """Minimal 1-token ping with this entry's provider/base_url/model/key."""
    import time
    start = time.time()
    provider = entry.get("provider")
    key = entry.get("api_key") or ""
    model = entry.get("model") or _DEFAULT_PROFILE_MODELS.get(provider, "")
    try:
        if provider == "gemini":
            from google import genai
            client = genai.Client(api_key=key)
            client.models.generate_content(
                model=model,
                contents="Reply OK",
                config={"max_output_tokens": 8},
            )
        else:
            from groq import Groq
            base_url = (entry.get("base_url") or "").strip() or None
            client = Groq(api_key=key, base_url=base_url)
            client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": "Reply OK"}],
                max_tokens=5,
            )
        return {"ok": True, "latency_ms": int((time.time() - start) * 1000)}
    except Exception as e:
        return {"ok": False, "error": str(e)[:300]}


def profile_action(payload: dict) -> dict:
    """Surface API profile CRUD: add / promote / toggle / update / remove / test."""
    payload = payload or {}
    action = str(payload.get("action", "")).strip().lower()
    profile_id = str(payload.get("id", "")).strip()

    if action == "test":
        _, entry = _find_profile(profile_id)
        if entry is None:
            return {"ok": False, "error": "unknown profile id"}
        return _test_profile(entry)

    with _profiles_lock:
        data = _load_profiles()
        surface = str(payload.get("surface", "")).strip().lower()

        if action == "add":
            if surface not in SURFACES:
                return {"ok": False, "error": f"surface must be one of {', '.join(SURFACES)}."}
            provider = str(payload.get("provider", "")).strip().lower()
            if provider not in PROFILE_PROVIDERS:
                return {"ok": False, "error": f"provider must be one of {', '.join(PROFILE_PROVIDERS)}."}
            api_key = str(payload.get("api_key", "") or "").strip()
            if not api_key or not _SECRET_RE.match(api_key):
                return {"ok": False, "error": "api_key: invalid key format (no whitespace allowed)."}
            model = str(payload.get("model", "") or "").strip() or _DEFAULT_PROFILE_MODELS.get(provider, "")
            if not _MODEL_RE.match(model):
                return {"ok": False, "error": "model: invalid model name."}
            base_url = str(payload.get("base_url", "") or "").strip()
            if base_url and not base_url.startswith(("http://", "https://")):
                return {"ok": False, "error": "base_url must start with http:// or https://."}
            if provider == "custom" and not base_url:
                return {"ok": False, "error": "custom provider requires a base_url."}
            entry = _new_profile(surface, provider, api_key,
                                 label=str(payload.get("label", "") or "").strip(),
                                 model=model, base_url=base_url)
            data[surface].append(entry)
            result_surface = surface
        else:
            found_surface, entry = None, None
            for s in SURFACES:
                for e in data[s]:
                    if e.get("id") == profile_id:
                        found_surface, entry = s, e
                        break
                if entry is not None:
                    break
            if entry is None:
                return {"ok": False, "error": "unknown profile id"}
            surface, result_surface = found_surface, found_surface

            if action == "promote":
                data[surface].remove(entry)
                data[surface].insert(0, entry)
            elif action == "toggle":
                entry["enabled"] = not bool(entry.get("enabled", True))
            elif action == "update":
                for field in ("label", "model", "base_url"):
                    if field not in payload:
                        continue
                    value = str(payload.get(field, "") or "").strip()
                    if field == "model":
                        if not _MODEL_RE.match(value):
                            return {"ok": False, "error": "model: invalid model name."}
                    elif field == "base_url" and value and not value.startswith(("http://", "https://")):
                        return {"ok": False, "error": "base_url must start with http:// or https://."}
                    elif field == "label":
                        value = value[:60]
                    entry[field] = value
            elif action == "remove":
                data[surface].remove(entry)
            else:
                return {"ok": False, "error": f"unknown profile action: {action!r}"}

        _save_profiles(data)

    # Hot-reload live clients + broadcast (key NAMES only, never values).
    try:
        from services import agent_service
        from services import speech_service
        from services import vision_service
        agent_service.refresh_clients()
        speech_service.refresh_clients()
        vision_service.refresh_clients()
        clients_reloaded = True
    except Exception:
        clients_reloaded = False

    publish_hud_event("settings_updated", {
        "applied": [f"api_profiles:{result_surface}"],
        "clients_reloaded": clients_reloaded,
        "cues_refreshed": False,
        "needs_restart": [],
    })
    return {
        "ok": True,
        "surface": result_surface,
        "api_profiles": get_api_profiles_masked(),
    }


# ==============================================================================
# SETTINGS READ
# ==============================================================================

def get_settings() -> dict:
    """Current non-secret editable settings (raw values; no secrets here)."""
    return {
        "voice": {
            "TTS_VOICE": _env_value("TTS_VOICE"),
            "TTS_RATE": _env_value("TTS_RATE"),
            "TTS_PITCH": _env_value("TTS_PITCH"),
            "STARTER_CUES_ENABLED": bool(getattr(config, "STARTER_CUES_ENABLED", True)),
            "presets": list(VOICE_PRESETS),
        },
        "persona_models": {
            "LEO_PERSONA_MODE": _env_value("LEO_PERSONA_MODE") or "butler",
            "GROQ_MODEL": _env_value("GROQ_MODEL"),
            "GEMINI_MODEL": _env_value("GEMINI_MODEL"),
            "STT_MODEL": _env_value("STT_MODEL"),
        },
        "operations": {
            "WAKE_WORD_ENABLED": bool(getattr(config, "WAKE_WORD_ENABLED", False)),
            "VISION_ENABLED": bool(getattr(config, "VISION_ENABLED", True)),
            "AUTO_SUMMARY_SPEECH": bool(getattr(config, "AUTO_SUMMARY_SPEECH", True)),
        },
        "routing": {
            "providers": list(PROVIDERS),
            "PILL_PROVIDER": _env_value("PILL_PROVIDER") or "groq",
            "PILL_MODEL": _env_value("PILL_MODEL") or "openai/gpt-oss-120b",
            "PILL_FALLBACK_PROVIDER": _env_value("PILL_FALLBACK_PROVIDER") or "gemini",
            "WORKSPACE_PROVIDER": _env_value("WORKSPACE_PROVIDER") or "openrouter",
            "WORKSPACE_MODEL": _env_value("WORKSPACE_MODEL") or "openrouter/free",
            "WORKSPACE_FALLBACK_PROVIDER": _env_value("WORKSPACE_FALLBACK_PROVIDER") or "gemini",
            "VISION_PROVIDER": _env_value("VISION_PROVIDER") or "gemini",
            "VISION_MODEL": _env_value("VISION_MODEL") or "gemini-3.8-flash",
        },
        "limits": {
            "rate_min": RATE_MIN,
            "rate_max": RATE_MAX,
            "pitch_min": PITCH_MIN,
            "pitch_max": PITCH_MAX,
        },
    }


def get_state() -> dict:
    """Everything the Control Panel needs on load (no raw secrets)."""
    return {
        "secrets": get_secret_status(),
        "key_pools": get_key_status(),
        "api_profiles": get_api_profiles_masked(),
        "settings": get_settings(),
    }


# ==============================================================================
# VALIDATION
# ==============================================================================

def _coerce_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("true", "1", "yes", "on")


def _validate_one(key: str, raw: Any) -> tuple[Optional[str], Optional[str]]:
    """Validate one key/value. Returns (env_string, error). env None => error."""
    if key in SECRET_KEYS:
        text = "" if raw is None else str(raw).strip()
        if text == "":
            return "", None  # explicit clear
        if not _SECRET_RE.match(text):
            return None, f"{key}: invalid key format (no whitespace allowed)."
        return text, None

    if key in BOOL_KEYS:
        return ("true" if _coerce_bool(raw) else "false"), None

    text = str(raw if raw is not None else "").strip()

    if key == "TTS_VOICE":
        if text in VOICE_PRESETS:
            return text, None
        if _VOICE_RE.match(text):
            return text, None
        return None, f"TTS_VOICE: use a preset ({', '.join(VOICE_PRESETS)}) or a valid custom voice name."

    if key == "TTS_RATE":
        m = _RATE_RE.match(text)
        if not m:
            return None, 'TTS_RATE: format must be like "+10%" or "-5%".'
        pct = int(m.group(1))
        if not (RATE_MIN <= pct <= RATE_MAX):
            return None, f"TTS_RATE: must be between {RATE_MIN}% and +{RATE_MAX}%."
        sign = "+" if pct >= 0 else "-"
        return f"{sign}{abs(pct)}%", None

    if key == "TTS_PITCH":
        m = _PITCH_RE.match(text)
        if not m:
            return None, 'TTS_PITCH: format must be like "-3Hz" or "+5Hz".'
        hz = int(m.group(1))
        if not (PITCH_MIN <= hz <= PITCH_MAX):
            return None, f"TTS_PITCH: must be between {PITCH_MIN}Hz and +{PITCH_MAX}Hz."
        sign = "+" if hz >= 0 else "-"
        return f"{sign}{abs(hz)}Hz", None

    if key == "LEO_PERSONA_MODE":
        mode = text.lower()
        if mode in ("butler", "neutral"):
            return mode, None
        return None, 'LEO_PERSONA_MODE: must be "butler" or "neutral".'

    if key in PROVIDER_SETTING_KEYS:
        value = text.lower()
        if value in PROVIDERS:
            return value, None
        return None, f"{key}: provider must be one of {', '.join(PROVIDERS)}."

    if key in MODEL_SETTING_KEYS:
        if _MODEL_RE.match(text):
            return text, None
        return None, f"{key}: invalid model name (allowed: letters, digits, . _ : / -)."

    return None, f"{key}: not an editable setting."


def validate_updates(payload: dict) -> tuple[dict, list[str]]:
    """Validate a partial update payload. Returns ({key: env_string}, errors)."""
    updates: dict[str, str] = {}
    errors: list[str] = []
    for key, raw in (payload or {}).items():
        if key not in EDITABLE_KEYS:
            errors.append(f"{key}: not an editable setting.")
            continue
        env_value, error = _validate_one(key, raw)
        if error:
            errors.append(error)
        elif env_value is not None:
            updates[key] = env_value
    return updates, errors


# ==============================================================================
# HOT-RELOAD APPLY
# ==============================================================================

def _persist_env(updates: dict) -> None:
    """Write key=value pairs to .env and reload into os.environ (override)."""
    for key, value in updates.items():
        dotenv.set_key(str(ENV_PATH), key, value, quote_mode="always")
    dotenv.load_dotenv(dotenv_path=ENV_PATH, override=True)
    for key, value in updates.items():
        os.environ[key] = value


def _apply_config(updates: dict) -> None:
    """Push validated env strings onto the config module with correct types."""
    for key, value in updates.items():
        if key in BOOL_KEYS:
            setattr(config, key, value.lower() == "true")
        else:
            setattr(config, key, value)
        # Legacy secret edits stay in lockstep with the key pool: setting a
        # secret promotes it to pool primary; clearing it leaves the pool env
        # (the vault is the source of truth there).
        if key in PROVIDER_LEGACY_KEYS.values():
            _sync_secret_to_pool(key, value)


def _sync_secret_to_pool(key: str, value: str) -> None:
    """Mirror a legacy GROQ_API_KEY / GEMINI_API_KEY edit into its provider
    pool (promote to primary / dedupe). Persists to .env + os.environ."""
    provider = next(p for p, legacy in PROVIDER_LEGACY_KEYS.items() if legacy == key)
    if not value:
        return
    raw = os.environ.get(PROVIDER_POOL_ENVS[provider], "") or ""
    keys: list[str] = []
    for part in raw.split(","):
        k = part.strip().strip("[]'\"").strip()
        if k and k not in keys:
            keys.append(k)
    keys = [k for k in keys if k != value]
    keys.insert(0, value)
    joined = ",".join(keys)
    dotenv.set_key(str(ENV_PATH), PROVIDER_POOL_ENVS[provider], joined, quote_mode="always")
    dotenv.load_dotenv(dotenv_path=ENV_PATH, override=True)
    os.environ[PROVIDER_POOL_ENVS[provider]] = joined
    setattr(config, PROVIDER_CONFIG_ATTRS[provider], list(keys))


def _hot_reload(updates: dict) -> dict:
    """Push live values into cached service clients / cue caches.

    Returns a report: {"clients_reloaded": bool, "cues_refreshed": bool}.
    Never raises, never logs secret values.
    """
    report = {"clients_reloaded": False, "cues_refreshed": False}

    if any(k in SECRET_KEYS for k in updates):
        from services import agent_service
        from services import speech_service
        from services import vision_service
        report["clients_reloaded"] = agent_service.refresh_clients()
        speech_service.refresh_clients()
        vision_service.refresh_clients()

    voice_changed = any(k in ("TTS_VOICE", "TTS_RATE", "TTS_PITCH") for k in updates)
    cues_flag_changed = "STARTER_CUES_ENABLED" in updates
    persona_changed = "LEO_PERSONA_MODE" in updates
    if voice_changed or cues_flag_changed or persona_changed:
        from services import audio_service
        audio_service.refresh_starter_cues()
        report["cues_refreshed"] = True

    return report


def apply_updates(payload: dict) -> dict:
    """Validate + persist + hot-reload a partial settings update.

    Broadcasts a "settings_updated" event on /hud_events (payload contains
    only applied key NAMES and flags — never values, never secrets).
    """
    updates, errors = validate_updates(payload)
    report: dict[str, Any] = {"ok": not errors, "applied": [], "errors": errors}
    if errors:
        return report

    with _lock:
        try:
            _persist_env(updates)
        except Exception as e:
            report["ok"] = False
            report["errors"].append(f".env persistence failed: {e}")
            return report
        _apply_config(updates)
        reload_report = _hot_reload(updates)

    needs_restart = []
    if "WAKE_WORD_ENABLED" in updates:
        needs_restart.append("WAKE_WORD_ENABLED")

    report["applied"] = sorted(updates.keys())
    report["clients_reloaded"] = reload_report["clients_reloaded"]
    report["cues_refreshed"] = reload_report["cues_refreshed"]
    report["needs_restart"] = needs_restart

    publish_hud_event("settings_updated", {
        "applied": report["applied"],
        "clients_reloaded": report["clients_reloaded"],
        "cues_refreshed": report["cues_refreshed"],
        "needs_restart": needs_restart,
    })
    return report


# ==============================================================================
# TEST VOICE
# ==============================================================================

def test_voice(text: Optional[str] = None) -> None:
    """Speak a short sample with the ACTIVE voice/rate/pitch config."""
    from services.audio_service import speak
    sample = (text or "").strip() or "Voice calibration complete Sir."
    speak(sample[:200], non_blocking=True)


# ==============================================================================
# SHIPS & FLEET
# ==============================================================================

SPATIAL_DIR = config.BASE_DIR.parent / "leo-spatial"


def fleet_status() -> dict:
    """Availability/health of the ships the Mothership can command."""
    spatial_present = SPATIAL_DIR.is_dir() and (SPATIAL_DIR / "package.json").is_file()
    from services.hud_events import subscriber_count
    return {
        "island-pill": {
            "available": True,
            "hud_clients": subscriber_count(),
            "visible": _pill_visible,
        },
        "leo-spatial": {
            "available": spatial_present,
            "path": str(SPATIAL_DIR),
        },
        "chat-hud": {
            "available": True,
            "url": "/hud",
        },
    }


_FLEET_ACTIONS = (
    "open_control_panel",
    "toggle_pill_visibility",
    "center_pill",
    "launch_spatial",
    "open_chat_workspace",
    "workspace_minimize",
    "workspace_toggle_maximize",
    "workspace_close",
    "control_panel_minimize",
    "control_panel_close",
)

# Frameless caption controls: broadcast-only intents consumed by the Tauri
# shell's /hud_events watcher.
_WINDOW_CAPTION_ACTIONS = (
    "workspace_minimize",
    "workspace_toggle_maximize",
    "workspace_close",
    "control_panel_minimize",
    "control_panel_close",
)


def _launch_spatial() -> dict:
    """Best-effort detached launch of the leo-spatial dev server.

    Created with CREATE_BREAKAWAY_FROM_JOB so it survives the Mothership's
    kill-on-close Job Object (falls back to a plain spawn if breakaway is
    not permitted). Never raises to the caller.
    """
    script = SPATIAL_DIR / "package.json"
    if not script.is_file():
        return {"ok": False, "error": "leo-spatial not found on disk (no package.json)."}
    try:
        flags = 0
        if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
            flags |= subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            flags |= 0x01000000  # CREATE_BREAKAWAY_FROM_JOB
        subprocess.Popen(
            ["npm.cmd", "run", "dev"],
            cwd=str(SPATIAL_DIR),
            creationflags=flags,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        )
        return {"ok": True, "message": "leo-spatial dev server launched."}
    except Exception as e:
        try:  # retry without breakaway (backend itself is not in a job when
              # launched via Launch_LEO.vbs / manual run)
            subprocess.Popen(
                ["npm.cmd", "run", "dev"],
                cwd=str(SPATIAL_DIR),
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
            )
            return {"ok": True, "message": "leo-spatial dev server launched (no job breakaway)."}
        except Exception as e2:
            return {"ok": False, "error": f"launch failed: {e2}"}


def fleet_action(action: str, params: Optional[dict] = None) -> dict:
    """Dispatch one Mothership fleet command. Safe, non-blocking."""
    global _pill_visible
    action = (action or "").strip()
    params = params or {}
    if action not in _FLEET_ACTIONS:
        return {"ok": False, "error": f"unknown fleet action: {action!r}"}

    if action == "open_control_panel":
        publish_hud_event("open_control_panel", {})
        return {"ok": True, "message": "open_control_panel intent published."}

    if action == "toggle_pill_visibility":
        desired = params.get("visible")
        _pill_visible = bool(desired) if isinstance(desired, bool) else (not _pill_visible)
        publish_hud_event("hud_visibility", {"action": "show" if _pill_visible else "hide"})
        return {"ok": True, "message": f"pill {'shown' if _pill_visible else 'hidden'}."}

    if action == "center_pill":
        publish_hud_event("hud_center", {})
        return {"ok": True, "message": "pill re-centre intent published."}

    if action == "launch_spatial":
        return _launch_spatial()

    if action in _WINDOW_CAPTION_ACTIONS:
        publish_hud_event(action, {})
        return {"ok": True, "message": f"{action} intent published."}

    # open_chat_workspace: the full-screen Workspace is its own native window;
    # the shell opens/focuses it on this intent.
    publish_hud_event("open_workspace", {})
    return {"ok": True, "message": "open_workspace intent published."}
