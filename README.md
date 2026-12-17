# L.E.O. (Living Electronic Orchestrator)

> A three-surface desktop AI Mothership for Windows: a native Tauri v2 Dynamic Island pill, a frameless Obsidian Control Panel, and a full-screen Neural Workbench Workspace — all backed by a modular Python/Flask core, SQLite chat persistence, SSE event streaming, multi-provider LLM routing, and interruptible neural TTS.

---

## Three-Surface Mothership Architecture

All surfaces are served by a single Flask process bound to `127.0.0.1:5000`, share the SQLite chat store (`data/leo_chats.db`), and stay live-synced through the `/hud_events` SSE bus. The native shell is the Tauri v2 binary `leo-hud.exe` (built from `leo-tauri/`), which owns window geometry, the Win32 pill region, and the kill-on-close Job Object that supervises the Python backend.

### 1. Dynamic Island Pill — `leo_frontend.html`

- **Collapsed capsule (`220×38`)**: borderless, transparent, always-on-top, skip-taskbar, anchored top-center of the primary display. Content resolves by priority: **Voice States → Transient Notifications → Live Windows Media / Spotify Now Playing (GSMTC) → Idle Carousel** with an animated SVG companion, task counter, live clock, and the next deadline countdown (amber inside 60 minutes, red when overdue).
- **Expanded Quick Actions dashboard (`580×440`)**: instant `F8` (or click) expansion with categorized launchers, including **Workspace** and **Control Panel** fleet buttons.
- Media metadata comes from the Windows Global System Media Transport Controls via `services/pill_media_service.py` (`get_now_playing()`); it degrades silently when WinRT is absent or nothing is playing.
- **Island HUD Phase 1** (offline, no LLM calls): natural-language deadlines (`services/deadline_service.py`, SQLite `data/leo_hud.db`) with 60-minute and due-time notifications; a smart clipboard ring with pinned snippets (`services/clipboard_service.py`, ctypes capture, 12-item unpinned cap); and a **Privacy mode** that pauses clipboard capture and blocks screen analysis during viva/screen-share.

### 2. Mothership Control Panel — `control_panel.html`, `static/control_panel.*`

- Frameless **Obsidian Studio** window with a graphite rail and frameless caption bar (minimize/close as fleet intents).
- **Surface-isolated multi-provider API profile stacks** for `HUD`, `Workspace`, and `Vision`, supporting **Groq**, **Google Gemini**, **OpenRouter**, and **Custom OpenAI-compatible** endpoints. Unlimited entries per surface with `#1 Primary` → `#N Fallback` priority, automatic `429`/`401`/`403` rotation (Workspace falls back to HUD), per-key latency testing, enable/disable, promote, edit, and delete.
- Profiles persist in `data/api_profiles.json` (gitignored) while legacy `.env` keys stay synchronized for backward compatibility; raw keys are never returned by `GET /api/control/state` (masked hints only).
- **Edge Neural TTS calibration** with a populated voice dropdown, rate/pitch sliders, and live test speech.

### 3. Neural Workbench Workspace — `workspace.html`, `static/workspace.*`

- Frameless full-screen studio **isolated from Island Pill state and chatter** (workspace turns never mutate the pill HUD state or pollute pill history).
- Slide-out **Artifact & Live Preview Studio**, `Ctrl+K` Command Palette, thread jump minimap, prompt mode chips, and Markdown/CSV export over multi-thread SQLite history.
- **Model selector**: composer pill to pin a preferred Workspace API profile (or Auto priority rotation) with last-choice persistence (`localStorage`), automatic `429` fallback with a toast, keyboard-navigable popover, Command Palette entries, and live sync with Control Panel stack edits (`GET /api/profiles`, `profile_id` on `/stream_command`).

---

## Core Capabilities

- **Dual LLM inference**: Groq LPU for low-latency streaming/tool calling and Google Gemini for multimodal screen vision, routed per surface.
- **Interruptible voice pipeline**: `openWakeWord` listener (`leo.onnx` if present, else `hey_jarvis`), `Right Alt` Push-to-Talk, streaming Microsoft Edge TTS with `pyttsx3` fallback, and instant speech interruption.
- **Thread-safe state machine** across `IDLE`, `LISTENING`, `PROCESSING`, and `SPEAKING` (`services/state_service.py`).
- **OS automation**: native Windows audio (`pycaw`), app/browser launching, Spotify (`spotipy`), web search, plus a persistent productivity store (tasks, reminders, activity feed).

