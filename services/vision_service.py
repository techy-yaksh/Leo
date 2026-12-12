"""
==============================================================================
PHASE 4: SCREEN VISION PIPELINE (MSS + GEMINI MULTIMODAL)
==============================================================================
Captures the primary monitor using the `mss` library, converts raw pixels to a
PIL Image, downscales, and encodes to a base64 JPEG string.
Integrates natively with Gemini 3.8 Flash (gemini-3.8-flash) for multimodal analysis.
"""

import io
import os
import time
import base64
from typing import Optional
from PIL import Image

import config

# Try importing mss first, fallback to PIL.ImageGrab if unavailable
try:
    import mss
    HAS_MSS = True
except ImportError:
    HAS_MSS = False

from PIL import ImageGrab

# Try importing google.genai
try:
    from google import genai
    HAS_GENAI = True
except ImportError:
    HAS_GENAI = False


def refresh_clients() -> bool:
    """Mothership hot-reload hook. The Gemini client is constructed per
    request from config.GEMINI_API_KEY (no long-lived cache), so a config
    refresh is inherently immediate; this validates the current key state.
    Returns True when a Gemini key is configured."""
    key = (getattr(config, "GEMINI_API_KEY", "") or os.environ.get("GEMINI_API_KEY", "") or "").strip()
    if key:
        print("[Vision Pipeline] Gemini key hot-reload confirmed (client built per request).")
        return True
    print("[Vision Pipeline] No GEMINI_API_KEY set; Groq Vision fallback will be used.")
    return False


# ============================================================================
# PHASE 4.1 & 4.2: STANDALONE SCREEN CAPTURE FUNCTION (MSS -> PIL -> BASE64)
# ============================================================================
def capture_screen_b64(max_width: int = 1600, max_height: int = 1000) -> str:
    """
    Silently captures the primary display using the `mss` library,
    converts the raw BGRA pixel buffer into a PIL RGB Image,
    downscales if needed to preserve network bandwidth/tokens,
    and returns an encoded base64 JPEG string.
    """
    img: Optional[Image.Image] = None

    # Step 1: Attempt silent capture via mss
    if HAS_MSS:
        try:
            with mss.mss() as sct:
                # Primary monitor is sct.monitors[1] on multi-monitor setups, or [0] as fallback
                primary = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                sct_img = sct.grab(primary)
                # Convert raw pixels directly to PIL Image
                img = Image.frombytes("RGB", sct_img.size, sct_img.bgra, "raw", "BGRX")
                print(f"[Vision Capture] Primary screen grabbed via MSS ({img.width}x{img.height}).")
        except Exception as e:
            print(f"[Vision Capture Warning - MSS]: {e}. Attempting PIL ImageGrab fallback...")

    # Step 2: Fallback to PIL ImageGrab if MSS was unavailable or blocked
    if img is None:
        try:
            img = ImageGrab.grab()
            print(f"[Vision Capture] Screen grabbed via PIL ImageGrab ({img.width}x{img.height}).")
        except Exception as e2:
            print(f"[Vision Capture Critical Error]: Failed to grab screen with ImageGrab: {e2}")
            return ""

    # Step 3: Downscale if image exceeds max dimensions (preserves aspect ratio)
    if img.width > max_width or img.height > max_height:
        img.thumbnail((max_width, max_height), Image.Resampling.LANCZOS)

    # Step 4: Encode to JPEG in-memory and convert to base64 string
    buffer = io.BytesIO()
    img.save(buffer, format="JPEG", quality=85, optimize=True)
    jpeg_bytes = buffer.getvalue()
    b64_string = base64.b64encode(jpeg_bytes).decode("utf-8")

    print(f"[Vision Capture] Successfully encoded image to base64 ({len(b64_string) // 1024} KB).")
    return b64_string


