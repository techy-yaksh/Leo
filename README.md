# L.E.O. (Living Electronic Orchestrator)

> A Dynamic-Island-style desktop AI assistant for Windows combining a native Tauri v2 capsule HUD (`leo-tauri`) with a modular Python/Flask backend, dual LLM inference (Groq LPU + Google Gemini Vision), interruptible neural TTS, a 6-view operations dashboard, a full-screen chat Workspace, and a hot-reloading Mothership Control Panel.

---

## Key Features

- **Dynamic Island Capsule & Expanded HUD**:
  - **Collapsed Pill (`220×38`)**: Borderless, transparent, always-on-top, skip-taskbar capsule anchored at the top-center of the primary display using Win32 `SetWindowRgn` and DWM attributes (`leo-tauri/src-tauri/src/lib.rs`), featuring a live clock and assistant state indicator.
  - **Expanded Dashboard (`580×440`)**: Instant `F8` toggle (or UI click) into a compact 6-section operations hub (`leo_frontend.html`).
  - **Managed Backend Lifecycle**: `leo-tauri` automatically spawns `leo_backend.py` inside a Windows kill-on-close Job Object (or attaches to an already-running instance on port `5000`).
- **6-Section Operations Dashboard**:
  - **Conversation**: Real-time SSE token streaming, tool-call indicators, and conversation history.
  - **Quick Actions**: Categorized shortcut launcher (`services/quick_action_service.py`) for applications, websites, known Windows folders, system volume controls, and custom shortcuts.
  - **Productivity**: Persistent task list (create, complete, reopen, delete) and reminders (`services/productivity_service.py`, stored in `productivity.json`).
  - **Focus**: Deadline-based focus timer (`15`, `25`, `45`, `60` min presets + custom duration) with `localStorage` session persistence and pause/resume/reset controls.
  - **System**: Live hardware & network monitor (`psutil`) displaying CPU, memory, battery, fixed disks, network down/up rates, and system uptime.
  - **Activity**: Unified activity feed tracking productivity and focus events.
- **Full-Screen Chat Workspace (`/workspace`)**:
  - Dedicated multi-thread chat interface (`workspace.html`) backed by SQLite persistence (`services/chat_store.py`, `data/leo_chats.db`) with auto-titled threads, session switching, and shared active-thread sync with the Island Pill.
- **Mothership Control Panel (`/control`)**:
  - Runtime settings & operations UI (`control_panel.html`, `services/settings_service.py`) supporting masked API key status (`GROQ_API_KEY`, `GEMINI_API_KEY`), `.env` persistence, live client hot-reload without restarting Python, voice/TTS tuning (`TTS_VOICE`, `TTS_RATE`, `TTS_PITCH`) with live voice testing, operations toggles, and fleet control actions.
- **Dual LLM Inference & Screen Vision**:
  - **Groq LPU** (`openai/gpt-oss-120b` default) for low-latency SSE streaming, tool calling, and conversation memory (`services/agent_service.py`).
  - **Google Gemini** (`gemini-3.8-flash` default) with `mss` screen capture (`services/vision_service.py`) for real-time visual screen analysis.
- **Interruptible Voice Pipeline**:
  - **Wake Word & Push-to-Talk**: `openWakeWord` listener (`leo.onnx` if present, otherwise `hey_jarvis`), `Right Alt` Push-to-Talk (`services/speech_service.py`), and HTTP PTT endpoints (`/ptt_start`, `/ptt_stop`).
  - **Neural TTS**: Streaming **Microsoft Edge TTS** (`edge-tts`) with offline `pyttsx3` fallback (`services/audio_service.py`), plus instant speech interruption via `Right Alt`.
- **Thread-Safe State Machine & OS Automation**:
  - Atomic state transitions across `IDLE`, `LISTENING`, `PROCESSING`, and `SPEAKING` (`services/state_service.py`).
  - Native Windows audio control (`pycaw`), app/browser launching, Spotify playback (`spotipy`), and web search (`duckduckgo-search`) via `services/system_service.py`.

---

## Global Controls & Hotkeys

| Input | State / Mode | Action |
| :--- | :--- | :--- |
| `F8` | Global Hotkey | Toggle between **Collapsed Pill (`220×38`)** and **Expanded Dashboard (`580×440`)** |
| `Right Alt` | Global (`IDLE`) | **Push-to-Talk (PTT)**: Hold to record, release to process |
| `Right Alt` | Global (`SPEAKING`) | **Audio Interrupt**: Immediately stops TTS playback and switches to listening |
| Wake Word | Voice | Say *"Hey Jarvis"* (or custom `leo.onnx` wake word) to activate |

---

## Project Architecture