---

## Global Controls & Hotkeys

| Input | State / Mode | Action |
| :--- | :--- | :--- |
| `F8` | Global Hotkey | Toggle **Collapsed Pill (`220×38`)** ↔ **Expanded Dashboard (`580×440`)** |
| `Right Alt` | Global (`IDLE`) | **Push-to-Talk**: hold to record, release to process |
| `Right Alt` | Global (`SPEAKING`) | **Audio Interrupt**: stop TTS and switch to listening |
| `Ctrl+K` | Workspace | Command Palette |
| Wake Word | Voice | Say *"Hey Jarvis"* (or custom `leo.onnx` wake word) |

---

## Project Architecture

```text
LEO/
├── .env.example                    # Environment variables template
├── .gitignore                      # Excludes .env, data/, caches, audio temps
├── config.py                       # Typed configuration & .env loader
├── main.py                         # Application orchestrator & legacy pywebview entrypoint
├── leo_backend.py                  # Backend entrypoint invoked by Tauri / launch_leo.vbs
├── launch_leo.vbs                  # Silent launcher (starts Tauri HUD or focuses Control Panel)
├── stop_leo.vbs                    # Silent shutdown (graceful power down + process sweep)
├── leo_frontend.html               # Dynamic Island pill + expanded Quick Actions dashboard
├── control_panel.html              # Mothership Control Panel shell (Obsidian Studio)
├── workspace.html                  # Neural Workbench Workspace shell
├── requirements.txt                # Python dependencies
├── test_agent.py                   # Agent smoke test script
├── test_control_panel.py           # Control Panel, settings & API profile unit tests
├── test_hud_phase1.py              # Deadlines, clipboard ring & privacy unit tests
├── test_workspace.py               # Workspace chat/isolation unit tests
├── test_voice_v1.py                # Voice pipeline unit tests
├── static/                         # Modular surface assets
│   ├── control_panel.css           # Obsidian Studio tokens & components
│   ├── control_panel.js            # Settings, API profile stacks & SSE sync
│   ├── workspace.css               # Neural Workbench styles
│   └── workspace.js                # Threads, Markdown, Artifact Studio, palette
├── core/                           # Backward-compatibility adapters
│   ├── __init__.py
│   ├── ai_agent.py                 # Redirects to services.agent_service
│   └── system_tools.py             # Redirects to services.system_service
├── data/                           # Gitignored runtime stores
│   ├── leo_chats.db                # SQLite chat threads & messages
│   └── api_profiles.json           # Surface API profile stacks (raw keys)
├── services/                       # Modular backend services
│   ├── __init__.py
│   ├── agent_service.py            # Surface routing, profile rotation & tool calling
│   ├── audio_service.py            # Edge TTS streaming + pyttsx3 fallback
│   ├── chat_store.py               # SQLite chat thread & message persistence
│   ├── clipboard_service.py        # Clipboard ring capture, pins & privacy flag
│   ├── deadline_service.py         # Natural-language deadlines & countdown events
│   ├── hud_events.py               # SSE HUD event bus
│   ├── hud_store.py                # SQLite leo_hud.db (deadlines, clipboard, flags)
│   ├── pill_media_service.py       # Windows GSMTC now-playing helper
│   ├── productivity_service.py     # Tasks, reminders & activity feed store
│   ├── quick_action_service.py     # Allowlisted app/web/folder/volume shortcuts
│   ├── server_service.py           # Flask REST/SSE API & window geometry controller
│   ├── settings_service.py         # Hot-reload settings, .env & API profile store
│   ├── speech_service.py           # openWakeWord listener & global hotkey hooks
│   ├── state_service.py            # Thread-safe assistant state machine
│   ├── system_service.py           # OS automation, psutil telemetry & Spotify
│   └── vision_service.py           # mss screen capture & vision profile routing
└── leo-tauri/                      # Tauri v2 native Windows capsule shell
    ├── package.json
    ├── index.html
    ├── src/                        # Splash/loader frontend (Vite + React + TypeScript)
    └── src-tauri/
        ├── Cargo.toml
        ├── tauri.conf.json         # Frameless always-on-top window config
        └── src/lib.rs              # Win32 capsule region, DWM setup & backend bridge
```

