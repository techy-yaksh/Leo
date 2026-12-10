"""
Quick Actions backend for L.E.O. Assistant (DI-3).

Allowlisted action registry for the dashboard Quick Actions panel.
Every action is a fixed id mapped to a handler; the frontend can only
request ids from this registry — no arbitrary shell or path input is
accepted. User-custom shortcuts are stored in a small JSON file and are
validated against the same allowlists before execution.
"""

import json
import os
import re
import subprocess
import threading
import webbrowser
from typing import Any, Callable, Optional

import config
from services.system_service import (
    launch_browser,
    locate_file,
    open_application,
    set_system_volume,
)

# ==============================================================================
# CONFIG PATHS (safe, allowlisted locations only)
# ==============================================================================

USER_PROFILE = os.environ.get("USERPROFILE", os.path.expanduser("~"))

KNOWN_FOLDERS: dict[str, str] = {
    "downloads": os.path.join(USER_PROFILE, "Downloads"),
    "documents": os.path.join(USER_PROFILE, "Documents"),
    "desktop": os.path.join(USER_PROFILE, "Desktop"),
    "pictures": os.path.join(USER_PROFILE, "Pictures"),
    "music": os.path.join(USER_PROFILE, "Music"),
    "videos": os.path.join(USER_PROFILE, "Videos"),
}

PROJECTS_DIR = os.path.join(USER_PROFILE, "Desktop", "Yaksh")

CUSTOM_SHORTCUTS_FILE = config.BASE_DIR / "quick_actions.json"

FILE_LOCK = threading.Lock()

_URL_RE = re.compile(r"^https?://[a-zA-Z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+$")
_SAFE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9 _\-]{0,48}$")

# ==============================================================================
# BUILT-IN REGISTRY
# ==============================================================================

# Applications: routed through the existing open_application alias table.
APP_ALIASES: dict[str, str] = {
    "app_chrome": "chrome",
    "app_vscode": "vscode",
    "app_explorer": "explorer",
    "app_notepad": "notepad",
    "app_calculator": "calculator",
    "app_terminal": "terminal",
    "app_cmd": "cmd",
    "app_word": "word",
    "app_excel": "excel",
    "app_powerpoint": "powerpoint",
}

# Websites: fixed allowlisted URLs, opened via launch_browser().
WEBSITES: dict[str, str] = {
    "web_youtube": "https://www.youtube.com",
    "web_google": "https://www.google.com",
    "web_github": "https://github.com",
    "web_gmail": "https://mail.google.com",
    "web_chatgpt": "https://chatgpt.com",
    "web_whatsapp": "https://web.whatsapp.com",
}

# Folders: KNOWN_FOLDERS keys only — never raw user paths.
FOLDER_IDS: dict[str, str] = {
    "folder_downloads": "downloads",
    "folder_documents": "documents",
    "folder_desktop": "desktop",
    "folder_pictures": "pictures",
    "folder_music": "music",
    "folder_videos": "videos",
    "folder_projects": "__projects__",
}

# Volume steps and mute: use existing set_system_volume().

_REGISTRY: dict[str, Callable[[], str]] = {}


def _register(action_id: str, handler: Callable[[], str]) -> None:
    _REGISTRY[action_id] = handler