```text
LEO/
├── .env.example                    # Environment variables template
├── .gitignore                      # Excludes .env, caches, audio temps, runtime stores
├── config.py                       # Typed configuration & .env loader
├── main.py                         # Application orchestrator & legacy pywebview entrypoint
├── leo_backend.py                  # Backend entrypoint invoked by Tauri / launch_leo.vbs
├── launch_leo.vbs                  # Windows silent launcher (starts Tauri HUD or focuses Control Panel)
├── stop_leo.vbs                    # Windows silent shutdown (graceful power down + process sweep)
├── leo_frontend.html               # Dynamic Island pill + 6-view dashboard UI
├── workspace.html                  # Full-screen multi-thread chat Workspace UI
├── control_panel.html              # Mothership Control Panel UI
├── requirements.txt                # Python dependencies
├── test_agent.py                   # Agent smoke test script
├── test_control_panel.py           # Control Panel & settings_service unit tests
├── core/                           # Backward-compatibility adapters
│   ├── __init__.py
│   ├── ai_agent.py                 # Redirects to services.agent_service
│   └── system_tools.py             # Redirects to services.system_service
├── services/                       # Modular backend services
│   ├── __init__.py
│   ├── agent_service.py            # Groq LPU streaming, tool calling & memory
│   ├── audio_service.py            # Edge TTS streaming + pyttsx3 fallback
│   ├── chat_store.py               # SQLite chat thread & message persistence
│   ├── hud_events.py               # SSE HUD event bus
│   ├── productivity_service.py     # Tasks, reminders & activity feed store
│   ├── quick_action_service.py     # Allowlisted app/web/folder/volume shortcuts
│   ├── server_service.py           # Flask REST/SSE API & window geometry controller
│   ├── settings_service.py         # Hot-reload runtime settings & .env persistence
│   ├── speech_service.py           # openWakeWord listener & global hotkey hooks
│   ├── state_service.py            # Thread-safe assistant state machine
│   ├── system_service.py           # OS automation, psutil telemetry & Spotify
│   └── vision_service.py           # mss screen capture & Gemini Vision
└── leo-tauri/                      # Tauri v2 native Windows capsule shell
    ├── package.json
    ├── index.html
    ├── src/                        # Splash/loader frontend (Vite + React + TypeScript)
    └── src-tauri/
        ├── Cargo.toml
        ├── tauri.conf.json         # Transparent 220x38 always-on-top window config
        └── src/lib.rs              # Win32 capsule region, DWM setup & Python backend bridge
```

---

## Quick Start

### 1. Prerequisites

- **Windows 10/11** with **Python 3.10+**
- **Rust** (Cargo) and **Node.js** (required only if building the `leo-tauri` native shell)

### 2. Install Python Dependencies

```bash
git clone https://github.com/techy-yaksh/Leo.git
cd Leo
pip install -r requirements.txt
```

### 3. Configure Environment Variables

Copy `.env.example` to `.env` and set your keys:

```bash
cp .env.example .env
```

- `GROQ_API_KEY`: Required for LLM reasoning ([console.groq.com](https://console.groq.com/keys))
- `GEMINI_API_KEY`: Required for screen vision ([aistudio.google.com](https://aistudio.google.com/))
- `SPOTIPY_CLIENT_ID` / `SPOTIPY_CLIENT_SECRET`: Optional for Spotify integration

### 4. Build & Run

**Option A: Tauri HUD Shell (Recommended)**

Build the release binary once:

```bash
cd leo-tauri
npm install
cd src-tauri
cargo build --release --features custom-protocol
```

Then launch silently from the repository root by double-clicking `launch_leo.vbs` (or running `leo-tauri\src-tauri\target\release\leo-hud.exe`). If L.E.O. is already running, `launch_leo.vbs` opens/focuses the Mothership Control Panel. Use `stop_leo.vbs` for a silent shutdown.

> Note: `leo-tauri/src-tauri/src/lib.rs` supports `LEO_TAURI_PYTHON`, `LEO_TAURI_APP_DIR`, `LEO_TAURI_BACKEND_URL`, and `LEO_TAURI_NO_SPAWN=1` environment overrides if your Python executable or directory differs from the defaults.

**Option B: Legacy `pywebview` Mode**

```bash
python main.py
```

### 5. Running Tests

```bash
python -m unittest test_control_panel.py
```

---

## Backend API Endpoints (`services/server_service.py`)

| Category | Endpoints |
| :--- | :--- |
| **UI & HUD** | `GET /`, `GET /crest`, `GET /hud`, `GET /get_hud_status`, `GET /hud_events`, `POST /resize_hud` |
| **AI, Voice & Vision** | `POST /process_command`, `POST /stream_command`, `POST /ptt_start`, `POST /ptt_stop`, `POST /trigger_vision` |
| **Workspace & Chats** | `GET /workspace`, `GET/POST /api/chats`, `GET/PATCH/DELETE /api/chats/<session_id>` |
| **Control Panel** | `GET /control`, `GET /api/control/state`, `POST /api/control/settings`, `POST /api/control/test_voice`, `POST /api/control/fleet` |
| **Quick Actions** | `GET /quick_actions/catalog`, `POST /quick_actions/execute` |
| **Productivity** | `GET/POST /tasks`, `POST /tasks/<id>/complete`, `POST /tasks/<id>/reopen`, `DELETE /tasks/<id>`, `GET/POST /reminders`, `DELETE /reminders/<id>`, `GET /activity`, `POST /activity/clear`, `POST /activity/focus` |
| **System Telemetry** | `GET /get_telemetry`, `GET /system_metrics` |

---

## License

MIT License. Designed and maintained by [techy-yaksh](https://github.com/techy-yaksh).
