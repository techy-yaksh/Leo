# L.E.O. (Living Electronic Orchestrator)

> A Dynamic-Island-style desktop AI assistant for Windows combining a native Tauri v2 capsule HUD (`leo-tauri`) with a modular Python/Flask backend, dual LLM inference (Groq LPU + Google Gemini Vision), interruptible neural TTS, and a 6-view operations dashboard.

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
- **Dual LLM Inference & Screen Vision**:
  - **Groq LPU** (`openai/gpt-oss-120b` default) for low-latency SSE streaming, tool routing, and conversation memory (`services/agent_service.py`).
  - **Google Gemini** (`gemini-3.8-flash` default) with `mss` screen capture (`services/vision_service.py`) for real-time visual screen analysis.
- **Interruptible Voice Pipeline**:
  - **Push-to-Talk (default)**: Hold `Right Alt` to record, release to transcribe (`services/speech_service.py`). Left Alt is not bound.
  - **Optional Wake Word**: The `openWakeWord` listener (`leo.onnx` if present, otherwise `hey_jarvis`) is **disabled by default** in Stage V1. Set `WAKE_WORD_ENABLED=True` to restore always-on detection; the implementation and models are unchanged.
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
| Wake Word | Voice (opt-in) | Disabled by default; set `WAKE_WORD_ENABLED=True` to say *"Hey Jarvis"* (or custom `leo.onnx`) |

---

## Project Architecture

```text
LEO/
├── .env.example                    # Environment variables template
├── .gitignore                      # Excludes .env, caches, audio temps, runtime stores
├── config.py                       # Typed configuration & .env loader
├── main.py                         # Application orchestrator & legacy pywebview entrypoint
├── leo_backend.py                  # Backend entrypoint invoked by Tauri / Launch_LEO.vbs
├── Launch_LEO.vbs                  # Windows production launcher (starts Tauri HUD shell)
├── leo_frontend.html               # Dynamic Island pill + 6-view dashboard UI
├── requirements.txt                # Python dependencies
├── test_agent.py                   # Agent smoke test script
├── core/                           # Backward-compatibility adapters
│   ├── __init__.py
│   ├── ai_agent.py                 # Redirects to services.agent_service
│   └── system_tools.py             # Redirects to services.system_service
├── services/                       # Modular backend services
│   ├── __init__.py
│   ├── agent_service.py            # Groq LPU streaming, tool calling & memory
│   ├── audio_service.py            # Edge TTS streaming + pyttsx3 fallback
│   ├── hud_events.py               # SSE HUD event bus
│   ├── productivity_service.py     # Tasks, reminders & activity feed store
│   ├── quick_action_service.py     # Allowlisted app/web/folder/volume shortcuts
│   ├── server_service.py           # Flask REST/SSE API & window geometry controller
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

Then launch silently from the repository root by double-clicking `Launch_LEO.vbs` (or running `leo-tauri\src-tauri\target\release\leo-hud.exe`).

> Note: `leo-tauri/src-tauri/src/lib.rs` supports `LEO_TAURI_PYTHON`, `LEO_TAURI_APP_DIR`, `LEO_TAURI_BACKEND_URL`, and `LEO_TAURI_NO_SPAWN=1` environment overrides if your Python executable or directory differs from the defaults.

**Option B: Legacy `pywebview` Mode**

```bash
python main.py
```

---

## Backend API Endpoints (`services/server_service.py`)

| Category | Endpoints |
| :--- | :--- |
| **UI & HUD** | `GET /`, `GET /crest`, `GET /hud`, `GET /get_hud_status`, `GET /hud_events`, `POST /resize_hud` |
| **AI & Vision** | `POST /process_command`, `POST /stream_command`, `POST /trigger_vision` |
| **Quick Actions** | `GET /quick_actions/catalog`, `POST /quick_actions/execute` |
| **Productivity** | `GET/POST /tasks`, `POST /tasks/<id>/complete`, `POST /tasks/<id>/reopen`, `DELETE /tasks/<id>`, `GET/POST /reminders`, `DELETE /reminders/<id>`, `GET /activity`, `POST /activity/clear`, `POST /activity/focus` |
| **System Telemetry** | `GET /get_telemetry`, `GET /system_metrics` |

---

## License

MIT License. Designed and maintained by [techy-yaksh](https://github.com/techy-yaksh).
