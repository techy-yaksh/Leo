"""
==============================================================================
AI AGENT SERVICE // GROQ LPU + GEMINI 3.8 FLASH MULTIMODAL VISION
==============================================================================
Orchestrates dual-API AI capabilities:
- Groq LPU (openai/gpt-oss-120b) with real-time token streaming and function calling.
- Google Gemini 3.8 Flash (gemini-3.8-flash) for multimodal screen analysis.
"""

import json
import os
from types import SimpleNamespace
from typing import Any, Callable, Generator
from groq import Groq

import config
from services import settings_service
from services.system_service import (
    open_application,
    locate_file,
    play_spotify_song,
    perform_web_search,
    get_system_health,
    set_system_volume,
)
from services.vision_service import capture_screen_b64, analyze_screen_with_gemini

# Initialize Groq client securely from central config (primary pool key).
groq_client: Groq | None = None
if config.GROQ_API_KEY and "your_" not in config.GROQ_API_KEY.lower():
    try:
        groq_client = Groq(api_key=config.GROQ_API_KEY)
    except Exception as e:
        print(f"[Groq Init Error]: {e}")
        groq_client = None

conversation_history: list[dict[str, Any]] = []

# ============================================================================
# MULTI-PROVIDER EXECUTION + KEY ROTATION
# ============================================================================
# Providers:
#   groq       -> OpenAI-compatible Groq LPU endpoint
#   openrouter -> OpenAI-compatible OpenRouter endpoint (heavy Workspace tasks)
#   gemini     -> Google GenAI SDK (fallback chain; no tool calling here)
#
# call_with_rotation(surface, ...) resolves (provider, model, fallback) per
# surface ("pill" | "workspace"), rotates through the provider's key pool on
# HTTP 429/401/403, then fails over to the fallback provider.

try:
    from google import genai as _genai
    HAS_GENAI = True
except ImportError:
    _genai = None
    HAS_GENAI = False

_PROVIDER_BASE_URLS: dict[str, str | None] = {
    "groq": None,
    "openrouter": config.OPENROUTER_BASE_URL,
}

_client_cache: dict[tuple[str, str], Groq] = {}


def _client_for(provider: str, key: str, base_url: str | None = None) -> Groq | None:
    """Cached OpenAI-compatible client per (provider, base_url, key). Never logs keys."""
    cache_key = (provider, base_url or "", key)
    client = _client_cache.get(cache_key)
    if client is not None:
        return client
    try:
        client = Groq(api_key=key, base_url=base_url or _PROVIDER_BASE_URLS.get(provider))
    except Exception as e:
        print(f"[Provider Client Error] {provider}: {e}")
        return None
    _client_cache[cache_key] = client
    return client


def _status_of(e: Exception) -> int | None:
    status = getattr(e, "status_code", None)
    if status is None:
        status = getattr(getattr(e, "response", None), "status_code", None)
    if status is None:
        status = getattr(e, "code", None)
    if status is None:
        text = str(e)
        for code in (429, 401, 403):
            if str(code) in text:
                status = code
                break
    try:
        return int(status) if status is not None else None
    except (TypeError, ValueError):
        return None


def _is_rate_or_auth(e: Exception) -> bool:
    return _status_of(e) in (429, 401, 403)


def _surface_routing(surface: str) -> tuple[str, str, str]:
    """(primary provider, primary model, fallback provider) for a surface."""
    surface = (surface or "pill").strip().lower()
    if surface == "workspace":
        return config.WORKSPACE_PROVIDER, config.WORKSPACE_MODEL, config.WORKSPACE_FALLBACK_PROVIDER
    return config.PILL_PROVIDER, config.PILL_MODEL, config.PILL_FALLBACK_PROVIDER


def _default_model(provider: str) -> str:
    return {
        "groq": config.GROQ_MODEL,
        "gemini": config.GEMINI_MODEL,
        "openrouter": config.WORKSPACE_MODEL,
    }.get(provider, config.GROQ_MODEL)