# ============================================================================
# PHASE 4.3 & 4.4: GEMINI 3.8 FLASH MULTIMODAL INTEGRATION
# ============================================================================
# Vision persona framing (kept out of agent_service to avoid a circular
# import: agent_service imports vision_service). Respects
# config.LEO_PERSONA_MODE so screen analysis matches L.E.O.'s voice while
# leaving visual accuracy untouched.
_VISION_BUTLER_PREFIX = (
    "You are L.E.O., the user's AI butler. Answer the user's question about the "
    "screen in character: address the user as \"Sir\" sparingly, only at the "
    "opening or mid-clause - never as a trailing \", Sir.\" suffix. Calm dry "
    "wit, 1-3 speakable sentences, no markdown or emoji. Report every fact, "
    "name, number and technical detail exactly as seen - accuracy is never "
    "sacrificed for style.\n\n"
)
_VISION_NEUTRAL_PREFIX = (
    "Answer the user's question about the screen accurately and concisely in "
    "plain prose, without markdown or emoji.\n\n"
)
# Expanded HUD: structured Markdown is welcome after the opening summary.
_VISION_BUTLER_EXPANDED_PREFIX = (
    "You are L.E.O., the user's AI butler in an expanded HUD. Answer the user's "
    "question about the screen in character: open with a direct 1-2 sentence "
    "summary, addressing the user as \"Sir\" naturally at the opening or "
    "mid-clause - never as a trailing \", Sir.\" suffix. Then structure the "
    "details for scanning with ### headings, - **bold lead-in** bullets, "
    "numbered steps, compact tables, and language-tagged code blocks when "
    "relevant. Calm dry wit; keep prose crisp. Report every fact, name, number "
    "and technical detail exactly as seen - accuracy is never sacrificed for "
    "style.\n\n"
)
_VISION_NEUTRAL_EXPANDED_PREFIX = (
    "Answer the user's question about the screen accurately: open with a 1-2 "
    "sentence summary, then structure details with ### headings, - **bold "
    "lead-in** bullets, numbered steps, compact tables, and language-tagged "
    "code blocks when relevant. No emoji.\n\n"
)


def _vision_persona_prefix(is_expanded: bool = False) -> str:
    neutral = (config.LEO_PERSONA_MODE or "butler").strip().lower() == "neutral"
    if is_expanded:
        return _VISION_NEUTRAL_EXPANDED_PREFIX if neutral else _VISION_BUTLER_EXPANDED_PREFIX
    return _VISION_NEUTRAL_PREFIX if neutral else _VISION_BUTLER_PREFIX


def _vision_via_gemini(key: str, model: str, framed_prompt: str, b64_data: str) -> str:
    """Gemini multimodal analysis with a specific pool key."""
    if not HAS_GENAI:
        raise RuntimeError("google-genai package not installed")
    client = genai.Client(api_key=key)
    try:
        interaction = client.interactions.create(
            model=model,
            input=[
                {"type": "text", "text": framed_prompt},
                {"type": "image", "data": b64_data, "mime_type": "image/jpeg"}
            ]
        )
        return (interaction.output_text or "").strip()
    except Exception as e:
        # Interactions API not available on this model/key: generate_content fallback.
        response = client.models.generate_content(
            model=model,
            contents=[
                framed_prompt,
                {"mime_type": "image/jpeg", "data": base64.b64decode(b64_data)}
            ]
        )
        return (response.text or "").strip()


def _vision_via_openai_compat(provider: str, key: str, model: str,
                              framed_prompt: str, b64_data: str,
                              base_url: str | None = None) -> str:
    """Vision via an OpenAI-compatible endpoint (groq / openrouter / custom)."""
    from services.agent_service import _client_for
    base = {"groq": "meta-llama/llama-4-scout-17b-16e-instruct",
            "openrouter": "google/gemini-2.5-flash"}.get(provider, model)
    model_id = model if provider in ("openrouter", "custom") else base
    client = _client_for(provider, key, base_url)
    if client is None:
        raise RuntimeError(f"{provider} client unavailable")
    chat_completion = client.chat.completions.create(
        model=model_id,
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": framed_prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_data}"}}
                ]
            }
        ],
        max_tokens=1000
    )
    return (chat_completion.choices[0].message.content or "").strip()