---

## Quick Start

### 1. Prerequisites

- **Windows 10/11** with **Python 3.10+**
- **Rust** (Cargo) and **Node.js** (only if building the `leo-tauri` native shell)

### 2. Install Python Dependencies

```bash
git clone https://github.com/techy-yaksh/Leo.git
cd Leo
pip install -r requirements.txt
```

### 3. Optional: Windows Media (GSMTC) Now-Playing

The pill's media card uses the Windows Global System Media Transport Controls. Install the WinRT projections to enable it (the pill degrades gracefully without them):

```bash
pip install winrt-Windows.Media.Control winrt-Windows.Foundation
```

### 4. Configure Environment Variables

```bash
cp .env.example .env
```

- `GROQ_API_KEY`: Required for LLM reasoning ([console.groq.com](https://console.groq.com/keys))
- `GEMINI_API_KEY`: Required for screen vision ([aistudio.google.com](https://aistudio.google.com/))
- `OPENROUTER_API_KEYS`: Optional, comma-separated Workspace pool
- `SPOTIPY_CLIENT_ID` / `SPOTIPY_CLIENT_SECRET`: Optional Spotify integration

Additional API keys can be added at runtime from the Control Panel's HUD / Workspace / Vision API stacks (persisted to `data/api_profiles.json`).

### 5. Build & Run

**Option A: Tauri HUD Shell (Recommended)**

```bash
cd leo-tauri
npm install
cd src-tauri
cargo build --release --features custom-protocol
```

Then double-click `launch_leo.vbs` from the repository root (or run `leo-tauri\src-tauri\target\release\leo-hud.exe`). If L.E.O. is already running, `launch_leo.vbs` opens/focuses the Control Panel; `stop_leo.vbs` performs a silent shutdown.

> `leo-tauri/src-tauri/src/lib.rs` supports `LEO_TAURI_PYTHON`, `LEO_TAURI_APP_DIR`, `LEO_TAURI_BACKEND_URL`, and `LEO_TAURI_NO_SPAWN=1` overrides.

**Option B: Legacy `pywebview` Mode**

```bash
python main.py
```

### 6. Running Tests

```bash
python -m unittest test_workspace test_control_panel
python -m unittest test_hud_phase1
python -m unittest test_voice_v1
```

> Run `test_voice_v1` in its own process: it mocks `sys.modules` for audio hardware and cannot share a process with the Control Panel suite.

---

## Backend API Endpoints (`services/server_service.py`)

| Category | Endpoints |
| :--- | :--- |
| **UI & HUD** | `GET /`, `GET /crest`, `GET /hud`, `GET /get_hud_status`, `GET /hud_events`, `GET /api/media`, `POST /resize_hud` |
| **AI, Voice & Vision** | `POST /process_command`, `POST /stream_command`, `POST /ptt_start`, `POST /ptt_stop`, `POST /trigger_vision` |
| **Workspace & Chats** | `GET /workspace`, `GET/POST /api/chats`, `GET/PATCH/DELETE /api/chats/<session_id>`, `GET /api/profiles` |
| **Control Panel** | `GET /control`, `GET /api/control/state`, `POST /api/control/settings`, `POST /api/control/test_voice`, `POST /api/control/fleet`, `POST /api/control/keys`, `POST /api/control/api_profiles` |
| **Quick Actions** | `GET /quick_actions/catalog`, `POST /quick_actions/execute` |
| **Productivity** | `GET/POST /tasks`, `POST /tasks/<id>/complete`, `POST /tasks/<id>/reopen`, `DELETE /tasks/<id>`, `GET/POST /reminders`, `DELETE /reminders/<id>`, `GET /activity`, `POST /activity/clear`, `POST /activity/focus` |
| **Island HUD Phase 1** | `GET/POST /api/deadlines`, `POST /api/deadlines/<id>/complete`, `DELETE /api/deadlines/<id>`, `GET /api/clipboard`, `POST /api/clipboard/pin`, `POST /api/clipboard/snippet`, `POST /api/clipboard/pause`, `POST /api/clipboard/clear`, `DELETE /api/clipboard/<id>`, `GET/POST /api/privacy` |
| **System Telemetry** | `GET /get_telemetry`, `GET /system_metrics` |

---

## License

MIT License. Designed and maintained by [techy-yaksh](https://github.com/techy-yaksh).
