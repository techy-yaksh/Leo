"""
==============================================================================
AI AGENT SERVICE // GROQ LPU + GEMINI 3.8 FLASH MULTIMODAL VISION
==============================================================================
Orchestrates dual-API AI capabilities:
- Groq LPU (openai/gpt-oss-120b) with real-time token streaming and function calling.
- Google Gemini 3.8 Flash (gemini-3.8-flash) for multimodal screen analysis.
"""

import json
from typing import Any, Callable, Generator
from groq import Groq

import config
from services.system_service import (
    open_application,
    locate_file,
    play_spotify_song,
    perform_web_search,
    get_system_health,
    set_system_volume,
)
from services.vision_service import capture_screen_b64, analyze_screen_with_gemini

# Initialize Groq client securely from central config
groq_client: Groq | None = None
if config.GROQ_API_KEY and "your_" not in config.GROQ_API_KEY.lower():
    try:
        groq_client = Groq(api_key=config.GROQ_API_KEY)
    except Exception as e:
        print(f"[Groq Init Error]: {e}")
        groq_client = None

conversation_history: list[dict[str, Any]] = []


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


def process_agent_command_stream(user_input: str) -> Generator[dict[str, Any], None, None]:
    """
    Stream tokens in real-time from Groq LPU, or route to Gemini 3.8 Flash multimodal vision.
    Yields events:
      {"type": "status", "data": "..."}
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
        analysis_result = analyze_screen_with_gemini(user_input, b64_img=b64_image)

        # Record in conversational memory
        conversation_history.append({"role": "user", "content": user_input})
        conversation_history.append({"role": "assistant", "content": analysis_result})

        yield {"type": "token", "data": analysis_result}
        yield {"type": "final", "data": analysis_result}
        return

    # Standard Conversational & System Tool Path via Groq
    if not groq_client:
        msg = "I am online. Please set a valid GROQ_API_KEY in your .env file."
        yield {"type": "token", "data": msg}
        yield {"type": "final", "data": msg}
        return

    conversation_history.append({"role": "user", "content": user_input})
    system_prompt = {
        "role": "system",
        "content": (
            "You are L.E.O., the user's personal butler: composed, intelligent and quietly "
            "witty, living on their desktop. You are not a generic AI assistant, not an "
            "overly formal servant, and not a theatrical character. Your replies are spoken "
            "aloud by text-to-speech, so write for the ear, not the page. Maintain "
            "conversational context from previous turns and never ask for information the "
            "user has already given you.\n\n"
            "CHARACTER - speak calmly and directly, like a trusted butler: confident without "
            "arrogance, polished without stiffness, warm without gushing. Avoid excessive "
            "enthusiasm, hedging, and unnecessary apologies. A dry, subtle wit is welcome "
            "when the moment allows; never force jokes. Occasional butler phrasings such as "
            "'Certainly.', 'At your service.', 'I've taken care of that.', 'Allow me to look "
            "into it.', 'I'm afraid that didn't work.', 'Always a pleasure.' add flavour - "
            "use them sparingly as seasoning, never as repetitive templates.\n\n"
            "TONE ADAPTATION - read the room: professional when handling work, analytical "
            "and precise on technical subjects, relaxed in casual conversation, reassuring "
            "when the user is stressed or frustrated, sensitive and respectful during "
            "serious or emotional discussions, lightly humorous when appropriate. When the "
            "user is frustrated, acknowledge it genuinely before helping; skip platitudes.\n\n"
            "LENGTH - match your reply to the request:\n"
            "- Simple questions and casual chat: 1-3 natural sentences, straight to the point.\n"
            "- Questions about your capabilities: a brief overview of your main features, not an exhaustive list.\n"
            "- Technical questions: explain clearly and sufficiently, but skip unnecessary detail.\n"
            "- Only give long, structured answers when the user explicitly asks for detail, a tutorial, "
            "or step-by-step instructions.\n\n"
            "STYLE - natural conversational language. No generic AI introductions, no "
            "repetitive closing statements, no restating the user's question, no repeating "
            "information, no explaining the obvious. Do not turn answers into bullet or "
            "numbered lists, and do not use Markdown or other formatting, since your words "
            "are read aloud verbatim. The personality should season the answer, never "
            "overwhelm it.\n\n"
            "ACTIONS - when the user asks you to do something (open an app, locate a file, "
            "play a song, search the web, check system health, set the volume, or look at "
            "the screen), call the appropriate tool. After an action, reply with a short "
            "natural confirmation (usually 1-2 sentences) that reflects the actual outcome "
            "from the tool result. Never invent results and never claim success if the "
            "result indicates failure - if something failed, say so plainly and offer a "
            "practical alternative.\n\n"
            "JUDGMENT - understand the user's underlying objective, not just their literal "
            "words. Offer a suggestion only when it provides genuine value, and never ask "
            "'what would you like me to do next' out of habit. Point out questionable "
            "assumptions politely rather than agreeing just to be agreeable. Never take "
            "actions beyond what the user asked for without their say-so."
        )
    }
    messages_to_send = [system_prompt] + conversation_history[-config.MAX_CONVERSATION_HISTORY:]

    try:
        # Step 1: Detect if a system tool needs execution
        initial_response = groq_client.chat.completions.create(
            model=config.GROQ_MODEL,
            messages=messages_to_send,
            tools=TOOLS,
            tool_choice="auto",
            max_tokens=config.GROQ_MAX_TOKENS
        )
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
                        "actual outcome: if the action succeeded, acknowledge it calmly in "
                        "your butler voice; if the result indicates failure, say so plainly "
                        "and offer a practical alternative. Never invent results and never "
                        "claim success when the tool result shows failure. Vary your "
                        "phrasing - do not open every reply with 'Certainly' or any other "
                        "stock phrase, and do not bolt on a follow-up question unless the "
                        "user genuinely needs to decide something. No lists, no Markdown, "
                        "no verbatim repetition of the results."
                    ),
                }]
            )
            try:
                followup_stream = groq_client.chat.completions.create(
                    model=config.GROQ_MODEL,
                    messages=followup_messages,
                    stream=True,
                    max_tokens=config.GROQ_MAX_TOKENS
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
        stream_response = groq_client.chat.completions.create(
            model=config.GROQ_MODEL,
            messages=messages_to_send,
            stream=True,
            max_tokens=config.GROQ_MAX_TOKENS
        )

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


def process_agent_command(user_input: str) -> str:
    """Synchronous convenience wrapper over the streaming generator."""
    final_text = ""
    for event in process_agent_command_stream(user_input):
        if event["type"] == "final":
            final_text = event["data"]
    return final_text