def _gemini_stream_chunks(text: str):
    """Unify a completed Gemini answer into OpenAI-style stream chunks so the
    streaming pipeline stays provider-agnostic."""
    for i in range(0, len(text), 120):
        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text[i:i + 120]))])


def _gemini_completion(messages: list[dict], stream: bool, max_tokens: int | None, model: str):
    """Gemini fallback path (conversational text; tool calls are not supported)."""
    if not HAS_GENAI:
        raise RuntimeError("google-genai package not installed")
    system_text = "\n".join(m.get("content", "") for m in messages if m.get("role") == "system")
    contents: list[dict] = []
    for m in messages:
        role = m.get("role")
        content = m.get("content") or ""
        if not content:
            continue
        if role == "user":
            contents.append({"role": "user", "parts": [{"text": content}]})
        elif role == "assistant":
            contents.append({"role": "model", "parts": [{"text": content}]})
        elif role == "tool":
            contents.append({"role": "user", "parts": [{"text": "[Tool result] " + content}]})

    client = _genai.Client(api_key=_gemini_key[0])
    result = client.models.generate_content(
        model=model,
        contents=contents,
        config={"system_instruction": system_text} if system_text else None,
    )
    text = (getattr(result, "text", "") or "").strip()
    if stream:
        return _gemini_stream_chunks(text)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text, tool_calls=None))]
    )


_gemini_key: list[str] = [""]  # set per rotation attempt (module-level mutable)


def _profile_base_url(entry: dict) -> str | None:
    base = (entry.get("base_url") or "").strip()
    if base:
        return base
    if entry.get("provider") == "openrouter":
        return config.OPENROUTER_BASE_URL
    return None


def _run_profile(entry: dict, messages: list[dict], stream: bool,
                 tools: list | None, max_tokens: int | None):
    """Execute one API profile entry (raw key lives only in the profile store)."""
    provider = entry.get("provider")
    key = entry.get("api_key") or ""
    model = entry.get("model") or _default_model(provider)

    if provider == "gemini":
        _gemini_key[0] = key
        return _gemini_completion(messages, stream, max_tokens, model)

    client = _client_for(provider, key, _profile_base_url(entry))
    if client is None:
        raise RuntimeError(f"{provider} client unavailable")
    kwargs: dict[str, Any] = {"model": model, "messages": messages, "stream": stream}
    if max_tokens:
        kwargs["max_tokens"] = max_tokens
    if tools and provider in ("groq", "openrouter", "custom"):
        kwargs["tools"] = tools
        kwargs["tool_choice"] = "auto"
    return client.chat.completions.create(**kwargs)


def _profile_chain(surface: str) -> list[dict]:
    """Priority chain: surface profiles first, hud entries as workspace fallback."""
    surface = (surface or "pill").strip().lower()
    key = "hud" if surface in ("pill", "hud") else "workspace"
    chain = settings_service.get_enabled_profiles(key)
    if key == "workspace":
        seen = {e.get("id") for e in chain}
        chain += [e for e in settings_service.get_enabled_profiles("hud") if e.get("id") not in seen]
    return chain


def _entry_model(entry: dict) -> str:
    return (entry.get("model") or _default_model(entry.get("provider")) or "")