def _analyze_with_routing(framed_prompt: str, b64_data: str) -> str:
    """Route vision through enabled vision profiles first, then multimodal-
    capable workspace/hud entries, then the legacy provider chain."""
    from services import settings_service
    from services.agent_service import _is_rate_or_auth

    chain = settings_service.get_enabled_profiles("vision")
    seen = {e.get("id") for e in chain}
    for surface in ("workspace", "hud"):
        for entry in settings_service.get_enabled_profiles(surface):
            if entry.get("id") not in seen:
                seen.add(entry.get("id"))
                chain.append(entry)

    last_err: Exception | None = None
    if chain:
        for entry in chain:
            provider = entry.get("provider")
            key = entry.get("api_key") or ""
            model = entry.get("model") or ""
            try:
                if provider == "gemini":
                    return _vision_via_gemini(key, model or config.GEMINI_MODEL,
                                              framed_prompt, b64_data)
                return _vision_via_openai_compat(provider, key, model, framed_prompt,
                                                 b64_data, entry.get("base_url") or None)
            except Exception as e:
                last_err = e
                print(f"[Vision Rotation] {entry.get('surface')} profile "
                      f"'{entry.get('label') or entry.get('id')}' failed: {e}")
                if _is_rate_or_auth(e):
                    continue
                continue
        raise RuntimeError(f"All vision API profiles failed: {last_err}")

    # Legacy fallback: no profiles configured.
    providers: list[str] = []
    for p in (config.VISION_PROVIDER, "gemini", "openrouter", "groq"):
        if p and p not in providers:
            providers.append(p)

    for provider in providers:
        model = config.VISION_MODEL if provider == config.VISION_PROVIDER else (
            config.GEMINI_MODEL if provider == "gemini" else ""
        )
        for key in (settings_service.get_key_pool(provider) or [""]):
            try:
                if provider == "gemini":
                    return _vision_via_gemini(key, model or "gemini-3.8-flash", framed_prompt, b64_data)
                if provider in ("groq", "openrouter"):
                    return _vision_via_openai_compat(provider, key, model, framed_prompt, b64_data)
            except Exception as e:
                last_err = e
                print(f"[Vision Rotation] {provider} attempt failed: {e}")
                if _is_rate_or_auth(e):
                    continue  # rotate to the next key
                break  # try the next provider
    raise RuntimeError(f"All vision providers failed: {last_err}")


def analyze_screen_with_gemini(prompt: str, b64_img: Optional[str] = None,
                               is_expanded: bool = False) -> str:
    """
    Sends the user prompt and the base64 screen image through the configured
    vision surface (VISION_PROVIDER + VISION_MODEL with key rotation and
    provider fallback). The prompt is framed by the active persona
    (config.LEO_PERSONA_MODE) without altering the visual payload or accuracy.
    """
    start_time = time.time()
    b64_data = b64_img or capture_screen_b64()
    framed_prompt = _vision_persona_prefix(is_expanded=is_expanded) + prompt

    if not b64_data:
        return (
            "Screen capture failed: unable to access desktop graphics context. "
            "Please ensure your screen is unlocked and permissions are granted."
        )

    try:
        print(f"[Vision Pipeline] Invoking {config.VISION_PROVIDER}:{config.VISION_MODEL} "
              f"with multimodal image payload...")
        analysis = _analyze_with_routing(framed_prompt, b64_data)
        print(f"[Vision Pipeline] Analysis completed in {time.time() - start_time:.2f}s.")
        return analysis
    except Exception as e:
        print(f"[Vision Error]: {e}")
        return f"Error analyzing screen: {str(e)}"