def _build_registry() -> None:
    for action_id, app_alias in APP_ALIASES.items():
        def make_app_handler(alias: str) -> Callable[[], str]:
            def handler() -> str:
                result = open_application(alias)
                lowered = result.lower()
                if lowered.startswith("failed"):
                    raise RuntimeError(result)
                return result
            return handler
        _register(action_id, make_app_handler(app_alias))

    for action_id, url in WEBSITES.items():
        def make_web_handler(target_url: str) -> Callable[[], str]:
            def handler() -> str:
                if launch_browser(target_url):
                    return f"Opening {target_url}"
                raise RuntimeError("Could not open the browser.")
            return handler
        _register(action_id, make_web_handler(url))

    for action_id, folder_key in FOLDER_IDS.items():
        def make_folder_handler(key: str) -> Callable[[], str]:
            def handler() -> str:
                if key == "__projects__":
                    path = PROJECTS_DIR
                else:
                    path = KNOWN_FOLDERS.get(key, "")
                if not path or not os.path.isdir(path):
                    raise RuntimeError(f"Folder not found: {path or key}")
                subprocess.Popen(f'explorer "{path}"')
                return f"Opening {os.path.basename(path) or key}."
            return handler
        _register(action_id, make_folder_handler(folder_key))

    _register("vol_up", lambda: set_system_volume(_current_volume() + 10))
    _register("vol_down", lambda: set_system_volume(_current_volume() - 10))
    _register("vol_mute", _toggle_mute)
    _register("open_workspace", _open_workspace)


def _current_volume() -> int:
    try:
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
        devices = AudioUtilities.GetSpeakers()
        if hasattr(devices, "EndpointVolume"):
            volume = devices.EndpointVolume
        else:
            interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            volume = interface.QueryInterface(IAudioEndpointVolume)
        return round(volume.GetMasterVolumeLevelScalar() * 100)
    except Exception:
        return 50


def _open_workspace() -> str:
    """Publish the open_workspace intent so the shell opens Window 3."""
    from services import settings_service
    result = settings_service.fleet_action("open_chat_workspace")
    if not result.get("ok"):
        raise RuntimeError(result.get("message", "Could not open the Workspace."))
    return result.get("message", "Opening Workspace.")


def _toggle_mute() -> str:
    try:
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
        devices = AudioUtilities.GetSpeakers()
        if hasattr(devices, "EndpointVolume"):
            volume = devices.EndpointVolume
        else:
            interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            volume = interface.QueryInterface(IAudioEndpointVolume)
        muted = bool(volume.GetMute())
        volume.SetMute(not muted, None)
        return "Muted." if not muted else "Unmuted."
    except Exception as e:
        raise RuntimeError(f"Failed to toggle mute: {e}")


_build_registry()


# ==============================================================================
# CUSTOM SHORTCUTS (JSON file, validated)
# ==============================================================================

def load_custom_shortcuts() -> list[dict[str, Any]]:
    """Load user shortcuts from quick_actions.json (missing file = [])."""
    with FILE_LOCK:
        try:
            with open(CUSTOM_SHORTCUTS_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except FileNotFoundError:
            return []
        except Exception:
            return []
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw[:24]:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("id", ""))[:32]
        label = str(item.get("label", ""))[:40].strip()
        stype = str(item.get("type", ""))
        target = str(item.get("target", ""))[:300].strip()
        if not sid or not label or not target:
            continue
        if stype not in ("app", "web", "folder"):
            continue
        if not _SAFE_NAME_RE.match(sid) or not _SAFE_NAME_RE.match(label):
            continue
        if stype == "web" and not _URL_RE.match(target):
            continue
        if stype == "folder" and target not in KNOWN_FOLDERS:
            continue
        out.append({"id": sid, "label": label, "type": stype, "target": target})
    return out


def save_custom_shortcuts(items: list[dict[str, Any]]) -> None:
    """Atomically replace quick_actions.json with validated items only."""
    cleaned = []
    for item in items[:24]:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("id", ""))[:32]
        label = str(item.get("label", ""))[:40].strip()
        stype = str(item.get("type", ""))
        target = str(item.get("target", ""))[:300].strip()
        if not sid or not label or not target:
            continue
        if stype not in ("app", "web", "folder"):
            continue
        if not _SAFE_NAME_RE.match(sid) or not _SAFE_NAME_RE.match(str(label)):
            continue
        if stype == "web" and not _URL_RE.match(target):
            continue
        if stype == "folder" and target not in KNOWN_FOLDERS:
            continue
        cleaned.append({"id": sid, "label": label, "type": stype, "target": target})

    with FILE_LOCK:
        tmp_path = str(CUSTOM_SHORTCUTS_FILE) + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(cleaned, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, CUSTOM_SHORTCUTS_FILE)