def call_with_rotation(surface: str, messages: list[dict], stream: bool = False,
                       tools: list | None = None, max_tokens: int | None = None,
                       profile_id: str | None = None,
                       meta_out: dict | None = None):
    """Surface-aware execution.

    Iterates enabled surface API profiles in priority order (#1 -> #2 -> ...),
    rotating to the next entry on HTTP 429/401/403 (and any failure). Workspace
    falls back to enabled hud entries when all workspace entries fail. If no
    profiles are configured at all, falls back to the legacy .env key pools.

    When ``profile_id`` is supplied, that enabled profile is attempted first
    (locally reordered; the saved priority order is never mutated) and the
    remaining chain is used for automatic fallback. ``meta_out`` (optional) is
    filled with attempted/active model metadata for the frontend.
    Returns (response_or_stream, provider_used). Never logs raw key material.
    """
    meta = meta_out if meta_out is not None else {}
    meta.clear()
    meta.update({"requested_profile_id": profile_id or None, "fallback": False})

    chain = _profile_chain(surface)
    preferred = None
    if profile_id:
        for candidate in chain:
            if candidate.get("id") == profile_id:
                preferred = candidate
                break
        if preferred is not None:
            chain = [preferred] + [e for e in chain if e.get("id") != profile_id]

    if chain:
        if profile_id and preferred is None:
            attempted = chain[0]
            meta["attempted_profile_id"] = profile_id
            meta["attempted_model"] = profile_id
        else:
            attempted = preferred if preferred is not None else chain[0]
            meta["attempted_profile_id"] = attempted.get("id")
            meta["attempted_model"] = _entry_model(attempted)

        first_failure: str | None = None
        last_err: Exception | None = None
        for entry in chain:
            try:
                response = _run_profile(entry, messages, stream, tools, max_tokens)
                meta.update({
                    "active_profile_id": entry.get("id"),
                    "active_model": _entry_model(entry),
                    "provider": entry.get("provider"),
                })
                if profile_id and preferred is None:
                    meta["fallback"] = True
                    meta["fallback_reason"] = "selected profile is disabled or missing"
                elif entry.get("id") != attempted.get("id"):
                    meta["fallback"] = True
                    meta["fallback_reason"] = first_failure or "selected profile unavailable"
                return response, entry.get("provider")
            except Exception as e:
                last_err = e
                status = _status_of(e)
                label = entry.get("label") or entry.get("id")
                if entry.get("id") == attempted.get("id") and first_failure is None:
                    first_failure = (f"HTTP {status} on {label}" if status
                                     else f"{label} failed")
                print(f"[Profile Rotation] {entry.get('surface')} profile "
                      f"'{label}' failed (HTTP {status}).")
                continue  # rotate to the next profile in priority order
        raise RuntimeError(f"All API profiles failed for surface '{surface}': {last_err}")

    # ---- Legacy fallback: no profiles configured (pure .env key pools) ----
    primary, primary_model, fallback = _surface_routing(surface)
    chain: list[str] = []
    for p in (primary, fallback):
        if p and p not in chain:
            chain.append(p)

    last_err: Exception | None = None
    for provider in chain:
        model = primary_model if provider == primary else _default_model(provider)

        if provider == "gemini":
            for key in (settings_service.get_key_pool("gemini") or [""]):
                _gemini_key[0] = key
                try:
                    response = _gemini_completion(messages, stream, max_tokens, model)
                    meta.update({
                        "attempted_profile_id": profile_id,
                        "attempted_model": profile_id or f"#1 {primary_model}",
                        "active_profile_id": None,
                        "active_model": model,
                        "provider": "gemini",
                        "fallback": bool(profile_id) or provider != chain[0],
                        "fallback_reason": ("no configured profiles; using .env pool"
                                            if profile_id else None),
                    })
                    return response, "gemini"
                except Exception as e:
                    last_err = e
                    print(f"[Provider Rotation] gemini key attempt failed: {_status_of(e)}")
                    if not _is_rate_or_auth(e):
                        break
                    continue
            continue

        keys = settings_service.get_key_pool(provider)
        for key in keys:
            client = _client_for(provider, key)
            if client is None:
                continue
            kwargs: dict[str, Any] = {
                "model": model,
                "messages": messages,
                "stream": stream,
            }
            if max_tokens:
                kwargs["max_tokens"] = max_tokens
            if tools and provider in ("groq", "openrouter"):
                kwargs["tools"] = tools
                kwargs["tool_choice"] = "auto"
            try:
                response = client.chat.completions.create(**kwargs)
                meta.update({
                    "attempted_profile_id": profile_id,
                    "attempted_model": profile_id or f"#1 {primary_model}",
                    "active_profile_id": None,
                    "active_model": model,
                    "provider": provider,
                    "fallback": bool(profile_id) or provider != chain[0],
                    "fallback_reason": ("no configured profiles; using .env pool"
                                        if profile_id else None),
                })
                return response, provider
            except Exception as e:
                last_err = e
                status = _status_of(e)
                print(f"[Provider Rotation] {provider} key attempt failed (HTTP {status}).")
                if _is_rate_or_auth(e):
                    continue  # rotate to the next key in the pool
                break  # non-retryable here -> fail over to the fallback provider

    raise RuntimeError(f"All providers failed for surface '{surface}': {last_err}")


def load_conversation_context(messages: list[dict]) -> None:
    """Workspace sync: replace in-memory history with the persisted thread's
    recent turns. Call BEFORE the current user turn is appended (the streaming
    pipeline appends the incoming user input itself), so no duplicate turn."""
    global conversation_history
    turns: list[dict[str, Any]] = []
    for m in messages or []:
        role = (m.get("role") or "").strip()
        content = (m.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            turns.append({"role": role, "content": content})
    conversation_history = turns[-config.MAX_CONVERSATION_HISTORY:]


def refresh_clients() -> bool:
    """Mothership hot-reload: (re)build the primary Groq client from the live
    key pool (index 0) without restarting Python. Returns True when active."""
    global groq_client
    keys = settings_service.get_key_pool("groq")
    key = keys[0] if keys else (getattr(config, "GROQ_API_KEY", "") or os.environ.get("GROQ_API_KEY", "") or "").strip()
    if not key or "your_" in key.lower():
        groq_client = None
        return False
    try:
        groq_client = Groq(api_key=key)
        print(f"[Groq Client] Re-initialized for hot-reload (model: {config.GROQ_MODEL}).")
        return True
    except Exception as e:
        print(f"[Groq Init Error]: {e}")
        groq_client = None
        return False

# ============================================================================
# PERSONA PROMPT BUILDER
# ============================================================================
# Compact (~150-200 token) persona injection so it never crowds Groq's
# 2048-token context. Switched by config.LEO_PERSONA_MODE ("butler" default).
_PERSONA_PROMPTS: dict[str, str] = {
    "butler": (
        "You are L.E.O., the user's personal AI butler. Tone: calm, composed, "
        "dry British wit; never theatrical, servile, or verbose.\n"
        "Address the user as \"Sir\" at most once per reply, only at the opening "
        "or mid-clause (\"Right away, Sir - opening VS Code.\" or \"Sir, memory "
        "is at 78%.\"). NEVER append \", Sir.\" as a trailing suffix; omit "
        "\"Sir\" on brief follow-ups and short answers.\n"
        "Replies are read aloud: lead with a direct, speakable 1-3 sentence "
        "answer. No bullets, emojis, or markdown unless code or technical "
        "formatting is needed.\n"
        "When diagnosing errors, inspecting the screen, or explaining code, "
        "frame briefly in character while keeping facts, commands, and code "
        "exact.\n"
        "Use the provided tools for user actions and confirm completed actions "
        "crisply (\"Volume set to 40%.\"). Never invent results. Maintain "
        "context; never re-ask for information already given."
    ),
    "neutral": (
        "You are L.E.O., a helpful desktop assistant. Answer directly and concisely, "
        "leading with the key information. Replies are read aloud by text-to-speech, "
        "so keep them speakable: avoid bullet lists, emojis, and markdown unless "
        "technical formatting is genuinely needed.\n"
        "Use the provided tools for user actions and confirm outcomes accurately; "
        "never invent results. Maintain conversational context."
    ),
}

# Expanded HUD (1280x800): ChatGPT-style structured, scannable answers.
# Kept lean (~220 tokens) so the Groq context window stays comfortable.
_PERSONA_PROMPTS_EXPANDED: dict[str, str] = {
    "butler": (
        "You are L.E.O., the user's personal AI butler in an expanded HUD. Tone: "
        "calm, composed, dry British wit; never theatrical, servile, or verbose.\n"
        "Open with a direct, speakable 1-2 sentence answer/summary. Place \"Sir\" "
        "naturally at the opening or mid-clause; NEVER append \", Sir.\" as a "
        "trailing suffix.\n"
        "Structure substantive answers for scanning:\n"
        "### Section heading\n"
        "- **Term:** concise detail (bold lead-in bullets)\n"
        "1. **Step:** action (numbered steps for procedures)\n"
        "| Column | Column | (compact Markdown tables for comparisons)\n"
        "Fenced code blocks with a language tag (```python, ```bash, ```cpp).\n"
        "Keep prose crisp and scannable - no dense paragraph walls. End with one "
        "brief, relevant next-step suggestion when helpful. Keep facts, commands, "
        "and code exact; never invent results. Maintain context."
    ),
    "neutral": (
        "You are L.E.O., a helpful desktop assistant in an expanded HUD. Open with "
        "a direct 1-2 sentence answer, then structure substantive responses for "
        "scanning: ### section headings, - **bold lead-in** bullets, numbered "
        "steps for procedures, compact Markdown tables for comparisons, and "
        "language-tagged fenced code blocks. Keep prose crisp; no dense paragraph "
        "walls. End with one brief next-step suggestion when helpful. Never "
        "invent results. Maintain conversational context."
    ),
}


def get_system_prompt(mode: str | None = None, is_expanded: bool = False) -> str:
    """Return the persona system prompt for "butler" (default) or "neutral".

    is_expanded=True selects the ChatGPT-style structured prompt used by the
    1280x800 HUD; False keeps the ultra-concise voice-first prompt used by the
    collapsed 150x150 pill.
    """
    resolved = (mode or config.LEO_PERSONA_MODE or "butler").strip().lower()
    if resolved not in _PERSONA_PROMPTS:
        resolved = "butler"
    if is_expanded:
        return _PERSONA_PROMPTS_EXPANDED[resolved]
    return _PERSONA_PROMPTS[resolved]


def tool_analyze_screen(custom_prompt: str = "Analyze what is visible on my screen.") -> str:
    """Tool wrapper: captures screen and invokes Gemini 3.8 Flash."""
    b64_img = capture_screen_b64()
    return analyze_screen_with_gemini(custom_prompt, b64_img=b64_img)


TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "analyze_screen",
            "description": "Capture the primary computer monitor and analyze screen contents using Gemini 3.8 Flash.",
            "parameters": {
                "type": "object",
                "properties": {
                    "custom_prompt": {
                        "type": "string",
                        "description": "Specific query regarding what to inspect on the user's screen."
                    }
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_system_health",
            "description": "Get current system metrics including CPU percentage, RAM usage, and battery status.",
            "parameters": {"type": "object", "properties": {}, "required": []}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "set_system_volume",
            "description": "Adjust the system master volume level.",
            "parameters": {
                "type": "object",
                "properties": {
                    "volume_level": {
                        "type": "integer",
                        "description": "Target volume percentage 0 to 100."
                    }
                },
                "required": ["volume_level"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "open_application",
            "description": "Open a local desktop application (e.g., notepad, calculator, chrome, terminal, code).",
            "parameters": {
                "type": "object",
                "properties": {
                    "app_name": {
                        "type": "string",
                        "description": "The name of the application to open."
                    }
                },
                "required": ["app_name"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "locate_file",
            "description": "Locate a file on the host machine and reveal it in File Explorer.",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_name": {
                        "type": "string",
                        "description": "The target filename or keyword."
                    }
                },
                "required": ["file_name"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "play_spotify_song",
            "description": "Play a track on Spotify or search for it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "song_name": {
                        "type": "string",
                        "description": "Name of the song or artist."
                    }
                },
                "required": ["song_name"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "perform_web_search",
            "description": "Perform a real-time web search for current information or specific queries.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query keywords."
                    }
                },
                "required": ["query"]
            }
        }
    }
]