def _run_custom(stype: str, target: str) -> str:
    """Execute a validated custom shortcut target through the same allowlists."""
    if stype == "app":
        result = open_application(target)
        if result.lower().startswith("failed"):
            raise RuntimeError(result)
        return result
    if stype == "web":
        if not _URL_RE.match(target):
            raise RuntimeError("Invalid URL.")
        if launch_browser(target):
            return f"Opening {target}"
        raise RuntimeError("Could not open the browser.")
    if stype == "folder":
        if target not in KNOWN_FOLDERS:
            raise RuntimeError("Folder not allowed.")
        path = KNOWN_FOLDERS[target]
        if not os.path.isdir(path):
            raise RuntimeError(f"Folder not found: {target}")
        subprocess.Popen(f'explorer "{path}"')
        return f"Opening {target}."
    raise RuntimeError("Unknown shortcut type.")


# ==============================================================================
# PUBLIC API
# ==============================================================================

def get_catalog() -> dict[str, Any]:
    """Return the full Quick Actions catalog for frontend rendering."""
    apps = [
        {"id": "app_chrome", "label": "Chrome"},
        {"id": "app_vscode", "label": "VS Code"},
        {"id": "app_explorer", "label": "File Explorer"},
        {"id": "app_notepad", "label": "Notepad"},
        {"id": "app_calculator", "label": "Calculator"},
        {"id": "app_terminal", "label": "Terminal"},
        {"id": "app_cmd", "label": "Command Prompt"},
        {"id": "app_word", "label": "Word"},
        {"id": "app_excel", "label": "Excel"},
        {"id": "app_powerpoint", "label": "PowerPoint"},
    ]
    webs = [
        {"id": "web_youtube", "label": "YouTube"},
        {"id": "web_google", "label": "Google"},
        {"id": "web_github", "label": "GitHub"},
        {"id": "web_gmail", "label": "Gmail"},
        {"id": "web_chatgpt", "label": "ChatGPT"},
        {"id": "web_whatsapp", "label": "WhatsApp"},
    ]
    folders = [
        {"id": "folder_downloads", "label": "Downloads"},
        {"id": "folder_documents", "label": "Documents"},
        {"id": "folder_desktop", "label": "Desktop"},
        {"id": "folder_pictures", "label": "Pictures"},
        {"id": "folder_music", "label": "Music"},
        {"id": "folder_videos", "label": "Videos"},
        {"id": "folder_projects", "label": "Projects"},
    ]
    controls = [
        {"id": "open_workspace", "label": "Open Workspace"},
        {"id": "vol_up", "label": "Volume Up"},
        {"id": "vol_down", "label": "Volume Down"},
        {"id": "vol_mute", "label": "Mute / Unmute"},
    ]
    return {
        "applications": apps,
        "websites": webs,
        "folders": folders,
        "controls": controls,
        "custom": load_custom_shortcuts(),
    }


def execute_action(action_id: str) -> dict[str, Any]:
    """
    Execute an allowlisted action id (built-in or custom).
    Returns {"ok": bool, "message": str} — never raises to the caller.
    """
    action_id = str(action_id or "")[:64].strip()

    if action_id in _REGISTRY:
        try:
            return {"ok": True, "message": _REGISTRY[action_id]()}
        except Exception as e:
            return {"ok": False, "message": str(e)[:200]}

    if action_id.startswith("custom:"):
        custom_id = action_id[len("custom:"):]
        for item in load_custom_shortcuts():
            if item["id"] == custom_id:
                try:
                    return {"ok": True, "message": _run_custom(item["type"], item["target"])}
                except Exception as e:
                    return {"ok": False, "message": str(e)[:200]}
        return {"ok": False, "message": "Custom shortcut not found."}

    return {"ok": False, "message": "Unknown or disallowed action."}