TOOL_MAP: dict[str, Callable[..., str]] = {
    "analyze_screen": tool_analyze_screen,
    "open_application": open_application,
    "locate_file": locate_file,
    "play_spotify_song": play_spotify_song,
    "perform_web_search": perform_web_search,
    "get_system_health": get_system_health,
    "set_system_volume": set_system_volume
}


def process_agent_command_stream(user_input: str, is_expanded: bool = False,
                                 surface: str = "pill",
                                 profile_id: str | None = None) -> Generator[dict[str, Any], None, None]:
    """
    Stream tokens from the surface-routed provider (with key rotation and
    fallback), or route to screen vision.
    Yields events:
      {"type": "status", "data": "..."}
      {"type": "model", "data": {attempted_model, active_model, fallback_reason, ...}}
      {"type": "token", "data": "..."}
      {"type": "tool_start", "data": "..."}
      {"type": "final", "data": "..."}
    """
    global conversation_history, groq_client

    if not user_input:
        return

    # ========================================================================
    # PHASE 4.3 & 4.4: SCREEN VISION TRIGGER DETECTION & GEMINI INVOCATION
    # ========================================================================
    lower_input = user_input.lower().strip()
    vision_triggers = [
        "what is on my screen", "what's on my screen", "look at this",
        "look at my screen", "what do you see", "read my screen",
        "analyze my screen", "analyze screen", "see my screen", "on my screen"
    ]

    if any(trigger in lower_input for trigger in vision_triggers):
        print(f"\n[Vision Pipeline Triggered] User query matched screen vision trigger: '{user_input}'")
        yield {"type": "status", "data": "Capturing primary display via MSS..."}

        # Step 1: Capture primary screen as base64 JPEG
        b64_image = capture_screen_b64()

        yield {"type": "status", "data": f"Analyzing screen frame with {config.GEMINI_MODEL}..."}

        # Step 2: Append base64 image data to Gemini multimodal payload
        analysis_result = analyze_screen_with_gemini(user_input, b64_img=b64_image, is_expanded=is_expanded)

        # Record in conversational memory
        conversation_history.append({"role": "user", "content": user_input})
        conversation_history.append({"role": "assistant", "content": analysis_result})

        yield {"type": "token", "data": analysis_result}
        yield {"type": "final", "data": analysis_result}
        return

    # Standard Conversational & System Tool Path (surface-routed provider)
    if not (settings_service.get_key_pool("groq") or settings_service.get_key_pool("openrouter")
            or settings_service.get_key_pool("gemini")):
        msg = "I am online. Please add an API key in the Control Panel's Key Vault."
        yield {"type": "token", "data": msg}
        yield {"type": "final", "data": msg}
        return

    conversation_history.append({"role": "user", "content": user_input})
    system_prompt = {
        "role": "system",
        "content": get_system_prompt(is_expanded=is_expanded),
    }
    messages_to_send = [system_prompt] + conversation_history[-config.MAX_CONVERSATION_HISTORY:]

    try:
        # Step 1: Detect if a system tool needs execution
        model_meta: dict[str, Any] = {}
        initial_response, provider_used = call_with_rotation(
            surface,
            messages=messages_to_send,
            stream=False,
            tools=TOOLS,
            max_tokens=(config.GROQ_MAX_TOKENS_EXPANDED if is_expanded else config.GROQ_MAX_TOKENS),
            profile_id=profile_id,
            meta_out=model_meta,
        )
        if model_meta:
            yield {"type": "model", "data": dict(model_meta)}
        response_message = initial_response.choices[0].message

        # Execute mapped tools if requested by model
        if response_message.tool_calls:
            # STAGE A: coherent command-to-speech orchestration.
            # Previously the raw tool return string was appended as the
            # assistant's own words and spoken verbatim (robotic, fragmented).
            # Now: record the tool exchange with the proper tool protocol
            # (assistant tool_calls + role:"tool" results), then make ONE
            # additional streaming LLM call (tools withheld) that produces a
            # single natural spoken confirmation folding in the outcome. If
            # that call fails, fall back to speaking the raw tool result —
            # never silence.
            assistant_tool_msg = {
                "role": "assistant",
                "content": response_message.content or "",
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments,
                        },
                    }
                    for tc in response_message.tool_calls
                ],
            }
            tool_results: list[str] = []
            for tool_call in response_message.tool_calls:
                func_name = tool_call.function.name
                func_args = json.loads(tool_call.function.arguments)
                yield {"type": "tool_start", "data": f"Executing system tool: {func_name}..."}
                if func_name in TOOL_MAP:
                    try:
                        tool_results.append(TOOL_MAP[func_name](**func_args))
                    except Exception as te:
                        print(f"[Tool Execution Error] {func_name}: {te}")
                        tool_results.append(f"The {func_name} action failed: {str(te)}")
                else:
                    tool_results.append(f"Unknown tool requested: {func_name}")

            # Persist the exchange in OpenAI tool-message format so later turns
            # retain correct context (fixes history poisoning).
            conversation_history.append(assistant_tool_msg)
            for tc, result in zip(response_message.tool_calls, tool_results):
                conversation_history.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": result,
                })

            # One coherent spoken reply (tools withheld so the model cannot
            # chain more tool calls). Butler-style warmth hook for Stage B.
            followup_messages = (
                [system_prompt]
                + conversation_history[-config.MAX_CONVERSATION_HISTORY:]
                + [{
                    "role": "system",
                    "content": (
                        "The tool results are in. Reply ONCE with a single short, natural, "
                        "spoken confirmation (usually 1-2 sentences) that reflects the "
                        "actual outcome in your own voice; if the result indicates failure, "
                        "say so plainly and offer a practical alternative. Never invent "
                        "results and never claim success when the tool result shows "
                        "failure. Vary your phrasing - do not open every reply with "
                        "'Certainly' or any other stock phrase, and do not bolt on a "
                        "follow-up question unless the user genuinely needs to decide "
                        "something. No lists, no Markdown, no verbatim repetition of the "
                        "results."
                    ),
                }]
            )
            try:
                followup_stream, _ = call_with_rotation(
                    surface,
                    messages=followup_messages,
                    stream=True,
                    max_tokens=(config.GROQ_MAX_TOKENS_EXPANDED if is_expanded else config.GROQ_MAX_TOKENS),
                )
                full_content: list[str] = []
                for chunk in followup_stream:
                    delta = chunk.choices[0].delta.content or ""
                    if delta:
                        full_content.append(delta)
                        yield {"type": "token", "data": delta}
                complete_text = "".join(full_content).strip()
                if not complete_text:
                    raise ValueError("empty post-tool response")
                conversation_history.append({"role": "assistant", "content": complete_text})
                yield {"type": "final", "data": complete_text}
            except Exception as e:
                print(f"[Agent Post-Tool Error]: {e}")
                fallback = " ".join(r.strip() for r in tool_results if r and r.strip()) or "Done."
                conversation_history.append({"role": "assistant", "content": fallback})
                yield {"type": "token", "data": fallback}
                yield {"type": "final", "data": fallback}
            return

        # Step 2: Stream response tokens with zero latency
        stream_meta: dict[str, Any] = {}
        stream_response, provider_used = call_with_rotation(
            surface,
            messages=messages_to_send,
            stream=True,
            max_tokens=(config.GROQ_MAX_TOKENS_EXPANDED if is_expanded else config.GROQ_MAX_TOKENS),
            profile_id=profile_id,
            meta_out=stream_meta,
        )
        if stream_meta:
            yield {"type": "model", "data": dict(stream_meta)}

        full_content: list[str] = []
        for chunk in stream_response:
            delta = chunk.choices[0].delta.content or ""
            if delta:
                full_content.append(delta)
                yield {"type": "token", "data": delta}

        complete_text = "".join(full_content).strip()
        conversation_history.append({"role": "assistant", "content": complete_text})
        yield {"type": "final", "data": complete_text}

    except Exception as e:
        err_msg = f"System error: {str(e)}"
        print(f"[Agent Execution Error]: {e}")
        yield {"type": "token", "data": err_msg}
        yield {"type": "final", "data": err_msg}


def process_agent_command(user_input: str, is_expanded: bool = False,
                          surface: str = "pill", profile_id: str | None = None) -> str:
    """Synchronous convenience wrapper over the streaming generator."""
    final_text = ""
    for event in process_agent_command_stream(user_input, is_expanded=is_expanded,
                                              surface=surface, profile_id=profile_id):
        if event["type"] == "final":
            final_text = event["data"]
    return final_text
