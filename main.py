"""
ULTRON - local Windows AI desktop assistant (PySide6 + Ollama + faster-whisper)

Install:
    py -3.12 -m pip install PySide6 requests numpy pyttsx3 sounddevice faster-whisper ^
        pyautogui pyperclip pygetwindow psutil send2trash
Ollama:
    ollama pull qwen2.5:3b        (optional, stronger: qwen2.5:7b-instruct-q4_K_M)
"""

import sys
import queue
import subprocess
import re
import webbrowser
import json
import os
import time
import math
import threading
import ctypes
import shutil
import gc
from dataclasses import dataclass
from collections import deque
from pathlib import Path
from urllib.parse import quote_plus

from agent.planner import parse_agent_plan
from agent.tool_registry import build_capability_registry
from agent.context import TaskContext
from agent.workflow import WorkflowStore
from agent.scheduler import DependencyScheduler
from vision.ocr import extract_text as extract_ocr_text
from browser.engine import browser_status, PlaywrightBrowser
from memory.settings_store import SettingsStore
from runtime.setup_checks import check_ollama, check_microphone, check_optional_dependencies
from runtime.performance import measure_performance, record_performance, timed
from runtime.resource_manager import resource_scheduler, memory_snapshot, process_usage
from runtime.model_router import route_model, HIGH_MODEL, LIGHT_MODEL
from runtime.model_manager import model_manager

import numpy as np
import requests
import pyttsx3
import sounddevice as sd
from faster_whisper import WhisperModel

from PySide6.QtCore import QThread, Signal, Qt, QTimer
from PySide6.QtGui import QPainter, QColor, QPen, QRadialGradient
from PySide6.QtWidgets import (
    QApplication,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QPushButton,
    QLineEdit,
    QLabel,
    QCheckBox,
    QComboBox,
    QFrame,
    QTextBrowser,
    QStackedWidget,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
)


OLLAMA_URL = "http://localhost:11434/api/chat"
MODEL_NAME = HIGH_MODEL


class OllamaRequestCancelled(RuntimeError):
    def __init__(self, message, cleanup_transferred=False):
        super().__init__(message)
        self.cleanup_transferred = cleanup_transferred


def _post_ollama_streaming(*args, cancelled, cleanup, **kwargs):
    payload = kwargs.get("json")
    if not isinstance(payload, dict):
        raise ValueError("A JSON payload is required for cancellable Ollama inference.")
    streaming_kwargs = dict(kwargs)
    streaming_payload = dict(payload)
    streaming_payload["stream"] = True
    streaming_kwargs["json"] = streaming_payload
    streaming_kwargs["stream"] = True
    request_timeout = streaming_kwargs.get("timeout", 180)
    if isinstance(request_timeout, (int, float)):
        streaming_kwargs["timeout"] = (min(5, request_timeout), request_timeout)

    finished = threading.Event()
    cancellation_handoff = threading.Event()
    cleanup_done = threading.Event()
    result = {"status_code": 0, "events": [], "error": None, "response": None}

    def run_request():
        response = None
        try:
            response = requests.post(*args, **streaming_kwargs)
            result["response"] = response
            result["status_code"] = getattr(response, "status_code", 0)
            response.raise_for_status()
            for line in response.iter_lines(decode_unicode=True):
                if cancelled():
                    raise OllamaRequestCancelled("Ollama inference was cancelled.")
                if not line:
                    continue
                if isinstance(line, bytes):
                    line = line.decode("utf-8")
                event = json.loads(line)
                if event.get("error"):
                    raise RuntimeError(str(event["error"]))
                result["events"].append(event)
        except Exception as error:
            result["error"] = error
        finally:
            if response is not None:
                try:
                    response.close()
                except Exception as error:
                    if result["error"] is None:
                        result["error"] = error
            if cancellation_handoff.is_set():
                try:
                    cleanup()
                finally:
                    cleanup_done.set()
            finished.set()

    worker = threading.Thread(target=run_request, name="ultron-ollama-inference", daemon=True)
    worker.start()
    while not finished.wait(0.1):
        if cancelled():
            cancellation_handoff.set()
            response = result.get("response")
            if response is not None:
                try:
                    response.close()
                except Exception:
                    pass
            worker.join(timeout=5)
            transferred = cleanup_done.is_set() or worker.is_alive()
            raise OllamaRequestCancelled(
                "Ollama inference was cancelled; the active request was closed."
                if not worker.is_alive()
                else "Ollama cancellation was requested; the active request is still shutting down.",
                cleanup_transferred=transferred,
            )
    if cancelled():
        raise OllamaRequestCancelled("Ollama inference was cancelled before its result was used.")
    if result["error"] is not None:
        raise result["error"]

    message = {"role": "assistant", "content": ""}
    metrics = {}
    for event in result["events"]:
        part = event.get("message", {})
        if isinstance(part, dict):
            message["content"] += str(part.get("content") or "")
        if event.get("done"):
            metrics = {
                key: value
                for key, value in event.items()
                if key != "message"
            }
    data = {"message": message}
    data.update(metrics)
    buffered = requests.Response()
    buffered.status_code = result["status_code"]
    buffered.url = args[0] if args else ""
    buffered._content = json.dumps(data).encode("utf-8")
    buffered.encoding = "utf-8"
    return buffered


def _post_ollama(stage, *args, **kwargs):
    started = time.perf_counter()
    cancelled = kwargs.pop("cancelled", lambda: False)
    payload = kwargs.get("json", {})
    model = payload.get("model", MODEL_NAME) if isinstance(payload, dict) else MODEL_NAME
    allowed, scheduling_error = resource_scheduler.begin("inference")
    if not allowed:
        raise RuntimeError(scheduling_error)
    inference_lock_acquired = False
    cleanup_transferred = False

    def cleanup_inference():
        try:
            if inference_lock_acquired:
                model_manager.end_inference()
        finally:
            resource_scheduler.end("inference")

    try:
        inference_lock_acquired, inference_error = model_manager.begin_inference(cancelled)
        if not inference_lock_acquired:
            raise RuntimeError(inference_error)
        requested_model = payload.get("model", MODEL_NAME) if isinstance(payload, dict) else MODEL_NAME
        prepared, prepare_error = model_manager.prepare_model(requested_model, cancelled=cancelled)
        if not prepared:
            raise RuntimeError(prepare_error)
        try:
            response = _post_ollama_streaming(
                *args,
                cancelled=cancelled,
                cleanup=cleanup_inference,
                **kwargs,
            )
        except OllamaRequestCancelled as error:
            cleanup_transferred = error.cleanup_transferred
            raise RuntimeError(str(error)) from error
    except Exception as error:
        record_performance(
            "ollama." + stage,
            time.perf_counter() - started,
            model=model,
            outcome="error",
            error_type=type(error).__name__,
        )
        raise
    finally:
        if not cleanup_transferred:
            cleanup_inference()

    metrics = {"model": model, "http_status": getattr(response, "status_code", 0)}
    try:
        data = response.json()
    except ValueError:
        data = {}
    if isinstance(data, dict):
        for source, target in (
            ("load_duration", "load_seconds"),
            ("prompt_eval_duration", "prompt_eval_seconds"),
            ("eval_duration", "generation_seconds"),
            ("total_duration", "ollama_total_seconds"),
        ):
            value = data.get(source)
            if isinstance(value, (int, float)):
                metrics[target] = round(value / 1_000_000_000, 4)
        for source, target in (
            ("prompt_eval_count", "input_token_count"),
            ("eval_count", "output_token_count"),
        ):
            value = data.get(source)
            if isinstance(value, int):
                metrics[target] = value
    record_performance("ollama." + stage, time.perf_counter() - started, **metrics)
    return response


def ultron_app_data_dir():
    if getattr(sys, "frozen", False):
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ULTRON AI"
    else:
        base = Path(__file__).resolve().parent / "memory"
    base.mkdir(parents=True, exist_ok=True)
    return base

SAMPLE_RATE = 16000
# "small" understands Urdu / Roman Urdu much better than "base". It still runs
# on 8 GB RAM with int8. If it feels too slow, change it back to "base".
WHISPER_MODEL_SIZE = "small"

SYSTEM_MESSAGE = (
    "Your name is ULTRON. You are a helpful desktop AI assistant. "
    "Reply clearly and concisely. The user may write English, Urdu, or Roman Urdu. "
    "Introduce yourself as ULTRON when appropriate. When asked about computer actions, "
    "do not claim you cannot control the computer; the application routes supported "
    "commands to local Python tools. If an action is not supported, explain that honestly."
)

AGENT_SYSTEM = (
    "Your name is ULTRON, a desktop assistant running on the user's Windows PC. "
    "The user may write English, Urdu, or Roman Urdu; reply in the user's language, briefly. "
    "You control the computer ONLY by calling the provided tools. Call a tool whenever the "
    "user asks for an action, and never say an action happened unless a tool result says so. "
    "For multi-step tasks call tools one after another (for example: open_app, then type_text). "
    "After the tools return, tell the user exactly what succeeded and what failed, based on the "
    "tool results. If no tool fits the request, say so honestly. "
    "Never invent file names or paths. If no location is given, use Desktop. "
    "To work inside an app you cannot see, first use list_controls to read its buttons, then click_element. "
    "To find something on the PC, use list_folder or search_files before acting on it. "
    "Dangerous tools ask the user for confirmation themselves; if the user declines, accept it and do not retry. "
    "If the request is unclear or a required detail is missing, ask one short clarifying question instead of guessing. "
    "For every request to create a new file or document, the exact filename is required. "
    "If the user has NOT explicitly supplied a filename for this task, ask what filename to use BEFORE creating anything. "
    "The document title, topic, or type is NOT permission to invent a filename. Do not reuse a filename from an earlier, separate task. "
    "If the user is answering your immediately preceding filename question, treat their answer as the filename. "
    "If no save location is specified, use Desktop. If a requested filename already exists, ask whether to use another name or overwrite; "
    "never overwrite without explicit permission. When overwriting is explicitly approved, use the overwrite option and create a backup. "
    "For document requests (applications, letters, reports, essays, proposals, CVs), use create_file with a precise content_request; "
    "never use type_text to type the instruction itself into Notepad. A document request means generate the actual finished document. "
    "When the user asks to open Notepad and write a document, create and save the document first, then open the saved file."
)

_whisper_model = None
_browser_engine = None
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def unload_whisper_model():
    global _whisper_model
    model = _whisper_model
    _whisper_model = None
    del model
    gc.collect()


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


ADMIN_HINT = (
    "Windows blocked this because that program runs as administrator and ULTRON does not. "
    "To control it: close ULTRON, open Command Prompt with 'Run as administrator', "
    "and start ULTRON again from there."
)


# --------------------------------------------------------------------------
# Window / GUI helpers
# --------------------------------------------------------------------------

def _norm(value):
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


_gw_module = None
_gw_checked = False


def _gw():
    """pygetwindow, or None if it is not installed."""
    global _gw_module, _gw_checked
    if not _gw_checked:
        _gw_checked = True
        try:
            import pygetwindow
            _gw_module = pygetwindow
        except Exception:
            _gw_module = None
    return _gw_module


def _find_windows(title_part):
    gw = _gw()
    if gw is None:
        return None
    want = _norm(title_part)
    if not want:
        return []
    found = []
    try:
        for window in gw.getAllWindows():
            title = (window.title or "").strip()
            # _norm removes spaces and invisible characters (Edge puts one in its title).
            if title and want in _norm(title):
                found.append(window)
    except Exception:
        return []
    return found


def wait_for_window(title_part, timeout=6.0):
    """True = window appeared, False = it did not, None = cannot check."""
    if _gw() is None:
        return None
    end = time.time() + timeout
    while time.time() < end:
        if _find_windows(title_part):
            return True
        time.sleep(0.3)
    return False


def focus_window(title_part):
    """True = now in front, False = could not, None = cannot check."""
    gw = _gw()
    if gw is None:
        return None
    windows = _find_windows(title_part)
    if not windows:
        return False
    target = windows[0]
    try:
        if target.isMinimized:
            target.restore()
        target.activate()
    except Exception:
        # pygetwindow often raises even when activation worked; verify below.
        pass
    time.sleep(0.35)
    try:
        active = gw.getActiveWindow()
        return bool(active) and _norm(title_part) in _norm(active.title or "")
    except Exception:
        return True


def get_gui():
    try:
        import pyautogui
        import pyperclip
    except ImportError:
        raise RuntimeError(
            "Windows control needs extra packages. Run in Command Prompt: "
            "py -3.12 -m pip install pyautogui pyperclip pygetwindow psutil send2trash"
        )
    pyautogui.PAUSE = 0.25
    pyautogui.FAILSAFE = True
    return pyautogui, pyperclip


def paste_text(text):
    """Type text through the clipboard, then restore the user's old clipboard."""
    pyautogui, pyperclip = get_gui()
    old = None
    try:
        old = pyperclip.paste()
    except Exception:
        pass
    pyperclip.copy(text)
    time.sleep(0.05)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(0.35)
    if old is not None:
        try:
            pyperclip.copy(old)
        except Exception:
            pass


ALLOWED_KEYS = {
    "enter", "tab", "esc", "backspace", "delete", "space",
    "up", "down", "left", "right", "home", "end", "pageup", "pagedown", "insert",
    "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10", "f11", "f12",
}
ALLOWED_MODIFIERS = {"ctrl", "shift", "alt"}


def validate_keys(keys):
    """Return a normalized key list or raise ValueError."""
    if isinstance(keys, str):
        keys = [part for part in re.split(r"[+\s]+", keys) if part]
    if not isinstance(keys, list) or not 1 <= len(keys) <= 3:
        raise ValueError("Provide 1 to 3 keys.")
    norm = [str(key).lower().strip() for key in keys]
    if len(norm) == 1:
        if norm[0] not in ALLOWED_KEYS:
            raise ValueError(f"That keyboard key is not allowed: {norm[0]}")
    else:
        valid = all(
            key in ALLOWED_MODIFIERS or key in ALLOWED_KEYS or (len(key) == 1 and key.isalnum())
            for key in norm
        )
        if not valid or "win" in norm:
            raise ValueError("That keyboard shortcut is not allowed.")
        if {"ctrl", "alt", "delete"}.issubset(set(norm)):
            raise ValueError("This system-level shortcut is blocked.")
    return norm


def is_risky_keys(norm):
    keys = set(norm)
    return bool(
        keys & {"delete", "backspace"}
        or {"alt", "f4"} <= keys
        or {"ctrl", "w"} <= keys
    )


def send_keys(norm):
    pyautogui, _ = get_gui()
    if len(norm) == 1:
        pyautogui.press(norm[0])
    else:
        pyautogui.hotkey(*norm)


# --------------------------------------------------------------------------
# App launching (Start Menu list is cached - PowerShell is slow)
# --------------------------------------------------------------------------

_start_apps_cache = None
_start_apps_lock = threading.Lock()


@timed("windows.start_menu_lookup")
def get_start_apps(refresh=False):
    global _start_apps_cache
    with _start_apps_lock:
        if _start_apps_cache is not None and not refresh:
            return _start_apps_cache
        apps = []
        try:
            result = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"],
                capture_output=True, text=True, timeout=25, creationflags=NO_WINDOW,
            )
            if result.returncode == 0 and result.stdout.strip():
                apps = json.loads(result.stdout)
                if isinstance(apps, dict):
                    apps = [apps]
        except Exception as error:
            print("Start apps lookup error:", error)
            apps = []
        if apps:
            _start_apps_cache = apps
        return apps


@timed("windows.app_lookup_launch")
def find_and_open_app(app_name):
    from difflib import SequenceMatcher

    requested = _norm(app_name)
    if not requested:
        return False

    browser_aliases = {
        "browser", "webbrowser", "internetbrowser", "defaultbrowser",
        "edge", "microsoftedge", "msedge",
    }
    if requested in browser_aliases:
        try:
            subprocess.Popen(["cmd", "/c", "start", "", "msedge"], creationflags=NO_WINDOW)
            return True
        except Exception as error:
            print("Browser launch error:", error)

    shell_locations = {
        "thispc": "shell:MyComputerFolder",
        "mycomputer": "shell:MyComputerFolder",
        "fileexplorer": "explorer.exe",
        "explorer": "explorer.exe",
        "recyclebin": "shell:RecycleBinFolder",
        "controlpanel": "control.exe",
    }
    if requested in shell_locations:
        try:
            target = shell_locations[requested]
            if target.startswith("shell:"):
                subprocess.Popen(["explorer.exe", target])
            else:
                subprocess.Popen([target])
            return True
        except Exception as error:
            print("Windows location launch error:", error)
            return False

    best_app, best_score = None, 0.0
    for app in get_start_apps():
        found_name = app.get("Name", "")
        app_id = app.get("AppID", "")
        if not found_name or not app_id:
            continue
        candidate = _norm(found_name)
        if candidate == requested:
            best_app, best_score = app, 1.0
            break
        score = SequenceMatcher(None, requested, candidate).ratio()
        if requested in candidate or candidate in requested:
            score = max(score, 0.85)
        if score > best_score:
            best_app, best_score = app, score

    if best_app and best_score >= 0.70:
        try:
            subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + best_app["AppID"]])
            return True
        except Exception as error:
            print("App launch error:", error)

    start_menu_dirs = [
        Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
        Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
    ]
    for folder in start_menu_dirs:
        if not folder.exists():
            continue
        for shortcut in folder.rglob("*.lnk"):
            if _norm(shortcut.stem) == requested:
                try:
                    os.startfile(str(shortcut))
                    return True
                except OSError:
                    pass
    return False


# --------------------------------------------------------------------------
# Fast local command parser (no LLM call needed for common commands)
# --------------------------------------------------------------------------

KNOWN_SITES = {
    "youtube": "youtube.com", "google": "google.com", "gmail": "mail.google.com",
    "facebook": "facebook.com", "instagram": "instagram.com", "twitter": "x.com",
    "x": "x.com", "github": "github.com", "whatsapp": "web.whatsapp.com",
    "linkedin": "linkedin.com", "wikipedia": "wikipedia.org", "chatgpt": "chatgpt.com",
    "amazon": "amazon.com", "netflix": "netflix.com", "reddit": "reddit.com",
    "daraz": "daraz.pk",
}
BROWSER_SUFFIX = re.compile(
    r"\s+(?:on|in|using|with|via)\s+(?:the\s+|my\s+)?(?:web\s+|internet\s+)?"
    r"(?:browser|edge|chrome|microsoft edge|google chrome)\s*[.!?]*$",
    re.IGNORECASE,
)


def is_compound_request(user_text):
    """Return true when a request contains two explicit operations."""
    low = re.sub(r"\s+", " ", (user_text or "").lower()).strip()
    separator = re.search(r"\b(?:and(?:\s+then)?|then|after that|followed by)\b", low)
    if separator:
        first_action = low[:separator.start()]
        second_action = low[separator.end():]
        action_verbs = (
            r"(?:open|launch|start|create|make|write|prepare|search|look up|find|locate|"
            r"save|type|summari[sz]e|read|edit|update|move|copy|delete|list|click|send)"
        )
        if re.search(r"\b" + action_verbs + r"\b", first_action) and re.search(
            r"\b" + action_verbs + r"\b", second_action
        ):
            return True
    return False


def quick_detect_intent(user_text):
    """Fast local command parser. Avoids an Ollama request for common actions."""
    text = user_text.strip()
    low = re.sub(r"\s+", " ", text.lower()).strip()

    if is_compound_request(text):
        return None

    # Document/file creation is handled by the AI agent so it can ask for missing details.

    if (
        re.search(r"\b(?:search|look up|find)\b", low)
        and re.search(r"\b(?:summari[sz]e|summary|brief)\b", low)
        and re.search(r"\b(?:browser|web|internet)\b", low)
    ):
        return None

    patterns = [
        r"^(?:please\s+)?(?:create|make)\s+(?:a\s+)?folder\s+(?:named|called)\s+(.+?)(?:\s+(?:on|in)\s+(.+))?$",
        r"^(?:please\s+)?(?:create|make)\s+(.+?)\s+folder(?:\s+(?:on|in)\s+(.+))?$",
    ]
    for pattern in patterns:
        m = re.match(pattern, text, re.IGNORECASE)
        if m:
            return {"action": "create_folder", "folder_name": m.group(1).strip(),
                    "location": (m.group(2) or "Desktop").strip()}

    m = re.match(r"^(?:(desktop|documents|downloads|pictures|music|videos)\s+par\s+)?(.+?)\s+(?:ka|ki)\s+folder\s+(?:bana\s+do|banao)$", low)
    if m:
        return {"action": "create_folder", "folder_name": m.group(2).strip(),
                "location": m.group(1) or "Desktop"}
    m = re.match(r"^folder\s+(.+?)\s+(?:bana\s+do|banao)(?:\s+(?:desktop|documents|downloads)\s+mein)?$", low)
    if m:
        loc = "Documents" if "documents" in low else "Downloads" if "downloads" in low else "Desktop"
        return {"action": "create_folder", "folder_name": m.group(1).strip(), "location": loc}

    browser_search = re.match(
        r"^(?:please\s+)?(?:open|launch|start)\s+(?:the\s+)?"
        r"(browser|web browser|internet browser|microsoft edge|edge|chrome|google chrome)"
        r"\s+and\s+(?:then\s+)?search\s+(?:(?:about|for|on)\s+)?(.+?)\s*[.!?]*$",
        text,
        re.IGNORECASE,
    )
    if browser_search:
        browser_name, search_query = browser_search.groups()
        search_url = "https://www.google.com/search?q=" + quote_plus(search_query.strip())
        is_edge = browser_name.lower() in {"browser", "web browser", "internet browser", "edge", "microsoft edge"}
        return {
            "action": "desktop_task",
            "steps": [
                {"type": "open_app", "target": "Microsoft Edge" if is_edge else "Google Chrome"},
                {"type": "wait", "seconds": 2},
                {"type": "hotkey", "keys": ["ctrl", "l"]},
                {"type": "type", "text": search_url},
                {"type": "press", "key": "enter"},
            ],
        }

    combined = re.sub(r"^\s*(?:please\s+)?(?:open|launch|start)\s+(?:the\s+)?notepad\s+(?:and\s+)?", "", text, flags=re.IGNORECASE)
    m = re.match(
        r"^(?:please\s+)?(?:create|make)\s+(?:a\s+)?(?:new\s+)?file\s+"
        r"(?:named\s+|called\s+)?([\w.-]+\.[a-z0-9]{1,8})\s+"
        r"(?:on|in|and)\s+(?:the\s+)?(?:desktop\s+)?"
        r"(?:and\s+)?(?:write|put|add)\s+(.+?)"
        r"(?:\s+inside\s+(?:that|the)\s+file)?[.!?]*$",
        combined, re.IGNORECASE
    )
    if m:
        name, request = m.groups()
        return {"action": "create_file", "file_name": name.strip(), "location": "Desktop",
                "content": "", "code_request": request.strip(" .,!?")}

    m = re.match(
        r"^(?:please\s+)?(?:create|make)\s+(?:a\s+)?(?:new\s+)?file\s+"
        r"(?:on|in)\s+(desktop|documents|downloads)\s*[,;]?\s*"
        r"(?:named\s+|called\s+)?([\w .-]+\.[a-z0-9]{1,8})"
        r"\s*[,;]?\s*(?:and\s+)?(?:write|put|add)\s+(.+?)\s*$",
        text, re.IGNORECASE
    )
    if m:
        location, name, request = m.groups()
        return {"action": "create_file", "file_name": name.strip(), "location": location.strip(),
                "content": "", "code_request": request.strip(" .,!?")}

    m = re.match(
        r"^(?:please\s+)?(?:create|make)\s+(?:a\s+)?(?:new\s+)?file\s+"
        r"([\w .-]+\.[a-z0-9]{1,8})\s+(?:on|in)\s+"
        r"(desktop|documents|downloads)\s*(?:and|,)\s*"
        r"(?:write|put|add)\s+(.+?)\s*$",
        text, re.IGNORECASE
    )
    if m:
        name, location, request = m.groups()
        return {"action": "create_file", "file_name": name.strip(), "location": location.strip(),
                "content": "", "code_request": request.strip(" .,!?")}

    ext_by_type = {"python": ".py", "cpp": ".cpp", "c++": ".cpp", "c": ".c", "java": ".java",
                   "html": ".html", "css": ".css", "javascript": ".js", "js": ".js",
                   "json": ".json", "csv": ".csv", "markdown": ".md"}

    m = re.match(r"^(?:please\s+)?(?:create|make)\s+(?:a\s+)?(?:[a-z+#]+\s+)?file\s+(?:named|called)\s+([\w.-]+)(?:\s+(?:on|in)\s+(.+))?$", text, re.IGNORECASE)
    if m:
        name = m.group(1)
        if not Path(name).suffix:
            name += ".txt"
        return {"action": "create_file", "file_name": name,
                "location": (m.group(2) or "Desktop").strip(), "content": ""}

    m = re.match(r"^([a-z+#]+)\s+ki\s+file\s+(?:banao|bana\s+do)\s+([\w.-]+)(?:\s+(?:desktop|documents|downloads)\s+(?:par|mein))?$", low)
    if m:
        name = m.group(2)
        if not Path(name).suffix:
            name += ext_by_type.get(m.group(1).lower(), ".txt")
        loc = "Documents" if "documents" in low else "Downloads" if "downloads" in low else "Desktop"
        return {"action": "create_file", "file_name": name, "location": loc, "content": ""}

    m = re.match(r"^(?:please\s+)?(?:create|make)\s+(?:a\s+)?([a-z+#]+)\s+file\s+(?:named\s+)?([\w.-]+)(?:\s+(?:on|in)\s+(.+))?$", text, re.IGNORECASE)
    if m:
        name = m.group(2)
        if not Path(name).suffix:
            name += ext_by_type.get(m.group(1).lower(), ".txt")
        return {"action": "create_file", "file_name": name,
                "location": (m.group(3) or "Desktop").strip(), "content": ""}

    m = re.match(
        r"^(?:please\s+)?(?:can you\s+)?(?:open|launch|start)\s+(?:the\s+)?"
        r"(.+?)\s+and\s+(?:then\s+)?(?:write|type)\s+(.+?)\s*[.!?]*$",
        text, re.IGNORECASE,
    )
    if m:
        app_name = m.group(1).strip(" \t.,!?")
        typed_text = m.group(2).strip()
        if app_name and typed_text:
            return {
                "action": "desktop_task",
                "steps": [
                    {"type": "open_app", "target": app_name},
                    {"type": "wait", "seconds": 2},
                    {"type": "type", "text": typed_text},
                ],
            }

    m = re.search(r"\b(?:open|launch|start|visit)\s+(https?://[^\s,!?]+|www\.[^\s,!?]+|[a-z0-9-]+\.(?:com|net|org|edu|gov|pk|io)(?:/[^\s,!?]*)?)", low)
    if m:
        return {"action": "open_website", "target": m.group(1).rstrip(".")}

    # "open youtube", "open youtube on browser", "open xyz in chrome" -> website
    m = re.match(r"^(?:please\s+)?(?:can you\s+)?(?:open|launch|start|visit|go to)\s+(?:the\s+)?(.+?)\s*[.!?]*$",
                 text, re.IGNORECASE)
    if m:
        name = m.group(1).strip()
        had_browser = bool(BROWSER_SUFFIX.search(name))
        name = BROWSER_SUFFIX.sub("", name).strip()
        key = re.sub(r"[^a-z0-9]", "", name.lower())
        if key in KNOWN_SITES:
            return {"action": "open_website", "target": KNOWN_SITES[key]}
        if had_browser and key:
            return {"action": "open_website", "target": key + ".com"}

    # Compound commands go to the tool-calling agent.
    if re.search(r"\b(?:and|then)\b.*\b(?:type|write|click|press|scroll|screenshot)\b", low):
        return None

    m = re.search(
        r"\b(?:open|launch|start)\s+(?:the\s+)?([a-z0-9 .+#-]+?)"
        r"(?=\s+(?:for me|please|and|then|to|in)\b|[?.!,]|$)",
        low,
    )
    if m:
        target = re.sub(r"\s+", " ", m.group(1).strip())
        if target and target not in {"it", "this", "that"}:
            if re.search(r"\.[a-z]{2,}(?:/|$)", target) or target.startswith(("http://", "https://")):
                return {"action": "open_website", "target": target}
            return {"action": "open_app", "target": target}

    m = re.match(r"^(?:please\s+)?(?:open|launch|start)\s+(.+?)\s*$", text, re.IGNORECASE)
    if m:
        target = m.group(1).strip()
        if re.search(r"\.[a-z]{2,}(?:/|$)", target.lower()) or target.lower().startswith(("http://", "https://")):
            return {"action": "open_website", "target": target}
        return {"action": "open_app", "target": target}
    m = re.match(r"^(.+?)\s+(?:open\s+kar\s+do|kholo|chala\s+do)$", low)
    if m:
        target = m.group(1).strip()
        site_key = re.sub(r"[^a-z0-9]", "", target.lower())
        if site_key in KNOWN_SITES:
            return {"action": "open_website", "target": KNOWN_SITES[site_key]}
        if "." in target:
            return {"action": "open_website", "target": target}
        return {"action": "open_app", "target": target}

    return None


# --------------------------------------------------------------------------
# Files and folders
# --------------------------------------------------------------------------

def known_folders():
    """Standard user folders. Falls back to OneDrive-redirected folders."""
    home = Path.home()
    result = {}
    for key, name in (("desktop", "Desktop"), ("documents", "Documents"), ("downloads", "Downloads"),
                      ("pictures", "Pictures"), ("music", "Music"), ("videos", "Videos")):
        candidates = [home / name, home / "OneDrive" / name]
        result[key] = next((p for p in candidates if p.is_dir()), home / name)
    result["document"] = result["documents"]
    return result


def resolve_base_path(location):
    key = re.sub(r"\s+", " ", str(location).lower()).strip()
    key = re.sub(r"\s+folder$", "", key)
    folders = known_folders()
    if key in folders:
        base = folders[key]
    else:
        match = re.fullmatch(r"([a-z])(?: drive)?", key)
        if not match:
            raise ValueError("Choose Desktop, Documents, Downloads, Pictures, Music, Videos, "
                             "or a drive such as D drive.")
        base = Path(f"{match.group(1).upper()}:\\")
    if not base.is_dir():
        raise ValueError(f"The location does not exist: {base}")
    return base


def resolve_user_file_path(file_name, location="Desktop"):
    """Resolve a file inside an approved user folder or drive root."""
    file_name = file_name.strip().strip('"').strip("'")
    if not file_name or Path(file_name).name != file_name or re.search(r'[<>:"/\\|?*]', file_name):
        raise ValueError("Please provide a file name, not an unsafe path.")
    return resolve_base_path(location) / file_name


TEXT_EXTENSIONS = {
    ".txt", ".py", ".cpp", ".c", ".h", ".hpp", ".java", ".js", ".ts", ".html", ".htm",
    ".css", ".json", ".csv", ".md", ".xml", ".yaml", ".yml", ".ini", ".log", ".sql",
    ".bat", ".cmd", ".ps1", ".sh", ".r", ".php", ".rb", ".go", ".rs", ".swift", ".kt",
    ".vue", ".jsx", ".tsx", ".toml", ".env", ".gitignore",
    ".docx", ".pdf", ".xlsx", ".pptx",
}


def _document_kind(request):
    """Return a likely prose document type, or an empty string for code/general text."""
    low = re.sub(r"\s+", " ", (request or "").lower()).strip()
    if re.search(r"\b(?:web|desktop|mobile|software|windows|android|ios)\s+application\b", low):
        return ""
    if re.search(r"\b(application|leave|permission|request letter|cover letter|letter to|letter for)\b", low):
        return "application"
    if re.search(r"\b(resume|curriculum vitae|\bcv\b)\b", low):
        return "resume"
    if re.search(r"\b(report|project report|research report)\b", low):
        return "report"
    if re.search(r"\b(proposal|business proposal)\b", low):
        return "proposal"
    if re.search(r"\b(essay|article|write-up)\b", low):
        return "essay"
    if re.search(r"\b(email|e-mail)\b", low):
        return "email"
    return ""


def _document_quality_check(content, request, kind):
    """Reject empty, obviously incomplete, or structurally weak prose documents."""
    plain = re.sub(r"\s+", " ", (content or "")).strip().lower()
    if len(plain) < 90:
        return False, "The generated document is too short to be a complete document."
    if re.search(r"^(here is|sure[,! ]|of course[,! ]|i have created|the following)", plain):
        return False, "The response contains assistant commentary instead of only document content."
    if kind == "application":
        has_subject = bool(re.search(r"\bsubject\s*:", plain))
        has_salutation = bool(re.search(r"\b(respected|dear)\b", plain))
        has_closing = bool(re.search(r"\b(yours (?:obediently|sincerely|faithfully)|sincerely|faithfully)\b", plain))
        if not (has_subject and has_salutation and has_closing):
            return False, "The application is missing a subject, formal salutation, or proper closing."
        request_low = (request or "").lower()
        if re.search(r"\b(home|personal work|urgent work)\b", request_low):
            if not re.search(r"\b(home|personal|urgent)\b", plain):
                return False, "The application does not clearly address the stated reason."
    return True, "Document structure passed basic checks."


@timed("document.generate_quality_check")
def generate_document_for_file(file_name, request, model_name=None, cancelled=lambda: False):
    """Generate a polished prose document with explicit structure and a quality gate."""
    kind = _document_kind(request)
    if not kind:
        raise ValueError("This request was not identified as a prose document.")

    school_context = bool(re.search(r"\b(student|school|college|class|teacher|principal|university)\b", request, re.IGNORECASE))
    if kind == "application":
        if school_context:
            format_rules = (
                "Use a formal student-to-school application format in this exact order: "
                "To, The Principal, [School/College Name]; Subject: a specific one-line subject; "
                "Respected Sir/Madam; a concise, polite body explaining the exact reason and requested leave/permission; "
                "a clear request for approval; Yours obediently; [Student Name], [Class/Section], [Date]. "
                "If duration is not specified, do not invent dates or duration; use [required date/duration] only if needed."
            )
        else:
            format_rules = (
                "Use a formal application/letter format: To, [Recipient/Designation]; Subject: a specific subject; "
                "Dear/Respected Sir or Madam; clear paragraphs explaining the exact request and reason; "
                "a polite closing; Yours sincerely; [Name]; [Date]. Use placeholders only for genuinely unknown details."
            )
    elif kind == "resume":
        format_rules = "Use a clean professional CV structure with contact placeholders, profile, education, skills, and experience/projects. Never invent qualifications or work history."
    elif kind == "report":
        format_rules = "Use a professional report structure with title, purpose, headings, findings, conclusion, and recommendations where relevant. Do not invent data. Mark missing facts as placeholders."
    elif kind == "proposal":
        format_rules = "Use a professional proposal structure: title, objective, background/problem, proposed solution, implementation, resources/timeline if known, expected outcomes, and conclusion. Do not invent figures."
    elif kind == "essay":
        format_rules = "Write a coherent, well-organized essay with a clear title, introduction, logically ordered body paragraphs, and conclusion. Stay on the exact requested topic."
    else:
        format_rules = "Use a clear professional email format with a specific subject, suitable greeting, concise body, clear request/action, and polite sign-off."

    prompt = (
        "You are a professional document writer and editor. Create the finished document, not advice about writing it.\n"
        f"DOCUMENT TYPE: {kind}\n"
        f"USER'S EXACT REQUEST: {request}\n\n"
        "NON-NEGOTIABLE QUALITY RULES:\n"
        "1. Understand the user's intended purpose. Do not reinterpret it as a different topic or object.\n"
        "2. Keep every paragraph relevant to the exact request. Never add unrelated explanations, stories, or claims.\n"
        "3. Use correct, natural, formal English unless another language is explicitly requested.\n"
        "4. Do not invent names, dates, school names, durations, facts, achievements, or evidence. Use clear placeholders for unknown personal details.\n"
        "5. Make the document complete, polished, concise, and ready for the user to personalize and submit.\n"
        f"6. REQUIRED FORMAT: {format_rules}\n"
        "7. Before answering, silently review grammar, relevance, completeness, formatting, and whether the document directly fulfils the request. Fix any weakness.\n"
        "Return ONLY the finished document text. No preface, no commentary, no Markdown code fences."
    )
    response = _post_ollama(
        "document_generation",
        OLLAMA_URL,
        json={"model": model_name or MODEL_NAME,
              "messages": [
                  {"role": "system", "content": "You are a professional document production engine. Follow the user's purpose exactly. Output only the final document."},
                  {"role": "user", "content": prompt}],
              "stream": False, "keep_alive": "10m",
              "options": {"temperature": 0.15, "num_ctx": 8192, "num_predict": 1800}},
        timeout=240,
        cancelled=cancelled,
    )
    response.raise_for_status()
    content = response.json()["message"]["content"].strip()
    content = re.sub(r"^```[\w+-]*\s*", "", content)
    content = re.sub(r"\s*```$", "", content)
    ok, reason = _document_quality_check(content, request, kind)
    if not ok:
        repair_prompt = (
            f"Improve the following {kind} so it fully follows the user's request and all required professional standards. "
            f"The quality check found: {reason} User request: {request}. "
            "Do not change the purpose, invent facts, or add unrelated content. Return only the complete corrected document.\n\n"
            f"DRAFT:\n{content}"
        )
        retry = _post_ollama(
            "document_repair",
            OLLAMA_URL,
            json={"model": model_name or MODEL_NAME,
                  "messages": [
                      {"role": "system", "content": "You are a strict professional editor. Return only the corrected final document."},
                      {"role": "user", "content": repair_prompt}],
                  "stream": False, "keep_alive": "10m",
                  "options": {"temperature": 0.1, "num_ctx": 8192, "num_predict": 1800}},
            timeout=240,
            cancelled=cancelled,
        )
        retry.raise_for_status()
        content = retry.json()["message"]["content"].strip()
        content = re.sub(r"^```[\w+-]*\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
        ok, reason = _document_quality_check(content, request, kind)
        if not ok:
            raise ValueError(f"The document did not pass quality checks: {reason} It was not saved.")
    if not content:
        raise ValueError("The AI returned empty document content. Nothing was saved.")
    return content


def generate_code_for_file(
    file_name,
    request,
    existing_content="",
    model_name=None,
    cancelled=lambda: False,
):
    """Generate a professional prose document or complete code, based on the request."""
    if not existing_content and _document_kind(request):
        return generate_document_for_file(
            file_name,
            request,
            model_name=model_name,
            cancelled=cancelled,
        )

    extension = Path(file_name).suffix.lower()
    format_instruction = {
        ".json": "Return strictly valid JSON only. Use double quotes, valid commas, no comments, no trailing commas, and no Markdown fences. Match the requested data structure. Do not add explanatory text.",
        ".csv": "Return valid CSV only. Use a single consistent header row when appropriate, quote fields containing commas/newlines, and keep every row the same number of columns. No Markdown fences.",
        ".xlsx": "Return a clean tabular dataset as CSV text. Include a header row and consistent columns. ULTRON will place this table into an Excel workbook. No prose outside the table.",
        ".pptx": "Return slide-ready content. Start each slide with '# Slide title', then concise bullet points. Keep one clear idea per slide.",
        ".docx": "Return a polished, well-structured document with a clear title/headings where appropriate and readable paragraphs. No assistant commentary.",
        ".pdf": "Return polished, well-structured document text with a clear title/headings where appropriate. No assistant commentary.",
    }.get(extension, "Return complete, accurate, well-structured file contents. Do not include assistant commentary.")
    prompt = (
        f"Create the complete contents for a {extension or 'text'} file named {file_name}.\n"
        f"User's exact request: {request}\n"
        "Understand the requested purpose precisely. Do not substitute a different topic, invent facts, or omit requested details. "
        "For code, produce complete, runnable, maintainable code. For documents, use professional structure and correct language.\n"
        f"FORMAT REQUIREMENTS: {format_instruction}\n"
        "Return ONLY file contents, with no introductory explanation or Markdown code fences."
    )
    if existing_content:
        prompt += "\n\nCURRENT FILE CONTENT:\n" + existing_content + "\n\nReturn the complete updated file, preserving unrelated functionality."
    try:
        response = _post_ollama(
            "code_generation",
            OLLAMA_URL,
            json={"model": model_name or MODEL_NAME,
                  "messages": [{"role": "system", "content": "You are a careful professional coding and writing assistant. Return only complete file contents."},
                               {"role": "user", "content": prompt}],
                  "stream": False, "keep_alive": "10m",
                  "options": {"temperature": 0.15, "num_ctx": 8192, "num_predict": 3000}},
            timeout=240,
            cancelled=cancelled,
        )
        response.raise_for_status()
        content = response.json()["message"]["content"].strip()
        content = re.sub(r"^```[\w+-]*\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
        if not content:
            raise ValueError("The AI returned empty content.")
        if extension == ".json":
            try:
                json.loads(content)
            except json.JSONDecodeError as parse_error:
                repair = _post_ollama(
                    "json_repair",
                    OLLAMA_URL,
                    json={"model": model_name or MODEL_NAME,
                          "messages": [
                              {"role": "system", "content": "Convert the input into strictly valid JSON. Return JSON only."},
                              {"role": "user", "content": f"Fix this JSON for the original request: {request}\n\nINPUT:\n{content}"}],
                          "stream": False, "options": {"temperature": 0.0, "num_ctx": 8192, "num_predict": 3000}},
                    timeout=240,
                    cancelled=cancelled,
                )
                repair.raise_for_status()
                content = repair.json()["message"]["content"].strip()
                content = re.sub(r"^```(?:json)?\s*", "", content, flags=re.IGNORECASE)
                content = re.sub(r"\s*```$", "", content)
                json.loads(content)
        return content
    except Exception as error:
        raise RuntimeError(f"Couldn't generate content with Ollama: {error}")


def create_folder(folder_name, location):
    """Create one folder in an approved user location or a drive root."""
    folder_name = folder_name.strip().strip('"').strip("'")
    if not folder_name:
        return False, "I need a folder name."
    if folder_name in {".", ".."} or re.search(r'[<>:"/\\|?*]', folder_name):
        return False, "That folder name contains invalid characters. Please use a simple folder name."
    try:
        base_path = resolve_base_path(location)
    except ValueError as error:
        return False, str(error)

    new_path = base_path / folder_name
    try:
        new_path.mkdir()
        if new_path.is_dir():
            return True, f"Folder created successfully: {new_path}"
        return False, "The folder command finished, but I couldn't verify the folder."
    except FileExistsError:
        return False, f"A folder or file with that name already exists: {new_path}"
    except PermissionError:
        return False, f"I don't have permission to create a folder here: {base_path}"
    except OSError as error:
        return False, f"Couldn't create the folder: {error}"


def _optional_package(module_name, install_name=None):
    try:
        return __import__(module_name)
    except ImportError as error:
        package = install_name or module_name
        raise RuntimeError(f"This format needs {package}. Install it with: py -3.12 -m pip install {package}") from error


def _read_any_file(path):
    """Read supported text and office formats into a loss-aware text representation."""
    ext = path.suffix.lower()
    if ext in TEXT_EXTENSIONS - {".docx", ".pdf", ".xlsx", ".pptx"}:
        return path.read_text(encoding="utf-8", errors="replace")
    if ext == ".docx":
        from docx import Document
        doc = Document(str(path))
        parts = [p.text for p in doc.paragraphs if p.text.strip()]
        for ti, table in enumerate(doc.tables, 1):
            parts.append(f"[TABLE {ti}]")
            parts.extend(" | ".join(cell.text.replace("\n", " ") for cell in row.cells) for row in table.rows)
        return "\n".join(parts)
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        return "\n\n".join((page.extract_text() or "") for page in reader.pages)
    if ext == ".xlsx":
        from openpyxl import load_workbook
        wb = load_workbook(str(path), data_only=False, read_only=True)
        out = []
        for ws in wb.worksheets:
            out.append(f"[SHEET: {ws.title}]")
            for row in ws.iter_rows(values_only=True):
                out.append("\t".join("" if v is None else str(v) for v in row))
        wb.close()
        return "\n".join(out)
    if ext == ".pptx":
        from pptx import Presentation
        prs = Presentation(str(path))
        out = []
        for i, slide in enumerate(prs.slides, 1):
            out.append(f"[SLIDE {i}]")
            for shape in slide.shapes:
                if getattr(shape, "has_text_frame", False) and shape.text.strip():
                    out.append(shape.text)
        return "\n".join(out)
    raise ValueError(f"Reading {ext or 'this file type'} is not supported.")


@timed("file.format_write")
def _write_any_file(path, content, create_new=True):
    """Write supported formats. Never overwrite an existing path during create."""
    ext = path.suffix.lower()
    if create_new and path.exists():
        raise FileExistsError(f"A file with that name already exists: {path}")
    if ext in TEXT_EXTENSIONS - {".docx", ".pdf", ".xlsx", ".pptx"}:
        if ext == ".json":
            parsed = json.loads(content)
            content = json.dumps(parsed, ensure_ascii=False, indent=2) + "\n"
        elif ext == ".csv":
            import csv, io
            rows = list(csv.reader(io.StringIO(content)))
            if not rows:
                raise ValueError("CSV content has no rows.")
            buf = io.StringIO(newline="")
            writer = csv.writer(buf)
            writer.writerows(rows)
            content = buf.getvalue()
        with path.open("x" if create_new else "w", encoding="utf-8", newline="") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        saved = path.read_text(encoding="utf-8")
        if saved.replace("\r\n", "\n") != content.replace("\r\n", "\n"):
            raise IOError("Saved text does not match generated content.")
        return
    if ext == ".docx":
        from docx import Document
        from docx.shared import Inches, Pt
        doc = Document()
        section = doc.sections[0]
        section.top_margin = Inches(0.75)
        section.bottom_margin = Inches(0.75)
        style = doc.styles["Normal"]
        style.font.name = "Aptos"
        style.font.size = Pt(11)
        for line in content.splitlines():
            t = line.strip()
            if not t:
                doc.add_paragraph()
            elif t.startswith("# "):
                doc.add_heading(t[2:], level=1)
            elif t.startswith("## "):
                doc.add_heading(t[3:], level=2)
            elif t.startswith("### "):
                doc.add_heading(t[4:], level=3)
            elif t.startswith(("- ", "* ")):
                doc.add_paragraph(t[2:], style="List Bullet")
            else:
                doc.add_paragraph(t)
        doc.save(str(path))
        return
    if ext == ".pdf":
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.enums import TA_LEFT, TA_CENTER
        from reportlab.lib.units import mm
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
        from xml.sax.saxutils import escape
        styles = getSampleStyleSheet()
        styles.add(ParagraphStyle(name="UltronTitle", parent=styles["Title"], alignment=TA_LEFT, spaceAfter=12))
        story = []
        for line in content.splitlines():
            t = line.strip()
            if not t:
                story.append(Spacer(1, 5))
            elif t.startswith("# "):
                story.append(Paragraph(escape(t[2:]), styles["UltronTitle"]))
            elif t.startswith("## "):
                story.append(Paragraph(escape(t[3:]), styles["Heading2"]))
            elif t.startswith("### "):
                story.append(Paragraph(escape(t[4:]), styles["Heading3"]))
            elif t.startswith(("- ", "* ")):
                story.append(Paragraph("&#8226; " + escape(t[2:]), styles["BodyText"]))
            else:
                story.append(Paragraph(escape(t), styles["BodyText"]))
            story.append(Spacer(1, 2))
        doc = SimpleDocTemplate(str(path), pagesize=A4, rightMargin=20*mm, leftMargin=20*mm,
                                topMargin=20*mm, bottomMargin=20*mm, title=path.stem)
        doc.build(story)
        return
    if ext == ".xlsx":
        from openpyxl import Workbook
        import csv, io
        wb = Workbook()
        ws = wb.active
        ws.title = "ULTRON Data"
        rows = list(csv.reader(io.StringIO(content)))
        if not rows:
            rows = [[line] for line in content.splitlines() if line.strip()]
        for row in rows:
            ws.append(row)
        ws.freeze_panes = "A2"
        if ws.max_row > 1 and ws.max_column > 0:
            ws.auto_filter.ref = ws.dimensions
        for col in ws.columns:
            letter = col[0].column_letter
            width = min(max(max((len(str(c.value or "")) for c in col), default=10) + 2, 12), 48)
            ws.column_dimensions[letter].width = width
        wb.save(str(path))
        return
    if ext == ".pptx":
        from pptx import Presentation
        from pptx.util import Inches, Pt
        prs = Presentation()
        chunks, current = [], []
        for line in content.splitlines():
            if line.strip().startswith("# ") and current:
                chunks.append(current); current = [line.strip()[2:]]
            else:
                current.append(line.strip())
        if current: chunks.append(current)
        if not chunks: chunks = [[path.stem, content]]
        for chunk in chunks:
            title = chunk[0] if chunk and chunk[0] else path.stem
            slide = prs.slides.add_slide(prs.slide_layouts[1])
            slide.shapes.title.text = title[:120]
            tf = slide.placeholders[1].text_frame
            tf.clear()
            for item in chunk[1:] or [""]:
                if not item: continue
                p = tf.add_paragraph()
                p.text = item.lstrip("-*• ")
                p.level = 1 if item.startswith(("-", "*", "•")) else 0
                p.font.size = Pt(20)
        prs.save(str(path))
        return
    raise ValueError(f"Creating {ext or 'this file type'} is not supported yet.")


@timed("file.create_verify")
def create_text_file(file_name, location, content=""):
    """Create and verify text, JSON, Word, PDF, Excel, CSV or PowerPoint files."""
    file_name = file_name.strip().strip('"').strip("'")
    if not file_name or Path(file_name).name != file_name or re.search(r'[<>:"/\\|?*]', file_name):
        return False, "Please provide a valid file name without path characters."
    suffix = Path(file_name).suffix.lower()
    if not suffix:
        file_name += ".txt"
        suffix = ".txt"
    supported = TEXT_EXTENSIONS
    if suffix not in supported:
        return False, f"Unsupported format: {suffix}. Supported formats include TXT, JSON, CSV, DOCX, PDF, XLSX, PPTX and common code files."
    try:
        base_path = resolve_base_path(location)
        path = base_path / file_name
        _write_any_file(path, content, create_new=True)
        if not path.is_file() or path.stat().st_size == 0:
            raise IOError("The output file is missing or empty after saving.")
        if suffix in {".docx", ".pdf", ".xlsx", ".pptx"}:
            # Re-open using the matching parser to catch corrupt Office/PDF output.
            _read_any_file(path)
        elif suffix == ".json":
            json.loads(path.read_text(encoding="utf-8"))
        elif suffix in {".txt", ".md", ".csv"}:
            if not path.read_text(encoding="utf-8").strip():
                raise IOError("The saved file is empty.")
        return True, f"File created and verified successfully: {path}"
    except FileExistsError as error:
        return False, str(error)
    except Exception as error:
        return False, f"Couldn't create/verify the file: {error}"


def apply_file_edit(
    file_name,
    location,
    edit_request,
    confirm,
    model_name=None,
    cancelled=lambda: False,
):
    """Read, AI-edit, back up, atomically replace, then verify a supported file."""
    try:
        if not edit_request.strip():
            return False, f"I need to know what you want me to change in {file_name}."
        if cancelled():
            return False, "File editing was cancelled before it started."
        file_path = resolve_user_file_path(file_name, location)
        if not file_path.is_file():
            return False, f"I couldn't find this file: {file_path}"
        if file_path.suffix.lower() not in TEXT_EXTENSIONS:
            return False, f"Editing {file_path.suffix} files is not supported."
        original = _read_any_file(file_path)
        updated = generate_code_for_file(
            file_path.name,
            edit_request,
            original,
            model_name=model_name,
            cancelled=cancelled,
        )
        if not updated.strip():
            return False, "The AI returned empty content. Original file was not changed."
        if cancelled():
            return False, "File editing was cancelled after generation; the original was not changed."
        if not confirm(f"ULTRON prepared changes for:\n{file_path}\n\nSave changes? A backup copy will be created first."):
            return False, "Changes cancelled. Your original file was not modified."
        backup = file_path.with_suffix(file_path.suffix + ".bak")
        if not backup.exists():
            shutil.copy2(file_path, backup)
        temp_path = file_path.with_name(file_path.stem + ".ultron_tmp" + file_path.suffix)
        if temp_path.exists(): temp_path.unlink()
        _write_any_file(temp_path, updated, create_new=True)
        # Validate the temp artifact before replacing the original.
        _read_any_file(temp_path)
        temp_path.replace(file_path)
        _read_any_file(file_path)
        return True, f"File updated and reopened successfully: {file_path}. Original backup: {backup}"
    except Exception as error:
        return False, f"Couldn't edit the file: {error}"


# --------------------------------------------------------------------------
# Tools for the tool-calling agent. Every tool returns (ok: bool, message: str)
# --------------------------------------------------------------------------

SETTINGS_PAGES = {
    "wifi": "ms-settings:network-wifi", "wi-fi": "ms-settings:network-wifi",
    "bluetooth": "ms-settings:bluetooth", "display": "ms-settings:display",
    "sound": "ms-settings:sound", "network": "ms-settings:network",
    "apps": "ms-settings:appsfeatures", "update": "ms-settings:windowsupdate",
    "windows update": "ms-settings:windowsupdate", "battery": "ms-settings:batterysaver",
    "privacy": "ms-settings:privacy", "personalization": "ms-settings:personalization",
    "notifications": "ms-settings:notifications", "storage": "ms-settings:storagesense",
    "default apps": "ms-settings:defaultapps", "settings": "ms-settings:",
}


def _str(args, key, default=""):
    value = args.get(key, default)
    return value.strip() if isinstance(value, str) else default


def tool_open_app(a, confirm):
    name = _str(a, "name")
    if not name:
        return False, "No app name was given."
    site_key = re.sub(r"[^a-z0-9]", "", BROWSER_SUFFIX.sub("", name).lower())
    if site_key in KNOWN_SITES:
        return tool_open_website({"url": KNOWN_SITES[site_key]}, confirm)
    if not find_and_open_app(name):
        return False, f"I couldn't find an app named '{name}' on this PC."
    seen = wait_for_window(name, 6)
    if seen is True:
        return True, f"Opened {name}; its window is on screen."
    if seen is False:
        return True, f"Launched {name}, but I could not confirm that its window appeared."
    return True, f"Launched {name} (window check unavailable: install pygetwindow)."


def tool_open_website(a, confirm):
    url = _str(a, "url")
    if not re.fullmatch(r"(?:https?://)?[a-zA-Z0-9.-]+(?:/[^\s]*)?", url):
        return False, "That website address was not valid."
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    webbrowser.open(url)
    return True, f"Opened {url} in the default browser."


def tool_search_web(a, confirm):
    query = _str(a, "query")
    if not query:
        return False, "No search query was given."
    webbrowser.open("https://www.google.com/search?q=" + quote_plus(query))
    return True, f"Opened a Google search for '{query}'."


def tool_create_folder(a, confirm):
    return create_folder(_str(a, "folder_name"), _str(a, "location", "Desktop") or "Desktop")


def tool_create_file(a, confirm, model_name=None, cancelled=lambda: False):
    """Create a file only with a user-provided name; overwrite only after explicit approval."""
    file_name = _str(a, "file_name")
    location = _str(a, "location", "Desktop") or "Desktop"
    request = _str(a, "content_request")
    overwrite = bool(a.get("overwrite", False))

    if not file_name:
        return False, (
            "A filename was not supplied. Ask the user what filename to use; "
            "do not invent one from the document title or type."
        )
    if not request:
        return False, "No content_request was supplied. Ask what content the user wants, if it is not clear."
    if cancelled():
        return False, "File creation was cancelled before content generation."

    try:
        base = resolve_base_path(location)
        target = resolve_user_file_path(file_name, location)
    except Exception as error:
        return False, f"Invalid file name or location: {error}"

    try:
        content = generate_code_for_file(
            target.name,
            request,
            model_name=model_name,
            cancelled=cancelled,
        )
        if not content.strip():
            return False, "The AI generated empty content. Nothing was saved."
        if cancelled():
            return False, "File creation was cancelled after generation; no file was saved."

        if not target.exists():
            return create_text_file(target.name, location, content)

        if not overwrite:
            return False, (
                f"A file with that name already exists: {target}. "
                "Ask the user whether to choose a different filename or explicitly overwrite this file. "
                "Do not retry with a guessed filename."
            )

        if not confirm(
            f"Overwrite this existing file? A timestamped backup will be created first.\\n{target}"
        ):
            return False, "Overwrite cancelled. The existing file was not changed."

        from datetime import datetime
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup = target.with_name(f"{target.stem}.backup_{stamp}{target.suffix}")
        temp = target.with_name(f"{target.stem}.ultron_tmp_{stamp}{target.suffix}")

        _write_any_file(temp, content, create_new=True)
        if not temp.is_file() or temp.stat().st_size == 0:
            raise IOError("Temporary replacement file is missing or empty.")
        _read_any_file(temp)
        shutil.copy2(target, backup)
        os.replace(temp, target)
        _read_any_file(target)
        return True, f"File overwritten and verified: {target}. Backup created: {backup}"
    except Exception as error:
        return False, f"Couldn't create/verify the file: {error}"


def tool_edit_file(a, confirm, model_name=None, cancelled=lambda: False):
    return apply_file_edit(_str(a, "file_name"), _str(a, "location", "Desktop") or "Desktop",
                           _str(a, "edit_request"), confirm,
                           model_name=model_name, cancelled=cancelled)


def tool_delete_file(a, confirm):
    try:
        from send2trash import send2trash
    except ImportError:
        return False, "Safe deletion needs: py -3.12 -m pip install send2trash"
    try:
        path = resolve_user_file_path(_str(a, "file_name"), _str(a, "location", "Desktop") or "Desktop")
    except ValueError as error:
        return False, str(error)
    if not path.is_file():
        return False, f"I couldn't find this file: {path}"
    if not confirm(f"Move this file to the Recycle Bin?\n{path}"):
        return False, "Deletion cancelled. The file was not touched."
    send2trash(str(path))
    return (not path.exists()), (f"Moved to the Recycle Bin: {path}" if not path.exists()
                                 else "The delete command ran but the file still exists.")


def tool_type_text(a, confirm):
    text = a.get("text", "")
    window = _str(a, "window")
    if not isinstance(text, str) or not text or len(text) > 4000:
        return False, "Text must be a non-empty string of up to 4,000 characters."
    if window and focus_window(window) is False:
        return False, f"I couldn't bring '{window}' to the front, so I did not type anything."
    paste_text(text)
    where = f"into {window}" if window else "into the active window"
    return True, f"Typed {len(text)} characters {where}."


def tool_press_keys(a, confirm):
    try:
        norm = validate_keys(a.get("keys", []))
    except ValueError as error:
        return False, str(error)
    if is_risky_keys(norm) and not confirm("Press " + "+".join(norm) + "? This may close a window or delete content."):
        return False, "Cancelled. No keys were pressed."
    send_keys(norm)
    return True, "Pressed " + "+".join(norm) + "."


def tool_scroll(a, confirm):
    amount = a.get("amount", -3)
    if not isinstance(amount, int) or not -10 <= amount <= 10:
        return False, "Scroll amount must be a whole number from -10 to 10."
    pyautogui, _ = get_gui()
    pyautogui.scroll(amount)
    return True, "Scrolled " + ("up." if amount > 0 else "down.")


def tool_mouse_action(a, confirm):
    action = _str(a, "action").lower()
    x = a.get("x")
    y = a.get("y")
    x2 = a.get("x2")
    y2 = a.get("y2")
    pyautogui, _ = get_gui()
    width, height = pyautogui.size()
    if action == "drag":
        if not all(isinstance(value, int) for value in (x, y, x2, y2)):
            return False, "Drag requires integer x, y, x2, and y2 coordinates."
        if not (0 <= x < width and 0 <= y < height and 0 <= x2 < width and 0 <= y2 < height):
            return False, "Drag coordinates are outside the screen."
        pyautogui.moveTo(x, y)
        pyautogui.dragTo(x2, y2, duration=0.45)
        return True, f"Dragged from {x},{y} to {x2},{y2}."
    if not isinstance(x, int) or not isinstance(y, int):
        return False, "Click actions require integer x and y coordinates."
    if not (0 <= x < width and 0 <= y < height):
        return False, "Click coordinates are outside the screen."
    if action == "left":
        pyautogui.click(x, y)
    elif action == "double":
        pyautogui.doubleClick(x, y)
    elif action == "right":
        pyautogui.rightClick(x, y)
    else:
        return False, "Mouse action must be left, double, right, or drag."
    return True, f"Performed {action} mouse action at {x},{y}."


def tool_active_window(a, confirm):
    gw = _gw()
    if gw is None:
        return False, "Active-window detection needs pygetwindow."
    try:
        active = gw.getActiveWindow()
    except Exception as error:
        return False, f"Could not detect the active window: {error}"
    if not active:
        return False, "No active window was detected."
    return True, f"Active window: {active.title or '(untitled)'}"


def tool_read_visible_text(a, confirm):
    title = _str(a, "window")
    try:
        win = _uia_window(title) if title else None
    except RuntimeError as error:
        return False, str(error)
    items = []
    if win is not None:
        controls = win.descendants()
    else:
        gw = _gw()
        if gw is None:
            return False, "Visible-text reading needs pygetwindow and pywinauto."
        try:
            active = gw.getActiveWindow()
        except Exception as error:
            return False, f"Could not detect the active window: {error}"
        if not active:
            return False, "No active window was detected."
        from pywinauto import Desktop
        try:
            win = next(
                (window for window in Desktop(backend="uia").windows()
                 if window.window_text() == active.title),
                None,
            )
        except Exception as error:
            return False, f"Could not inspect the active window: {error}"
        if win is None:
            return False, f"Could not find UI Automation window: {active.title}"
        controls = win.descendants()

    for control in controls:
        try:
            name = (control.element_info.name or "").strip()
            kind = control.element_info.control_type or ""
        except Exception:
            continue
        if name:
            items.append(f"{kind}: {name}" if kind else name)
        if len(items) >= 100:
            break
    if not items:
        return True, "No readable visible text or control names were detected."
    return True, "Visible text/control names:\n" + "\n".join(items)


def tool_screen_ocr(a, confirm):
    pyautogui, _ = get_gui()
    image = pyautogui.screenshot()
    return extract_ocr_text(image)


def tool_browser_action(a, confirm, cancelled=lambda: False):
    global _browser_engine
    action = _str(a, "action").lower()
    value = _str(a, "value")
    if cancelled():
        return False, "Browser operation was cancelled before it started."
    status = browser_status()
    if action in {"navigate", "search", "extract_text", "click_text", "fill", "upload", "download",
                  "new_tab", "close_tab", "scroll"} and status.available:
        try:
            if _browser_engine is None:
                _browser_engine = PlaywrightBrowser(headless=False)
        except Exception as error:
            return False, str(error)
    elif action in {"navigate", "search", "extract_text", "click_text", "fill", "upload", "download",
                    "new_tab", "close_tab", "scroll"}:
        if action == "search":
            return False, (
                "Browser search could not start because Playwright is unavailable. "
                "No search was completed and no result content was extracted. " + status.message
            )
        if action in {"extract_text", "click_text", "fill", "upload", "download"}:
            return False, status.message

    if _browser_engine is not None:
        try:
            if action == "navigate":
                url = value if value.startswith(("http://", "https://")) else "https://" + value
                return True, _browser_engine.navigate(url, cancelled=cancelled)
            if action == "search":
                if not value:
                    return False, "Browser search needs a query."
                result = _browser_engine.search(value, cancelled=cancelled)
                if not _search_result_is_usable(result):
                    return False, result
                return True, result
            if action == "extract_text":
                return True, _browser_engine.visible_text(cancelled=cancelled)
            if action == "click_text":
                if not value:
                    return False, "Visible link text is required."
                return True, _browser_engine.click_text(value)
            if action == "fill":
                selector = _str(a, "selector")
                if not selector or not value:
                    return False, "Fill requires a CSS selector and value."
                return True, _browser_engine.fill(selector, value)
            if action == "upload":
                if not confirm("Upload this local test file to the active browser page?"):
                    return False, "Browser upload cancelled."
                file_name = _str(a, "file_name")
                location = _str(a, "location", "Desktop") or "Desktop"
                try:
                    file_path = resolve_user_file_path(file_name, location)
                except Exception as error:
                    return False, str(error)
                if not file_path.is_file():
                    return False, f"Upload file not found: {file_path}"
                selector = _str(a, "selector")
                if not selector:
                    return False, "Upload requires a file input CSS selector."
                return True, _browser_engine.upload(selector, str(file_path))
            if action == "download":
                if not confirm("Download the selected permitted file through the browser?"):
                    return False, "Browser download cancelled."
                save_dir = _str(a, "save_dir")
                if not save_dir:
                    save_dir = str(Path(__file__).resolve().parent / "tests" / "downloads")
                return True, _browser_engine.download(value, save_dir)
            if action == "new_tab":
                return True, _browser_engine.new_tab()
            if action == "close_tab":
                return True, _browser_engine.close_tab()
            if action == "scroll":
                amount = a.get("amount", -3)
                if not isinstance(amount, int) or not -10 <= amount <= 10:
                    return False, "Browser scroll amount must be from -10 to 10."
                return True, _browser_engine.scroll(amount)
            if action == "close_browser":
                _browser_engine.close()
                _browser_engine = None
                return True, "Closed the Playwright browser."
        except Exception as error:
            if cancelled() and _browser_engine is not None:
                try:
                    _browser_engine.close()
                finally:
                    _browser_engine = None
            return False, f"Browser automation failed: {error}"

    pyautogui, _ = get_gui()
    keys = {
        "back": ["alt", "left"],
        "forward": ["alt", "right"],
        "new_tab": ["ctrl", "t"],
        "close_tab": ["ctrl", "w"],
    }
    if action in keys:
        pyautogui.hotkey(*keys[action])
        return True, f"Sent browser action: {action}."
    if action == "navigate":
        if not re.fullmatch(r"(?:https?://)?[a-zA-Z0-9.-]+(?:/[^\s]*)?", value):
            return False, "Browser navigation needs a valid URL."
        url = value if value.startswith(("http://", "https://")) else "https://" + value
        pyautogui.hotkey("ctrl", "l")
        paste_text(url)
        pyautogui.press("enter")
        return True, f"Navigated to {url}. Verify the page title or visible content."
    if action == "search":
        if not value:
            return False, "Browser search needs a query."
        url = "https://www.google.com/search?q=" + quote_plus(value)
        pyautogui.hotkey("ctrl", "l")
        paste_text(url)
        pyautogui.press("enter")
        return True, f"Opened a Google search for '{value}'. Verify the results page."
    if action == "scroll":
        amount = a.get("amount", -3)
        if not isinstance(amount, int) or not -10 <= amount <= 10:
            return False, "Browser scroll amount must be from -10 to 10."
        pyautogui.scroll(amount)
        return True, "Scrolled the browser page " + ("up" if amount > 0 else "down") + "."
    return False, "Browser action must be navigate, search, back, forward, new_tab, close_tab, or scroll."


def tool_take_screenshot(a, confirm):
    pyautogui, _ = get_gui()
    location = _str(a, "location", "Pictures") or "Pictures"
    subfolder = _str(a, "subfolder", "ULTRON_Screenshots")
    if subfolder and (subfolder in {".", ".."} or re.search(r'[<>:"/\\|?*]', subfolder)):
        return False, "The screenshot subfolder contains invalid path characters."
    try:
        base = resolve_base_path(location)
    except ValueError as error:
        return False, str(error)
    folder = base / subfolder if subfolder else base
    folder.mkdir(parents=True, exist_ok=True)
    from datetime import datetime
    image_path = folder / f"Screenshot_{datetime.now():%Y%m%d_%H%M%S}.png"
    pyautogui.screenshot().save(str(image_path))
    return image_path.is_file(), (f"Screenshot saved: {image_path}" if image_path.is_file()
                                  else "The screenshot file was not created.")


def tool_list_windows(a, confirm):
    if _gw() is None:
        return False, "Window listing needs: py -3.12 -m pip install pygetwindow"
    titles = []
    for window in _gw().getAllWindows():
        title = (window.title or "").strip()
        if title and title not in titles:
            titles.append(title)
    return True, "Open windows: " + "; ".join(titles[:25]) if titles else "No open windows were found."


def tool_focus_window(a, confirm):
    title = _str(a, "title")
    result = focus_window(title)
    if result is None:
        return False, "Window control needs: py -3.12 -m pip install pygetwindow"
    return result, (f"Brought '{title}' to the front." if result else f"I couldn't bring '{title}' to the front.")


def tool_close_window(a, confirm):
    title = _str(a, "title")
    windows = _find_windows(title)
    if windows is None:
        return False, "Window control needs: py -3.12 -m pip install pygetwindow"
    if not windows:
        return False, f"I couldn't find a window matching '{title}'."
    if not confirm(f"Close the window '{windows[0].title}'? Unsaved work may be lost."):
        return False, "Cancelled. The window was not closed."
    error_text = ""
    try:
        windows[0].close()
    except Exception as error:
        error_text = str(error)
    time.sleep(1.0)
    if not _find_windows(title):
        return True, "Window closed."
    if not is_admin():
        detail = f" ({error_text})" if error_text else ""
        return False, f"I could not close '{title}'{detail}. " + ADMIN_HINT
    return False, ("I sent the close command, but the window is still open "
                   "(it may be asking to save). " + (error_text or ""))


def tool_set_volume(a, confirm):
    action = _str(a, "action").lower()
    steps = a.get("steps", 5)
    steps = steps if isinstance(steps, int) and 1 <= steps <= 25 else 5
    keys = {"up": "volumeup", "down": "volumedown", "mute": "volumemute"}
    if action not in keys:
        return False, "Volume action must be up, down, or mute."
    pyautogui, _ = get_gui()
    count = 1 if action == "mute" else steps
    for _ in range(count):
        pyautogui.press(keys[action])
    return True, f"Sent volume {action}" + ("" if action == "mute" else f" x{count} (about {count * 2}%)") + \
        ". I cannot read the exact volume level back."


def tool_open_settings(a, confirm):
    page = _str(a, "page").lower() or "settings"
    uri = SETTINGS_PAGES.get(page)
    if not uri:
        return False, "Known settings pages: " + ", ".join(sorted(SETTINGS_PAGES))
    os.startfile(uri)
    return True, f"Opened Windows Settings: {page}."


def tool_system_info(a, confirm):
    try:
        import psutil
    except ImportError:
        return False, "System info needs: py -3.12 -m pip install psutil"
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\")
    parts = [
        f"CPU {psutil.cpu_percent(interval=0.5):.0f}%",
        f"RAM {mem.percent:.0f}% used ({mem.used / 1e9:.1f} of {mem.total / 1e9:.1f} GB)",
        f"Disk {disk.percent:.0f}% used ({disk.free / 1e9:.0f} GB free)",
    ]
    battery = psutil.sensors_battery()
    if battery:
        parts.append(f"Battery {battery.percent:.0f}% ({'charging' if battery.power_plugged else 'on battery'})")
    return True, "; ".join(parts)


def tool_lock_pc(a, confirm):
    if not confirm("Lock this PC now?"):
        return False, "Cancelled. The PC was not locked."
    ctypes.windll.user32.LockWorkStation()
    return True, "Sent the lock command."


def _tool(name, description, properties=None, required=None):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties or {}, "required": required or []}}}


_S = {"type": "string"}
TOOLS = [
    _tool("open_app", "Open an installed Windows app (Notepad, Calculator, Word, Chrome, File Explorer, ...).",
          {"name": _S}, ["name"]),
    _tool("open_website", "Open a website address in the default browser.", {"url": _S}, ["url"]),
    _tool("search_web", "Search Google in the default browser.", {"query": _S}, ["query"]),
    _tool("create_folder", "Create a folder. location: Desktop, Documents, Downloads, Pictures, Music, Videos or a drive like D drive.",
          {"folder_name": _S, "location": _S}, ["folder_name"]),
    _tool("create_file", "Create TXT, JSON, CSV, DOCX, PDF, XLSX, PPTX or code files. For an obvious document type, use a safe descriptive filename (for example Leave_Application.docx); otherwise ask if the filename is essential. Never overwrite an existing file without explicit approval. Generate complete contents in content_request.",
          {"file_name": _S, "location": _S, "content_request": _S, "overwrite": {"type": "boolean"}}, []),
    _tool("edit_file", "Read and edit supported text, JSON, CSV, DOCX, PDF, XLSX and PPTX files; confirm before saving and preserve a backup.",
          {"file_name": _S, "location": _S, "edit_request": _S}, ["file_name", "edit_request"]),
    _tool("delete_file", "Move a file to the Recycle Bin (asks the user to confirm).",
          {"file_name": _S, "location": _S}, ["file_name"]),
    _tool("type_text", "Type text into a window. Optionally give part of the window title to focus first.",
          {"text": _S, "window": _S}, ["text"]),
    _tool("press_keys", "Press a key or shortcut, e.g. ['enter'] or ['ctrl','s'].",
          {"keys": {"type": "array", "items": _S}}, ["keys"]),
    _tool("scroll", "Scroll the active window. Positive = up, negative = down (-10 to 10).",
          {"amount": {"type": "integer"}}, ["amount"]),
    _tool("mouse_action", "Perform a left, right, double, or drag mouse action using validated screen coordinates.",
          {"action": {"type": "string", "enum": ["left", "right", "double", "drag"]},
           "x": {"type": "integer"}, "y": {"type": "integer"},
           "x2": {"type": "integer"}, "y2": {"type": "integer"}}, ["action"]),
    _tool("active_window", "Report the title of the currently active window."),
    _tool("read_visible_text", "Read visible control names and text through Windows UI Automation.",
          {"window": _S}, []),
    _tool("screen_ocr", "Capture and locally OCR the visible screen."),
    _tool("browser_action", "Navigate, search, manage tabs, or scroll in the active browser.",
          {"action": {"type": "string",
                      "enum": ["navigate", "search", "back", "forward", "new_tab", "close_tab", "scroll",
                               "extract_text", "click_text", "fill", "upload", "download", "close_browser"]},
           "value": _S, "amount": {"type": "integer"}, "selector": _S,
           "file_name": _S, "location": _S, "save_dir": _S}, ["action"]),
    _tool("take_screenshot", "Take a screenshot and save it to a standard Windows location.",
          {"location": _S, "subfolder": _S}, []),
    _tool("list_windows", "List the titles of open windows."),
    _tool("focus_window", "Bring a window to the front by part of its title.", {"title": _S}, ["title"]),
    _tool("close_window", "Close a window by part of its title (asks the user to confirm).", {"title": _S}, ["title"]),
    _tool("set_volume", "Change the system volume.",
          {"action": {"type": "string", "enum": ["up", "down", "mute"]}, "steps": {"type": "integer"}}, ["action"]),
    _tool("open_settings", "Open a Windows Settings page: wifi, bluetooth, display, sound, network, apps, update, battery, privacy, storage.",
          {"page": _S}, ["page"]),
    _tool("system_info", "Report CPU, RAM, disk and battery status."),
    _tool("lock_pc", "Lock the computer (asks the user to confirm)."),
]

REGISTRY = {
    "open_app": tool_open_app, "open_website": tool_open_website, "search_web": tool_search_web,
    "create_folder": tool_create_folder, "create_file": tool_create_file,
    "edit_file": tool_edit_file, "delete_file": tool_delete_file,
    "type_text": tool_type_text, "press_keys": tool_press_keys, "scroll": tool_scroll,
    "take_screenshot": tool_take_screenshot, "list_windows": tool_list_windows,
    "focus_window": tool_focus_window, "close_window": tool_close_window,
    "set_volume": tool_set_volume, "open_settings": tool_open_settings,
    "system_info": tool_system_info, "lock_pc": tool_lock_pc,
    "mouse_action": tool_mouse_action, "active_window": tool_active_window,
    "read_visible_text": tool_read_visible_text, "screen_ocr": tool_screen_ocr,
    "browser_action": tool_browser_action,
}


# --------------------------------------------------------------------------
# Extended tools: files, processes, UI automation, power, shell
# --------------------------------------------------------------------------

BLOCKED_COMMAND_PATTERNS = [
    r"\bformat\s+[a-z]:", r"\bdiskpart\b", r"\bbcdedit\b", r"\bcipher\s+/w", r"\breg\s+delete\b",
    r"\bvssadmin\b", r"set-executionpolicy", r"\bmkfs\b", r"\bsfc\b.*\/scannow.*\bdel\b",
    r"remove-item\b.*-recurse.*\b[a-z]:\\\s*$", r"\brd\s+/s\b.*\b[a-z]:\\\s*$", r"\bdel\s+/[fsq].*\b[a-z]:\\",
    r"\b(taskkill|stop-process)\b", r"\bremove-item\b", r"\binvoke-expression\b|\biex\b",
    r"\bpip\s+install\b", r"\bnpm\s+(install|publish)\b", r"\b(winget|choco|apt-get|dnf|yum)\s+(install|upgrade)\b",
    r"\bgit\s+(clone|reset\s+--hard|clean\s+-f)\b",
    # ULTRON is an offline agent: block anything that downloads from the internet.
    r"\bcurl\b", r"\bwget\b", r"invoke-webrequest", r"\biwr\b", r"invoke-restmethod", r"downloadstring",
    r"downloadfile", r"start-bitstransfer",
]
PROTECTED_PROCESSES = {
    "system", "registry", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe",
    "lsass.exe", "svchost.exe", "explorer.exe", "dwm.exe", "fontdrvhost.exe",
}


def _path(a):
    return resolve_user_file_path(_str(a, "file_name"), _str(a, "location", "Desktop") or "Desktop")


def tool_read_file(a, confirm):
    path = _path(a)
    if not path.is_file():
        return False, f"I couldn't find this file: {path}"
    try:
        content = _read_any_file(path)
        note = f"\n[truncated: extracted {len(content)} characters]" if len(content) > 5000 else ""
        return True, f"Contents of {path.name}:\n{content[:5000]}{note}"
    except Exception as error:
        return False, f"Couldn't read {path.name}: {error}"


def tool_list_folder(a, confirm):
    base = resolve_base_path(_str(a, "location", "Desktop") or "Desktop")
    sub = _str(a, "subfolder")
    target = base
    if sub:
        target = (base / sub).resolve()
        if target != base.resolve() and base.resolve() not in target.parents:
            return False, "That subfolder is outside the chosen location."
    if not target.is_dir():
        return False, f"Folder not found: {target}"
    entries = sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
    if not entries:
        return True, f"{target} is empty."
    names = [("[folder] " if p.is_dir() else "") + p.name for p in entries[:60]]
    more = f" (+{len(entries) - 60} more)" if len(entries) > 60 else ""
    return True, f"{target} has {len(entries)} items{more}: " + "; ".join(names)


def tool_search_files(a, confirm):
    query = _str(a, "query").casefold()
    if not query:
        return False, "No search text was given."
    base = resolve_base_path(_str(a, "location", "Documents") or "Documents")
    end = time.time() + 12
    hits = []
    for current, dirs, files in os.walk(base):
        for name in dirs + files:
            if query in name.casefold():
                hits.append(os.path.join(current, name))
                if len(hits) >= 20:
                    break
        if len(hits) >= 20 or time.time() > end:
            break
    if not hits:
        return True, f"No items matching '{query}' were found in {base} (searched up to 12 seconds)."
    return True, f"Found {len(hits)} match(es):\n" + "\n".join(hits)


def tool_open_path(a, confirm):
    path = _path(a)
    if not path.exists():
        return False, f"I couldn't find: {path}"
    os.startfile(str(path))
    return True, f"Opened {path} with its default program."


def _destination(a, src):
    dest_dir = resolve_base_path(_str(a, "dest_location") or "Desktop")
    new_name = _str(a, "new_name") or src.name
    if Path(new_name).name != new_name or re.search(r'[<>:"/\\|?*]', new_name):
        raise ValueError("The new name contains invalid characters.")
    return dest_dir / new_name


def tool_move_file(a, confirm):
    src = _path(a)
    if not src.exists():
        return False, f"I couldn't find: {src}"
    dest = _destination(a, src)
    if dest.exists():
        return False, f"{dest} already exists. I did not overwrite it."
    if not confirm(f"Move\n{src}\nto\n{dest}?"):
        return False, "Cancelled. Nothing was moved."
    shutil.move(str(src), str(dest))
    ok = dest.exists() and not src.exists()
    return ok, f"Moved to {dest}" if ok else "The move command ran but I could not verify the result."


def tool_copy_file(a, confirm):
    src = _path(a)
    if not src.exists():
        return False, f"I couldn't find: {src}"
    dest = _destination(a, src)
    if dest.exists():
        return False, f"{dest} already exists. I did not overwrite it."
    if src.is_dir():
        shutil.copytree(str(src), str(dest))
    else:
        shutil.copy2(str(src), str(dest))
    return dest.exists(), f"Copied to {dest}" if dest.exists() else "The copy could not be verified."


def tool_rename_file(a, confirm):
    src = _path(a)
    if not src.exists():
        return False, f"I couldn't find: {src}"
    new_name = _str(a, "new_name")
    if not new_name or Path(new_name).name != new_name or re.search(r'[<>:"/\\|?*]', new_name):
        return False, "I need a simple new name without path characters."
    dest = src.with_name(new_name)
    if dest.exists():
        return False, f"{dest} already exists. I did not overwrite it."
    src.rename(dest)
    return dest.exists(), f"Renamed to {dest.name}" if dest.exists() else "The rename could not be verified."


def tool_run_command(a, confirm):
    command = _str(a, "command")
    shell = _str(a, "shell", "powershell").lower()
    if not command or len(command) > 1000:
        return False, "Provide a command of up to 1,000 characters."
    for pattern in BLOCKED_COMMAND_PATTERNS:
        if re.search(pattern, command, re.IGNORECASE):
            return False, "That command is blocked for safety (destructive or internet-downloading)."
    if not confirm(f"Run this {shell} command?\n\n{command}"):
        return False, "Cancelled. The command was not run."
    args = ["cmd", "/c", command] if shell == "cmd" else ["powershell", "-NoProfile", "-Command", command]
    result = subprocess.run(args, capture_output=True, text=True, timeout=30,
                            creationflags=NO_WINDOW, cwd=str(Path.home()))
    out = (result.stdout or "").strip()
    err = (result.stderr or "").strip()
    text = out[:1500] + (("\n[errors] " + err[:500]) if err else "")
    return result.returncode == 0, f"Exit code {result.returncode}. " + (text or "(no output)")


def tool_list_processes(a, confirm):
    try:
        import psutil
    except ImportError:
        return False, "Process tools need: py -3.12 -m pip install psutil"
    usage = {}
    for proc in psutil.process_iter(["name", "memory_info"]):
        try:
            usage[proc.info["name"]] = usage.get(proc.info["name"], 0) + proc.info["memory_info"].rss
        except Exception:
            continue
    top = sorted(usage.items(), key=lambda item: item[1], reverse=True)[:10]
    return True, "Top programs by memory: " + "; ".join(f"{n} {m / 1e6:.0f} MB" for n, m in top)


def tool_kill_process(a, confirm):
    try:
        import psutil
    except ImportError:
        return False, "Process tools need: py -3.12 -m pip install psutil"
    name = _str(a, "name").lower()
    if not name:
        return False, "No process name was given."
    if not name.endswith(".exe"):
        name += ".exe"
    if name in PROTECTED_PROCESSES:
        return False, f"{name} is a protected Windows process. I will not stop it."
    matches = [p for p in psutil.process_iter(["name"])
               if (p.info["name"] or "").lower() == name and p.pid != os.getpid()]
    if not matches:
        return False, f"No running process named {name} was found."
    if not confirm(f"Stop {len(matches)} process(es) named {name}? Unsaved work will be lost."):
        return False, "Cancelled. Nothing was stopped."
    denied = False
    for proc in matches:
        try:
            proc.terminate()
        except psutil.AccessDenied:
            denied = True
        except Exception:
            pass
    time.sleep(1.0)
    left = sum(1 for p in matches if p.is_running())
    message = f"Stopped {len(matches) - left} of {len(matches)} {name} process(es)."
    if left and denied and not is_admin():
        message += " " + ADMIN_HINT
    return left == 0, message


def tool_clipboard_get(a, confirm):
    _, pyperclip = get_gui()
    text = pyperclip.paste() or ""
    return True, ("Clipboard contains: " + text[:1500]) if text else "The clipboard is empty."


def tool_clipboard_set(a, confirm):
    text = a.get("text", "")
    if not isinstance(text, str) or not text or len(text) > 4000:
        return False, "Text must be a non-empty string of up to 4,000 characters."
    _, pyperclip = get_gui()
    pyperclip.copy(text)
    return True, f"Copied {len(text)} characters to the clipboard."


def tool_window_action(a, confirm):
    title, action = _str(a, "title"), _str(a, "action").lower()
    windows = _find_windows(title)
    if windows is None:
        return False, "Window control needs: py -3.12 -m pip install pygetwindow"
    if not windows:
        return False, f"I couldn't find a window matching '{title}'."
    window = windows[0]
    if action == "minimize":
        window.minimize()
    elif action == "maximize":
        window.maximize()
    elif action == "restore":
        window.restore()
    elif action == "move":
        x, y = a.get("x"), a.get("y")
        if not isinstance(x, int) or not isinstance(y, int):
            return False, "Move action requires integer x and y coordinates."
        window.moveTo(x, y)
    elif action == "resize":
        width, height = a.get("width"), a.get("height")
        if not isinstance(width, int) or not isinstance(height, int) or width < 100 or height < 100:
            return False, "Resize requires integer width and height of at least 100 pixels."
        window.resizeTo(width, height)
    else:
        return False, "Action must be minimize, maximize, restore, move, or resize."
    return True, f"Sent {action} to '{window.title}'."


def _uia_window(title):
    try:
        from pywinauto import Desktop
    except ImportError:
        raise RuntimeError("Button/menu control needs: py -3.12 -m pip install pywinauto")
    for win in Desktop(backend="uia").windows():
        if _norm(title) in _norm(win.window_text() or ""):
            return win
    raise RuntimeError(f"I couldn't find a window matching '{title}'.")


def tool_list_controls(a, confirm):
    title = _str(a, "window")
    win = _uia_window(title)
    kinds = {"Button", "MenuItem", "Edit", "CheckBox", "RadioButton", "TabItem", "ListItem", "Hyperlink", "ComboBox"}
    items = []
    for control in win.descendants():
        try:
            name = (control.element_info.name or "").strip()
            kind = control.element_info.control_type or ""
        except Exception:
            continue
        if name and kind in kinds:
            label = f"{kind}: {name}"
            if label not in items:
                items.append(label)
        if len(items) >= 40:
            break
    return True, f"Controls in '{title}': " + ("; ".join(items) if items else "none found")


def tool_click_element(a, confirm):
    title, name = _str(a, "window"), _str(a, "name")
    if not name:
        return False, "No control name was given."
    win = _uia_window(title)
    want, best = _norm(name), None
    for control in win.descendants():
        try:
            found = _norm(control.element_info.name or "")
        except Exception:
            continue
        if not found:
            continue
        if found == want:
            best = control
            break
        if want in found and best is None:
            best = control
    if best is None:
        return False, f"I couldn't find a control named '{name}' in '{title}'. Use list_controls to see the names."
    focus_window(title)
    try:
        best.invoke()
    except Exception:
        best.click_input()
    return True, f"Clicked '{name}' in '{title}'. I can't see the result, so please confirm it worked."


def tool_media_control(a, confirm):
    keys = {"playpause": "playpause", "next": "nexttrack", "previous": "prevtrack"}
    action = _str(a, "action").lower()
    if action not in keys:
        return False, "Media action must be playpause, next, or previous."
    pyautogui, _ = get_gui()
    pyautogui.press(keys[action])
    return True, f"Sent media key: {action}."


def tool_set_brightness(a, confirm):
    level = a.get("percent")
    if not isinstance(level, int) or not 0 <= level <= 100:
        return False, "Brightness must be a whole number from 0 to 100."
    command = ("Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | "
               f"Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{{Timeout=1; Brightness={level}}}")
    result = subprocess.run(["powershell", "-NoProfile", "-Command", command],
                            capture_output=True, text=True, timeout=20, creationflags=NO_WINDOW)
    if result.returncode != 0:
        return False, "Brightness control is not supported here (it usually works only on laptop screens)."
    return True, f"Set brightness to {level}%."


def tool_power_action(a, confirm):
    action = _str(a, "action").lower()
    commands = {
        "sleep": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
        "restart": ["shutdown", "/r", "/t", "30"],
        "shutdown": ["shutdown", "/s", "/t", "30"],
        "logoff": ["shutdown", "/l"],
    }
    if action not in commands:
        return False, "Power action must be sleep, restart, shutdown, or logoff."
    if not confirm(f"{action.title()} this PC now? Unsaved work may be lost."):
        return False, "Cancelled. Nothing was changed."
    subprocess.run(commands[action], creationflags=NO_WINDOW)
    if action in {"restart", "shutdown"}:
        return True, f"{action.title()} is scheduled in 30 seconds. Ask me to 'cancel shutdown' to stop it."
    return True, f"Sent the {action} command."


def tool_cancel_shutdown(a, confirm):
    result = subprocess.run(["shutdown", "/a"], capture_output=True, text=True, creationflags=NO_WINDOW)
    return result.returncode == 0, ("Scheduled shutdown/restart cancelled." if result.returncode == 0
                                    else "There was no shutdown or restart scheduled.")


def tool_current_time(a, confirm):
    from datetime import datetime
    return True, datetime.now().strftime("It is %A, %d %B %Y, %I:%M %p.")


_I = {"type": "integer"}
TOOLS.extend([
    _tool("read_file", "Read a text/code file and return its contents.", {"file_name": _S, "location": _S}, ["file_name"]),
    _tool("list_folder", "List files and folders inside Desktop, Documents, Downloads, a drive, etc.",
          {"location": _S, "subfolder": _S}, ["location"]),
    _tool("search_files", "Find files/folders whose name contains some text.", {"query": _S, "location": _S}, ["query"]),
    _tool("open_path", "Open a file or folder with its default program.", {"file_name": _S, "location": _S}, ["file_name"]),
    _tool("move_file", "Move a file/folder to another location (asks to confirm).",
          {"file_name": _S, "location": _S, "dest_location": _S, "new_name": _S}, ["file_name", "dest_location"]),
    _tool("copy_file", "Copy a file/folder to another location.",
          {"file_name": _S, "location": _S, "dest_location": _S, "new_name": _S}, ["file_name", "dest_location"]),
    _tool("rename_file", "Rename a file/folder in place.", {"file_name": _S, "location": _S, "new_name": _S},
          ["file_name", "new_name"]),
    _tool("run_command", "Run a PowerShell or cmd command and return its output (asks to confirm, no internet downloads).",
          {"command": _S, "shell": {"type": "string", "enum": ["powershell", "cmd"]}}, ["command"]),
    _tool("list_processes", "List the programs using the most memory."),
    _tool("kill_process", "Force-stop a running program by process name, e.g. notepad (asks to confirm).", {"name": _S}, ["name"]),
    _tool("clipboard_get", "Read the clipboard text."),
    _tool("clipboard_set", "Put text on the clipboard.", {"text": _S}, ["text"]),
    _tool("window_action", "Minimize, maximize, restore, move, or resize a window by part of its title.",
          {"title": _S,
           "action": {"type": "string", "enum": ["minimize", "maximize", "restore", "move", "resize"]},
           "x": {"type": "integer"}, "y": {"type": "integer"},
           "width": {"type": "integer"}, "height": {"type": "integer"}},
          ["title", "action"]),
    _tool("list_controls", "List the buttons/menus/fields inside a window so you can click them.", {"window": _S}, ["window"]),
    _tool("click_element", "Click a button, menu item or tab by its name inside a window.", {"window": _S, "name": _S},
          ["window", "name"]),
    _tool("media_control", "Control media playback.",
          {"action": {"type": "string", "enum": ["playpause", "next", "previous"]}}, ["action"]),
    _tool("set_brightness", "Set screen brightness 0-100 (laptops).", {"percent": _I}, ["percent"]),
    _tool("power_action", "Sleep, restart, shut down or log off (asks to confirm).",
          {"action": {"type": "string", "enum": ["sleep", "restart", "shutdown", "logoff"]}}, ["action"]),
    _tool("cancel_shutdown", "Cancel a scheduled shutdown or restart."),
    _tool("current_time", "Get the current date and time."),
])
REGISTRY.update({
    "read_file": tool_read_file, "list_folder": tool_list_folder, "search_files": tool_search_files,
    "open_path": tool_open_path, "move_file": tool_move_file, "copy_file": tool_copy_file,
    "rename_file": tool_rename_file, "run_command": tool_run_command, "list_processes": tool_list_processes,
    "kill_process": tool_kill_process, "clipboard_get": tool_clipboard_get, "clipboard_set": tool_clipboard_set,
    "window_action": tool_window_action, "list_controls": tool_list_controls, "click_element": tool_click_element,
    "media_control": tool_media_control, "set_brightness": tool_set_brightness, "power_action": tool_power_action,
    "cancel_shutdown": tool_cancel_shutdown, "current_time": tool_current_time,
})

# A 3B model gets confused by 38 tools, so each request only sees the relevant groups.
CORE_TOOLS = ["open_app", "type_text", "press_keys", "list_windows", "focus_window"]
TOOL_GROUPS = [
    (["file", "folder", "read", "list", "search", "find", "move", "rename", "delete", "document", "desktop",
      "download", "create", "edit", "directory", "copy"],
     ["read_file", "list_folder", "search_files", "open_path", "move_file", "copy_file", "rename_file",
      "create_file", "edit_file", "delete_file", "create_folder"]),
    (["window", "minimize", "maximize", "restore", "switch", "close", "click", "button", "menu", "tab", "scroll",
      "right click", "double click", "drag", "active window", "visible text", "screen text"],
     ["close_window", "window_action", "list_controls", "click_element", "scroll", "mouse_action",
      "active_window", "read_visible_text", "screen_ocr"]),
    (["volume", "mute", "louder", "quieter", "awaz", "brightness", "battery", "cpu", "ram", "memory", "disk",
      "process", "kill", "task", "settings", "wifi", "bluetooth", "lock", "sleep", "restart", "shutdown",
      "shut down", "log off", "logoff", "time", "date", "clipboard", "screenshot", "music", "song", "play",
      "pause", "next", "previous"],
     ["set_volume", "open_settings", "system_info", "list_processes", "kill_process", "clipboard_get",
      "clipboard_set", "take_screenshot", "media_control", "set_brightness", "power_action",
      "cancel_shutdown", "lock_pc", "current_time"]),
    (["command", "powershell", "cmd", "terminal", "script", "ipconfig", "ping", "git", "pip", "run"],
     ["run_command"]),
    (["website", "browser", "google", "youtube", "internet", "navigate", "tab", "search result"],
     ["open_website", "search_web", "browser_action"]),
    (["type", "write", "enter", "save", "paste", "key", "shortcut", "open", "launch"], []),  # core tools only
]


CAPABILITY_REGISTRY = build_capability_registry(TOOLS)


def _deterministic_tool_names(user_text):
    text = re.sub(r"\s+", " ", (user_text or "").strip())
    if not text or re.search(r"\b(?:and|then|also|after that|before)\b", text, re.IGNORECASE):
        return []
    creation = re.fullmatch(
        r"(?:please\s+)?(?:create|make|write)\s+.+?\b"
        r"(?:file|document|report|proposal|resume|letter|essay|presentation)\s+"
        r"(?:named|called)\s+[\w][\w .()'-]*[.!?]*",
        text,
        re.IGNORECASE,
    )
    return ["create_file"] if creation else []


def select_tools_by_capability(history, task_context=None, model_name=None, cancelled=lambda: False):
    """Route clear single-file creation locally; ask the model for other capabilities."""
    model_name = model_name or MODEL_NAME
    started = time.perf_counter()
    last_user = next((m.get("content", "") for m in reversed(history) if m.get("role") == "user"), "")
    context_text = task_context.context_prompt() if task_context else ""
    has_prior_context = bool(
        task_context
        and (
            task_context.variables
            or task_context.completed_steps
            or task_context.active_request.strip() != last_user.strip()
        )
    )
    deterministic_names = [] if has_prior_context else _deterministic_tool_names(last_user)
    if deterministic_names:
        selected = [
            tool for tool in TOOLS
            if tool["function"]["name"] in deterministic_names
        ]
        record_performance(
            "agent.tool_selection",
            time.perf_counter() - started,
            routing="deterministic",
            tool_count=len(selected),
        )
        return selected

    selection_system = (
        "You are ULTRON's capability-based tool selector. "
        "Select only tools that are genuinely needed for the user's objective. "
        "Use the task context and conversation history. "
        "Support multiple tools and dependencies only when the request requires them. "
        "Return only JSON with keys tools and dependencies. "
        "tools must be a list of unique available tool names. "
        "dependencies must be a list of objects with keys tool and after. "
        "Never invent tool names. If no tool fits, return an empty tools list."
    )
    messages = [{"role": "system", "content": selection_system}]
    if context_text:
        messages.append({"role": "system", "content": context_text})
    messages.extend(list(history[1:][-8:]))
    try:
        response = _post_ollama(
            "tool_selection",
            OLLAMA_URL,
            json={
                "model": model_name,
                "messages": messages,
                "format": "json",
                "stream": False,
                "keep_alive": "10m",
                "options": {"temperature": 0.0, "num_ctx": 4096, "num_predict": 220},
            },
            timeout=120,
            cancelled=cancelled,
        )
        response.raise_for_status()
        data = json.loads(response.json()["message"]["content"])
        selected = data.get("tools", []) if isinstance(data, dict) else []
        if not isinstance(selected, list):
            selected = []
        names = []
        for name in selected:
            if isinstance(name, str) and CAPABILITY_REGISTRY.validate_name(name) and name not in names:
                names.append(name)
        if names:
            result = [tool for tool in TOOLS if tool["function"]["name"] in set(names)]
            record_performance(
                "agent.tool_selection",
                time.perf_counter() - started,
                routing="model",
                tool_count=len(result),
            )
            return result
    except Exception as error:
        print("Capability tool selection unavailable; using safe keyword fallback:", error)
    result = select_tools(last_user)
    record_performance(
        "agent.tool_selection",
        time.perf_counter() - started,
        routing="keyword_fallback",
        tool_count=len(result),
    )
    return result


def select_tools(user_text):
    low = (user_text or "").lower()
    names = set(CORE_TOOLS)
    matched = False
    for keywords, tool_names in TOOL_GROUPS:
        if any(re.search(r"\b" + re.escape(word), low) for word in keywords):
            names.update(tool_names)
            matched = True
    if not matched:
        names.update(TOOL_GROUPS[0][1])
        names.update(TOOL_GROUPS[1][1])
    return [tool for tool in TOOLS if tool["function"]["name"] in names]


def _stopped_message(log):
    done = "\n".join(f"• {'OK' if ok else 'FAILED'} {name}: {info}" for name, ok, info in log)
    return "Stopped as requested." + (("\nAlready done:\n" + done) if done else " Nothing had been done yet.")


def _extract_text_tool_call(content):
    """Small models sometimes print the tool call as JSON text instead of using tool_calls."""
    text = content or ""
    candidates = re.findall(r"\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", text, re.DOTALL)
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except Exception:
            continue
        if isinstance(data, dict) and data.get("name") in REGISTRY:
            arguments = data.get("arguments", {})
            if isinstance(arguments, dict):
                return {"function": {"name": data["name"], "arguments": arguments}}
    return None


def _tool_schema(name):
    for tool in TOOLS:
        function = tool.get("function", {})
        if function.get("name") == name:
            return function
    return None


def _validate_tool_arguments(name, arguments):
    """Validate tool names and JSON arguments against the local tool schema."""
    if name not in REGISTRY:
        return False, f"Unknown tool '{name}'."
    if not isinstance(arguments, dict):
        return False, f"Arguments for '{name}' must be a JSON object."

    function = _tool_schema(name)
    if not function:
        return False, f"No schema is registered for tool '{name}'."
    parameters = function.get("parameters", {})
    properties = parameters.get("properties", {})
    required = set(parameters.get("required", []))

    unknown = sorted(set(arguments) - set(properties))
    if unknown:
        return False, f"Unexpected argument(s) for '{name}': {', '.join(unknown)}"

    missing = sorted(required - set(arguments))
    if missing:
        return False, f"Missing required argument(s) for '{name}': {', '.join(missing)}"

    for key, value in arguments.items():
        schema = properties.get(key, {})
        schema_type = schema.get("type")
        if schema_type == "string" and not isinstance(value, str):
            return False, f"Argument '{key}' for '{name}' must be a string."
        if schema_type == "integer":
            if not isinstance(value, int) or isinstance(value, bool):
                return False, f"Argument '{key}' for '{name}' must be a whole number."
        if schema_type == "boolean" and not isinstance(value, bool):
            return False, f"Argument '{key}' for '{name}' must be true or false."
        if schema_type == "array" and not isinstance(value, list):
            return False, f"Argument '{key}' for '{name}' must be a list."
        if "enum" in schema and value not in schema["enum"]:
            return False, f"Argument '{key}' for '{name}' must be one of: {', '.join(map(str, schema['enum']))}"

        if isinstance(value, str) and not value.strip():
            if key in required:
                return False, f"Required argument '{key}' for '{name}' cannot be empty."
        if isinstance(value, list):
            item_schema = schema.get("items", {})
            if item_schema.get("type") == "string" and not all(isinstance(item, str) for item in value):
                return False, f"Every item in '{key}' for '{name}' must be a string."
    return True, "Arguments are valid."


def _normalize_tool_call(call):
    if not isinstance(call, dict):
        return None
    fn = call.get("function", {})
    if not isinstance(fn, dict):
        return None
    name = fn.get("name", "")
    arguments = fn.get("arguments", {})
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except Exception:
            arguments = {}
    if not isinstance(arguments, dict):
        arguments = {}
    return name, arguments


def _parse_planner_plan(raw_content):
    """Parse and validate the task-intake planner JSON response."""
    return parse_agent_plan(raw_content).to_dict()


def plan_agent_task(history, cancelled=lambda: False, model_name=None):
    """Plan the task and detect missing essential information before execution."""
    model_name = model_name or MODEL_NAME
    user_indices = [
        index for index, message in enumerate(history)
        if message.get("role") == "user"
    ]
    latest_user_index = user_indices[-1] if user_indices else len(history) - 1
    recent = []
    for index in range(max(1, latest_user_index - 4), latest_user_index + 1):
        message = history[index]
        if message.get("role") not in {"user", "assistant"}:
            continue
        content = str(message.get("content") or "")
        if index != latest_user_index:
            content = content[-800:]
        recent.append({"role": message["role"], "content": content})
    workflow_tools = [
        item["function"]
        for item in TOOLS
    ] + [{
        "name": "summarize_search_results",
        "description": (
            "Internal workflow step: summarize only the verified search output from a dependent "
            "browser_action search step. Required arguments: source_step (that workflow step id), query."
        ),
        "parameters": {
            "type": "object",
            "properties": {"source_step": _S, "query": _S},
            "required": ["source_step", "query"],
        },
    }]
    planner_system = (
        "You are ULTRON's task-intake planner. Review the conversation, especially the latest user message "
        "and relevant immediately preceding assistant messages. Do not execute tasks. "
        "Convert every requested operation into an explicit workflow step using only the supplied tools. "
        "Do not omit follow-up actions. Dependencies must refer to step ids and a step may consume another "
        "step's output only after that dependency succeeds. Set retry_safe=true only for read-only or "
        "idempotent operations; otherwise false. "
        "For searches followed by a summary, use browser_action(action=search) and then "
        "summarize_search_results(source_step=<search step id>, query=<query>) with a dependency on the search. "
        "Never summarize a failed or empty search. For a clear document type, choose a descriptive filename "
        "such as Leave_Application.docx; assume Desktop if no location is specified. Do not invent personal "
        "details or overwrite existing files. A request to create a Word document means create and verify a DOCX. "
        "If the user explicitly asks to launch Word as an application, include that as its own step; do not "
        "substitute UI typing for native DOCX creation. "
        "Ask one concise clarification only when an essential detail "
        "cannot safely be inferred (for example, the contents of a note that were not supplied). "
        "Return only JSON with keys decision, question, plan, workflow, and risk. "
        "workflow is a list of objects with id, name, tool, arguments, depends_on (list of ids), and retry_safe "
        "(boolean). A proceed decision requires at least one workflow step. A clarify decision has an empty workflow. "
        "Available tools:\n" + json.dumps(workflow_tools, ensure_ascii=False)
    )
    try:
        response = _post_ollama(
            "task_planning",
            OLLAMA_URL,
            json={
                "model": model_name,
                "messages": [{"role": "system", "content": planner_system}] + recent,
                "format": "json",
                "stream": False,
                "keep_alive": "10m",
                "options": {"temperature": 0.0, "num_ctx": 4096, "num_predict": 900},
            },
            timeout=120,
            cancelled=cancelled,
        )
        response.raise_for_status()
        return _parse_planner_plan(response.json()["message"]["content"])
    except Exception as error:
        print("Task-intake planner unavailable:", error)
        return {
            "decision": "proceed",
            "question": "",
            "plan": [],
            "workflow": [],
            "workflow_error": f"Planner unavailable: {error}",
            "risk": "unknown",
        }


def plan_agent_request(history, cancelled=lambda: False):
    """Compatibility wrapper that returns one clarification question when required."""
    plan = plan_agent_task(history, cancelled)
    if plan["decision"] == "clarify":
        return plan["question"] or "What essential detail is missing for this task?"
    return None


@dataclass(frozen=True)
class ToolExecutionResult:
    operation: str
    success: bool
    output: str
    verification_status: str
    error: str = ""

    def as_dict(self):
        return {
            "operation": self.operation,
            "success": self.success,
            "output": self.output,
            "verification_status": self.verification_status,
            "error": self.error,
        }


def _tool_result_succeeded(result):
    if isinstance(result, ToolExecutionResult):
        return result.success
    if isinstance(result, dict):
        return bool(result.get("success"))
    return isinstance(result, tuple) and bool(result) and bool(result[0])


def _tool_execution_result(name, arguments, result):
    """Normalize legacy tool tuples into explicit operation and verification data."""
    if isinstance(result, ToolExecutionResult):
        return result
    if isinstance(result, dict):
        return ToolExecutionResult(
            operation=str(result.get("operation") or name),
            success=bool(result.get("success")),
            output=str(result.get("output") or ""),
            verification_status=str(result.get("verification_status") or "unverified"),
            error=str(result.get("error") or ""),
        )
    try:
        success, output = result
    except (TypeError, ValueError):
        success, output = False, f"Tool returned an invalid result: {result!r}"
    output = str(output)
    if not success:
        return ToolExecutionResult(name, False, output, "failed", output)

    lowered = output.lower()
    verified = False
    if name == "open_app":
        verified = "window is on screen" in lowered or "window confirmed" in lowered
    elif name == "create_file":
        verified = "created and verified successfully" in lowered or "overwritten and verified" in lowered
    elif name == "browser_action" and arguments.get("action") == "search":
        verified = _search_result_is_usable(output)
    elif name == "browser_action" and arguments.get("action") == "navigate":
        verified = "http status=200" in lowered or "http status=201" in lowered
    elif name == "list_folder":
        verified = " has " in lowered or lowered.endswith(" is empty.")
    elif name == "search_files":
        verified = "found " in lowered or "no items matching " in lowered
    elif name == "read_file":
        verified = lowered.startswith("contents of ")
    elif name in {"system_info", "current_time", "active_window", "list_windows"}:
        verified = bool(output.strip())
    return ToolExecutionResult(
        name,
        True,
        output,
        "verified" if verified else "unverified",
    )


def _search_result_is_usable(output):
    text = (output or "").strip()
    lowered = text.lower()
    return (
        len(text) >= 180
        and "visible text:" in lowered
        and "no search provider returned usable results" not in lowered
        and not any(marker in lowered for marker in (
            "unusual traffic",
            "verify you are human",
            "captcha",
            "no results found",
        ))
    )


class _CancellationProbe:
    def __init__(self, cancelled):
        self._cancelled = cancelled

    def is_set(self):
        return bool(self._cancelled())


def _workflow_tool_names():
    return {item["function"]["name"] for item in TOOLS} | {"summarize_search_results"}


def _workflow_reference_ids(value):
    if isinstance(value, dict):
        if set(value) == {"$result"} and isinstance(value["$result"], str):
            return {value["$result"]}
        references = set()
        for item in value.values():
            references.update(_workflow_reference_ids(item))
        return references
    if isinstance(value, list):
        references = set()
        for item in value:
            references.update(_workflow_reference_ids(item))
        return references
    return set()


def _workflow_reference_placeholders(value):
    if isinstance(value, dict):
        if set(value) == {"$result"} and isinstance(value["$result"], str):
            return "verified dependency output"
        return {
            key: _workflow_reference_placeholders(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_workflow_reference_placeholders(item) for item in value]
    return value


def _validate_workflow_spec(actions):
    if not isinstance(actions, list) or not actions:
        return False, "The planner did not provide executable workflow steps."
    ids = {action["id"] for action in actions}
    for action in actions:
        name = action["tool"]
        if name not in _workflow_tool_names():
            return False, f"Planner selected unavailable workflow tool '{name}'."
        if action["id"] in action["depends_on"]:
            return False, f"Workflow step '{action['id']}' cannot depend on itself."
        if name == "summarize_search_results":
            args = action["arguments"]
            if set(args) != {"source_step", "query"}:
                return False, "Search summarization accepts only source_step and query."
            if not isinstance(args.get("source_step"), str) or not isinstance(args.get("query"), str):
                return False, "Search summarization needs a source_step and query."
            if args["source_step"] not in action["depends_on"]:
                return False, "Search summarization must depend on its search-result step."
        else:
            references = _workflow_reference_ids(action["arguments"])
            if not references.issubset(set(action["depends_on"])):
                missing = sorted(references - set(action["depends_on"]))[0]
                return False, f"Output reference '{missing}' is not a declared dependency."
            valid, reason = _validate_tool_arguments(
                name,
                _workflow_reference_placeholders(action["arguments"]),
            )
            if not valid:
                return False, reason
        unknown = set(action["depends_on"]) - ids
        if unknown:
            return False, f"Workflow step '{action['id']}' references unknown dependency '{sorted(unknown)[0]}'."
    return True, ""


def _resolve_workflow_references(value, completed_outputs, dependency_ids):
    if isinstance(value, dict):
        if set(value) == {"$result"} and isinstance(value["$result"], str):
            step_id = value["$result"]
            if step_id not in dependency_ids:
                raise ValueError(f"Output reference '{step_id}' is not a declared dependency.")
            if step_id not in completed_outputs:
                raise ValueError(f"Verified output from dependency '{step_id}' is unavailable.")
            return completed_outputs[step_id]
        return {
            key: _resolve_workflow_references(item, completed_outputs, dependency_ids)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [
            _resolve_workflow_references(item, completed_outputs, dependency_ids)
            for item in value
        ]
    return value


def _summarize_verified_search(action, completed_outputs, model_name, cancelled):
    arguments = action["arguments"]
    source_step = arguments["source_step"]
    if source_step not in completed_outputs:
        return ToolExecutionResult(
            "summarize_search_results",
            False,
            "The required search step did not produce verified content.",
            "failed",
            "Missing verified search output.",
        )
    search_output = completed_outputs[source_step]
    if not _search_result_is_usable(search_output):
        return ToolExecutionResult(
            "summarize_search_results",
            False,
            "Search content was empty or incomplete; no summary was generated.",
            "failed",
            "Search content was not usable.",
        )
    if cancelled():
        return ToolExecutionResult(
            "summarize_search_results",
            False,
            "Summarization was cancelled before inference started.",
            "cancelled",
            "Cancelled.",
        )
    prompt = (
        "Summarize only the information supported by the extracted search results below. "
        "Do not add facts from memory, invent sources, or claim that you opened pages not shown. "
        "If the results are insufficient or contradictory, say so plainly. Use concise bullet points.\n\n"
        f"SEARCH QUERY: {arguments['query']}\n\nSEARCH RESULTS:\n{search_output[:12000]}"
    )
    response = _post_ollama(
        "browser_summary",
        OLLAMA_URL,
        json={
            "model": model_name or MODEL_NAME,
            "messages": [
                {"role": "system", "content": "You are a source-grounded summarizer. Use only supplied search results."},
                {"role": "user", "content": prompt},
            ],
            "stream": False,
            "keep_alive": "10m",
            "options": {"temperature": 0.1, "num_ctx": 4096, "num_predict": 350},
        },
        timeout=180,
        cancelled=cancelled,
    )
    response.raise_for_status()
    summary = response.json().get("message", {}).get("content", "").strip()
    if not summary:
        return ToolExecutionResult(
            "summarize_search_results",
            False,
            "The local model returned an empty summary.",
            "failed",
            "Empty summary.",
        )
    return ToolExecutionResult("summarize_search_results", True, summary, "verified")


def _execute_workflow_action(action, completed_outputs, model_name, confirm, cancelled):
    name = action["tool"]
    if cancelled():
        return ToolExecutionResult(name, False, "Cancelled before the operation started.", "cancelled", "Cancelled.")
    if name == "summarize_search_results":
        return _summarize_verified_search(action, completed_outputs, model_name, cancelled)
    arguments = _resolve_workflow_references(
        action["arguments"],
        completed_outputs,
        set(action["depends_on"]),
    )
    valid, validation_error = _validate_tool_arguments(name, arguments)
    if not valid:
        return ToolExecutionResult(
            name,
            False,
            validation_error,
            "failed",
            validation_error,
        )
    if name == "browser_action":
        result = tool_browser_action(arguments, confirm, cancelled=cancelled)
    elif name == "create_file":
        result = tool_create_file(
            arguments,
            confirm,
            model_name=model_name,
            cancelled=cancelled,
        )
    elif name == "edit_file":
        result = tool_edit_file(
            arguments,
            confirm,
            model_name=model_name,
            cancelled=cancelled,
        )
    else:
        result = REGISTRY[name](arguments, confirm)
    return _tool_execution_result(name, arguments, result)


def _verified_workflow_reply(workflow):
    required_steps = workflow.get("steps", [])
    if not required_steps or any(step.get("status") != "completed" for step in required_steps):
        return False, "Workflow did not verify every required step."
    lines = []
    for step in required_steps:
        try:
            result = json.loads(step.get("result") or "{}")
        except (TypeError, json.JSONDecodeError):
            return False, f"Step '{step.get('name', 'unknown')}' has no valid execution record."
        if not result.get("success") or result.get("verification_status") != "verified":
            return False, f"Step '{step.get('name', 'unknown')}' was not verified."
        output = str(result.get("output") or "").strip()
        if output:
            lines.append(output)
    if not lines:
        return False, "Workflow has no verified result to report."
    return True, "Completed and verified:\n" + "\n".join(f"- {line}" for line in lines)


def _partial_workflow_reply(workflow, cancelled=False):
    completed = []
    incomplete = []
    for step in workflow.get("steps", []):
        if step.get("status") == "completed":
            try:
                record = json.loads(step.get("result") or "{}")
            except (TypeError, json.JSONDecodeError):
                record = {}
            if record.get("success") and record.get("verification_status") == "verified":
                completed.append(
                    f"{step.get('name', 'step')}: {str(record.get('output') or '').strip()}"
                )
                continue
        if step.get("status") in {"failed", "blocked", "cancelled", "pending", "paused"}:
            detail = step.get("error") or ""
            if not detail and step.get("result"):
                detail = step["result"]
            try:
                record = json.loads(detail)
                detail = str(record.get("error") or record.get("output") or detail)
            except (TypeError, json.JSONDecodeError):
                pass
            incomplete.append(
                f"{step.get('name', 'step')} ({step.get('status')}): "
                f"{detail or 'not executed'}"
            )
    heading = "Workflow cancelled" if cancelled else "Incomplete workflow"
    parts = [heading + "."]
    parts.append(
        "Verified completed steps: " + ("; ".join(completed) if completed else "none.")
    )
    if incomplete:
        parts.append("Remaining/failed steps: " + "; ".join(incomplete))
    return " ".join(parts)


def run_agent(history, confirm, progress, cancelled=lambda: False, task_context=None, model_name=None):
    """Execute a planner-produced dependency graph; model text cannot complete a workflow."""
    model_name = model_name or MODEL_NAME
    if cancelled():
        return "Stopped before starting."
    last_user = next(
        (message.get("content", "") for message in reversed(history) if message.get("role") == "user"),
        "",
    )
    task_plan = plan_agent_task(history, cancelled, model_name=model_name)
    if task_plan.get("decision") == "clarify":
        return task_plan.get("question") or "What essential detail is missing for this task?"
    if cancelled():
        return "Stopped while planning; no workflow operations were started."
    actions = task_plan.get("workflow") or []
    if task_plan.get("workflow_error"):
        return (
            "No operations were started because ULTRON could not create a valid workflow: "
            + str(task_plan["workflow_error"])
        )
    valid, validation_error = _validate_workflow_spec(actions)
    if not valid:
        detail = task_plan.get("workflow_error") or validation_error
        return f"No operations were started because ULTRON could not create a verified workflow: {detail}"

    if task_context is None:
        task_context = TaskContext()
    task_context.begin_request(last_user)
    plan_steps = task_plan.get("plan") or [action["name"] for action in actions]
    progress("Plan:\n" + "\n".join(f"{index}. {step}" for index, step in enumerate(plan_steps, 1)))

    store = WorkflowStore(ultron_app_data_dir() / "ultron_workflows.sqlite3")
    workflow_id = store.create_workflow(last_user, task_plan.get("risk", "unknown"), [])
    task_context.set_task_id(workflow_id)
    row_ids = {}
    action_by_row_id = {}
    safe_retry_tools = {
        "active_window",
        "list_windows",
        "read_visible_text",
        "screen_ocr",
        "system_info",
        "current_time",
        "list_folder",
        "search_files",
        "read_file",
        "list_processes",
        "browser_action",
    }
    for action in actions:
        retry_is_safe = action["tool"] in safe_retry_tools
        if action["tool"] == "browser_action":
            retry_is_safe = action["arguments"].get("action") in {
                "search", "navigate", "extract_text",
            }
        retry_limit = 1 if action["retry_safe"] and retry_is_safe else 0
        row_id = store.add_step(
            workflow_id,
            f"{action['name']} [{action['tool']}]",
            retry_limit=retry_limit,
        )
        row_ids[action["id"]] = row_id
        action_by_row_id[row_id] = action
    for action in actions:
        dependencies = [row_ids[dependency] for dependency in action["depends_on"]]
        store.update_step_dependencies(
            workflow_id,
            row_ids[action["id"]],
            dependencies,
            retry_limit=(
                1
                if action["retry_safe"] and (
                    action["tool"] in safe_retry_tools
                    and (
                        action["tool"] != "browser_action"
                        or action["arguments"].get("action") in {"search", "navigate", "extract_text"}
                    )
                )
                else 0
            ),
        )

    scheduler = DependencyScheduler(store, cancel_event=_CancellationProbe(cancelled))
    if scheduler.has_cycle(workflow_id):
        error = "Planner produced a circular dependency graph; no operations were started."
        store.set_workflow_status(workflow_id, "failed", error)
        return error

    store.set_workflow_status(workflow_id, "running")
    completed_outputs = {}

    def execute(step):
        action = action_by_row_id[step["id"]]
        try:
            result = _execute_workflow_action(
                action,
                completed_outputs,
                model_name,
                confirm,
                cancelled,
            )
        except Exception as error:
            result = ToolExecutionResult(
                action["tool"],
                False,
                f"{type(error).__name__}: {error}",
                "failed",
                f"{type(error).__name__}: {error}",
            )
        verified = result.success and result.verification_status == "verified"
        if verified:
            completed_outputs[action["id"]] = result.output
            task_context.remember_completed_step(f"{action['tool']}: {result.output}")
        status = "✔" if verified else ("⚠" if result.success else "✖")
        progress(f"{status} {action['tool']}: {result.output}")
        return verified, json.dumps(result.as_dict(), ensure_ascii=False)

    scheduler.execute_ready(workflow_id, execute, max_workers=1)
    workflow = store.get_workflow(workflow_id)
    if workflow.get("status") == "cancelled" or cancelled():
        return _partial_workflow_reply(workflow, cancelled=True)
    if workflow.get("status") != "completed":
        if workflow.get("status") not in {"failed", "cancelled"}:
            store.set_workflow_status(
                workflow_id,
                "failed",
                "One or more required steps failed or were blocked.",
            )
            workflow = store.get_workflow(workflow_id)
        return _partial_workflow_reply(workflow)

    verified, reply = _verified_workflow_reply(workflow)
    if not verified:
        store.set_workflow_status(workflow_id, "failed", reply)
        return f"Incomplete workflow. {reply}"
    return reply


# --------------------------------------------------------------------------
# Worker threads
# --------------------------------------------------------------------------

class WhisperLoader(QThread):
    loaded = Signal()
    error_occurred = Signal(str)

    @timed("voice.model_load")
    def run(self):
        global _whisper_model
        allowed, scheduling_error = resource_scheduler.begin("whisper")
        if not allowed:
            self.error_occurred.emit(scheduling_error)
            return
        try:
            if _whisper_model is None:
                _whisper_model = WhisperModel(WHISPER_MODEL_SIZE, device="cpu", compute_type="int8")
            self.loaded.emit()
        except Exception as error:
            self.error_occurred.emit(f"Could not load Whisper: {error}")
        finally:
            resource_scheduler.end("whisper")


class FolderSearchWorker(QThread):
    search_started = Signal(str)
    search_finished = Signal(str, list)

    def __init__(self, folder_name):
        super().__init__()
        self.folder_name = folder_name.strip().casefold()

    def run(self):
        self.search_started.emit(self.folder_name)
        matches = []
        skip = {"$recycle.bin", "system volume information", "windows"}
        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            root = f"{letter}:\\"
            if not os.path.isdir(root):
                continue
            for current_path, dirs, files in os.walk(root, topdown=True, onerror=lambda error: None):
                if self.isInterruptionRequested():
                    return
                dirs[:] = [name for name in dirs if name.casefold() not in skip]
                if os.path.basename(current_path).casefold() == self.folder_name:
                    matches.append(current_path)
        self.search_finished.emit(self.folder_name, matches)


class ChatWorker(QThread):
    reply_ready = Signal(str)
    error_occurred = Signal(str)
    stream_started = Signal()
    token_received = Signal(str)

    def __init__(self, messages, model_name=None):
        super().__init__()
        self.messages = messages
        self.model_name = model_name or MODEL_NAME

    def run(self):
        response = None
        started = time.perf_counter()
        outcome = "ok"
        metrics = {}
        chunks = []
        first_token_seconds = None
        allowed, scheduling_error = resource_scheduler.begin("inference")
        if not allowed:
            self.error_occurred.emit(scheduling_error)
            return
        inference_lock_acquired, inference_error = model_manager.begin_inference()
        if not inference_lock_acquired:
            resource_scheduler.end("inference")
            self.error_occurred.emit(inference_error)
            return
        try:
            prepared, prepare_error = model_manager.prepare_model(self.model_name)
        except Exception as error:
            model_manager.end_inference()
            resource_scheduler.end("inference")
            self.error_occurred.emit(f"Could not prepare the local model: {error}")
            return
        if not prepared:
            try:
                model_manager.end_inference()
            finally:
                resource_scheduler.end("inference")
            self.error_occurred.emit(prepare_error)
            return
        try:
            response = requests.post(
                OLLAMA_URL,
                json={"model": self.model_name,
                      "messages": self.messages[:1] + self.messages[1:][-11:],
                      "stream": True, "keep_alive": "10m",
                      "options": {"num_predict": 300, "num_ctx": 4096}},
                stream=True,
                timeout=180,
            )
            response.raise_for_status()
            self.stream_started.emit()
            for line in response.iter_lines(decode_unicode=True):
                if not line:
                    continue
                if isinstance(line, bytes):
                    line = line.decode("utf-8")
                event = json.loads(line)
                if event.get("error"):
                    raise RuntimeError(str(event["error"]))
                message = event.get("message", {})
                chunk = message.get("content", "") if isinstance(message, dict) else ""
                if chunk:
                    if first_token_seconds is None:
                        first_token_seconds = time.perf_counter() - started
                    chunks.append(chunk)
                    self.token_received.emit(chunk)
                if event.get("done"):
                    metrics = event
                    break
            self.reply_ready.emit("".join(chunks))
        except requests.exceptions.ConnectionError as error:
            outcome = "error"
            metrics["error_type"] = type(error).__name__
            self.error_occurred.emit("Cannot connect to Ollama. Make sure Ollama is running.")
        except requests.exceptions.Timeout as error:
            outcome = "error"
            metrics["error_type"] = type(error).__name__
            self.error_occurred.emit("ULTRON took too long to respond.")
        except Exception as error:
            outcome = "error"
            metrics["error_type"] = type(error).__name__
            self.error_occurred.emit(f"Chat error: {error}")
        finally:
            if response is not None:
                response.close()
            timing = {"model": self.model_name, "outcome": outcome}
            if first_token_seconds is not None:
                timing["time_to_first_token_seconds"] = round(first_token_seconds, 4)
            for source, target in (
                ("load_duration", "load_seconds"),
                ("prompt_eval_duration", "prompt_eval_seconds"),
                ("eval_duration", "generation_seconds"),
                ("total_duration", "ollama_total_seconds"),
            ):
                value = metrics.get(source)
                if isinstance(value, (int, float)):
                    timing[target] = round(value / 1_000_000_000, 4)
            for source, target in (
                ("prompt_eval_count", "input_token_count"),
                ("eval_count", "output_token_count"),
            ):
                value = metrics.get(source)
                if isinstance(value, int):
                    timing[target] = value
            record_performance(
                "ollama.plain_chat_stream",
                time.perf_counter() - started,
                **timing,
            )
            model_manager.end_inference()
            resource_scheduler.end("inference")


class AgentWorker(QThread):
    """Runs the tool-calling agent. Confirmation dialogs are shown by the GUI thread."""
    reply_ready = Signal(str)
    error_occurred = Signal(str)
    progress = Signal(str)
    confirm_requested = Signal(str)

    def __init__(self, messages, task_context=None, model_name=None):
        super().__init__()
        self.messages = messages
        self.task_context = task_context
        self.model_name = model_name or MODEL_NAME
        self._event = threading.Event()
        self._answer = False

    def ask_confirm(self, text):
        self._answer = False
        self._event.clear()
        self.confirm_requested.emit(text)
        self._event.wait(120)
        return self._answer

    def provide_answer(self, answer):
        self._answer = bool(answer)
        self._event.set()

    def run(self):
        try:
            reply = run_agent(
                self.messages,
                self.ask_confirm,
                self.progress.emit,
                self.isInterruptionRequested,
                self.task_context,
                model_name=self.model_name,
            )
            self.reply_ready.emit(reply)
        except requests.exceptions.Timeout:
            self.error_occurred.emit("ULTRON took too long to respond.")
        except Exception as error:
            self.error_occurred.emit(f"Agent error: {error}")


class FuncWorker(QThread):
    """Runs a slow function (like AI file generation) without freezing the window."""
    done = Signal(bool, object)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def run(self):
        try:
            self.done.emit(True, self.fn())
        except Exception as error:
            self.done.emit(False, str(error))


class SpeechWorker(QThread):
    error_occurred = Signal(str)

    def __init__(self, text):
        super().__init__()
        self.text = text
        self._engine = None
        self._lock = threading.Lock()

    def stop_speech(self):
        with self._lock:
            if self._engine:
                try:
                    self._engine.stop()
                except Exception:
                    pass

    @timed("voice.speech_playback")
    def run(self):
        com_ready = False
        try:
            try:
                import pythoncom
                pythoncom.CoInitialize()
                com_ready = True
            except Exception:
                pass
            engine = pyttsx3.init()
            with self._lock:
                self._engine = engine
            engine.setProperty("rate", 175)
            engine.say(self.text)
            engine.runAndWait()
            engine.stop()
        except Exception as error:
            self.error_occurred.emit(f"Speech error: {error}")
        finally:
            if com_ready:
                try:
                    pythoncom.CoUninitialize()
                except Exception:
                    pass


class VoiceInputWorker(QThread):
    text_recognized = Signal(str)
    error_occurred = Signal(str)          # real problems (shown in chat)
    status_changed = Signal(str, str)     # (orb state, message) - not shown in chat
    retry_needed = Signal(str)            # nothing was heard; listen again

    @timed("voice.input_total")
    def run(self):
        global _whisper_model

        if _whisper_model is None:
            self.error_occurred.emit("Voice recognition is still loading. Please wait a moment.")
            return
        try:
            sd.check_input_settings(samplerate=SAMPLE_RATE, channels=1, dtype="float32")
        except Exception as error:
            self.error_occurred.emit(f"No usable microphone input device was found: {error}")
            return

        audio_queue = queue.Queue()
        audio_chunks = []
        pre_roll = deque(maxlen=5)
        silence_limit = 1.0
        max_recording_seconds = 15
        silence_threshold = 0.005

        try:
            def audio_callback(indata, frames, time_info, status):
                if status:
                    print("Microphone status:", status)
                audio_queue.put(indata.copy())

            self.status_changed.emit("listening", "Listening... speak now")

            speech_started = False
            silent_seconds = 0.0
            recorded_seconds = 0.0

            with measure_performance("voice.recording"):
                with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                                    blocksize=1600, callback=audio_callback):
                    while recorded_seconds < max_recording_seconds and not self.isInterruptionRequested():
                        try:
                            chunk = audio_queue.get(timeout=1).reshape(-1)
                        except queue.Empty:
                            continue
                        duration = len(chunk) / SAMPLE_RATE
                        recorded_seconds += duration
                        volume = float(np.sqrt(np.mean(chunk ** 2)))

                        if not speech_started:
                            pre_roll.append(chunk)

                        if volume >= silence_threshold:
                            if not speech_started:
                                speech_started = True
                                audio_chunks.extend(list(pre_roll))
                                pre_roll.clear()
                            else:
                                audio_chunks.append(chunk)
                            silent_seconds = 0.0
                        elif speech_started:
                            audio_chunks.append(chunk)
                            silent_seconds += duration

                        if speech_started and silent_seconds >= silence_limit:
                            break

            if self.isInterruptionRequested():
                return

            if not audio_chunks:
                self.retry_needed.emit("I didn't hear speech. Listening again...")
                return

            audio = np.concatenate(audio_chunks)
            self.status_changed.emit("processing", "Recognizing your speech...")

            with measure_performance("voice.transcription", model=WHISPER_MODEL_SIZE):
                allowed, scheduling_error = resource_scheduler.begin("whisper")
                if not allowed:
                    self.error_occurred.emit(scheduling_error)
                    return
                try:
                    segments, info = _whisper_model.transcribe(
                        audio,
                        language=None,
                        beam_size=3,
                        best_of=3,
                        temperature=0.0,
                        vad_filter=True,
                        condition_on_previous_text=False,
                        initial_prompt=(
                            "The speaker gives computer commands in English, Urdu, and Roman Urdu. "
                            "Common computer commands: open Notepad, open Calculator, open Chrome, "
                            "write hello world, type hello world, create a file, create a folder, "
                            "take a screenshot. Common names: ULTRON, Desktop, Documents, Downloads, "
                            "Pictures, Music, Videos, Python, C plus plus, HTML, CSS, JavaScript, "
                            "Notepad, Chrome, Calculator, University, Projects. "
                            "Roman Urdu examples: folder bana do, file banao, desktop par, "
                            "documents mein, kholo, open kar do."
                        ),
                    )
                finally:
                    resource_scheduler.end("whisper")
                recognized_text = " ".join(segment.text.strip() for segment in segments).strip()

            if recognized_text:
                print("Detected speech language:", info.language)
                self.text_recognized.emit(recognized_text)
            else:
                self.retry_needed.emit("I couldn't recognize the speech. Listening again...")

        except Exception as error:
            self.error_occurred.emit(f"Voice input error: {error}")


# --------------------------------------------------------------------------
# UI widgets
# --------------------------------------------------------------------------

class ChatView(QTextBrowser):
    """Chat display that renders user and assistant messages as clean bubbles."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.stream_active = False
        self.setReadOnly(True)
        self.setOpenExternalLinks(False)
        self.setStyleSheet("""
            QTextBrowser {
                background: #0b1020;
                color: #e5e7eb;
                border: none;
                padding: 18px 22px;
                selection-background-color: #334a78;
                font-size: 14px;
            }
        """)

    def begin_stream(self):
        from PySide6.QtGui import QTextBlockFormat, QTextCharFormat, QTextCursor

        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.insertBlock()
        block_format = QTextBlockFormat()
        block_format.setBackground(QColor("#151e31"))
        block_format.setLeftMargin(12)
        block_format.setRightMargin(22)
        block_format.setTopMargin(8)
        block_format.setBottomMargin(8)
        cursor.setBlockFormat(block_format)
        heading = QTextCharFormat()
        heading.setForeground(QColor("#7dd3fc"))
        heading.setFontPointSize(10)
        heading.setFontWeight(700)
        cursor.insertText("ULTRON", heading)
        cursor.insertBlock()
        cursor.setBlockFormat(block_format)
        body = QTextCharFormat()
        body.setForeground(QColor("#e5e7eb"))
        body.setFontPointSize(14)
        cursor.setCharFormat(body)
        self.setTextCursor(cursor)
        self.stream_active = True

    def append_stream_chunk(self, text):
        if not self.stream_active or not text:
            return
        from PySide6.QtGui import QTextCharFormat, QTextCursor

        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.End)
        body = QTextCharFormat()
        body.setForeground(QColor("#e5e7eb"))
        body.setFontPointSize(14)
        cursor.setCharFormat(body)
        cursor.insertText(str(text))
        self.setTextCursor(cursor)
        self.ensureCursorVisible()

    def finish_stream(self):
        if not self.stream_active:
            return
        from PySide6.QtGui import QTextBlockFormat, QTextCharFormat, QTextCursor

        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.insertBlock()
        cursor.setBlockFormat(QTextBlockFormat())
        cursor.setCharFormat(QTextCharFormat())
        self.setTextCursor(cursor)
        self.stream_active = False

    def append(self, message):
        from html import escape
        from PySide6.QtGui import QTextCursor

        raw = str(message)
        safe = escape(raw).replace("\n", "<br>")
        if raw.startswith("You (voice):") or raw.startswith("You:"):
            bubble = f"""
            <table width="100%" cellspacing="0" cellpadding="0"><tr><td align="right">
              <table width="72%" cellspacing="0" cellpadding="0"><tr><td bgcolor="#263b63" style="border:1px solid #49699d; padding:12px;">
                <font color="#b8d0ff" size="2"><b>YOU</b></font><br>
                <font color="#ffffff" size="3">{safe}</font>
              </td></tr></table>
            </td></tr></table><br>
            """
        elif raw.startswith("ULTRON is thinking") or raw.startswith("Listening") or raw.startswith("Recognizing"):
            bubble = f'<p style="color:#93a4c2; margin:8px 4px;">◌ &nbsp;{safe}</p>'
        else:
            content = safe[len("ULTRON:"):].strip() if raw.startswith("ULTRON:") else safe
            bubble = f"""
            <table width="100%" cellspacing="0" cellpadding="0"><tr><td align="left">
              <table width="82%" cellspacing="0" cellpadding="0"><tr><td bgcolor="#151e31" style="border:1px solid #30415f; padding:12px;">
                <font color="#7dd3fc" size="2"><b>ULTRON</b></font><br>
                <font color="#e5e7eb" size="3">{content}</font>
              </td></tr></table>
            </td></tr></table><br>
            """
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.insertHtml(bubble)
        self.setTextCursor(cursor)
        self.ensureCursorVisible()


class VoiceOrb(QWidget):
    """Animated ULTRON orb; its pulse speed reflects the current voice state."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(260, 260)
        self.phase = 0.0
        self.state = "ready"
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.animate)
        self.timer.start(30)

    def set_state(self, state):
        self.state = state
        self.update()

    def animate(self):
        self.phase = (self.phase + (0.12 if self.state == "listening" else 0.075)) % (2 * math.pi)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        cx, cy = self.width() / 2, self.height() / 2
        base = min(self.width(), self.height()) * 0.27
        pulse = 1 + math.sin(self.phase) * (0.075 if self.state in ("listening", "speaking") else 0.025)
        if self.state == "listening":
            color = QColor("#38bdf8")
        elif self.state == "speaking":
            color = QColor("#a78bfa")
        elif self.state == "processing":
            color = QColor("#fbbf24")
        else:
            color = QColor("#60a5fa")

        for index in range(3):
            offset = (self.phase * 22 + index * 28) % 42
            radius = base * (1.25 + index * 0.34) + offset * 0.32
            alpha = max(22, 105 - index * 23 - int(offset * 1.2))
            painter.setPen(QPen(QColor(color.red(), color.green(), color.blue(), alpha), 2.0))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(int(cx - radius), int(cy - radius), int(radius * 2), int(radius * 2))

        radius = base * pulse
        gradient = QRadialGradient(cx - radius * 0.25, cy - radius * 0.3, radius * 1.6)
        gradient.setColorAt(0, QColor(255, 255, 255, 245))
        gradient.setColorAt(0.18, color.lighter(155))
        gradient.setColorAt(0.68, color.darker(135))
        gradient.setColorAt(1, QColor("#10182a"))
        painter.setPen(QPen(color.lighter(150), 2))
        painter.setBrush(gradient)
        painter.drawEllipse(int(cx - radius), int(cy - radius), int(radius * 2), int(radius * 2))
        painter.setPen(QColor("#ffffff"))
        font = painter.font()
        font.setBold(True)
        font.setPointSize(25)
        painter.setFont(font)
        painter.drawText(self.rect(), Qt.AlignCenter, "U")


class DesktopTaskWorker(QThread):
    """Runs a fixed list of steps (from the fast parser or Notepad follow-ups)."""
    task_finished = Signal(bool, str)

    def __init__(self, steps):
        super().__init__()
        self.steps = steps

    @timed("windows.desktop_task")
    def run(self):
        try:
            pyautogui, pyperclip = get_gui()
        except RuntimeError as error:
            self.task_finished.emit(False, str(error))
            return

        results = []
        focus_target = None  # window we confirmed earlier; keep typing into it

        def ensure_focus():
            if focus_target and focus_window(focus_target) is False:
                raise RuntimeError(f"I couldn't bring {focus_target} to the front, so I stopped before sending keys.")

        try:
            for step in self.steps:
                kind = step.get("type")

                if kind == "open_app":
                    target = str(step.get("target", "")).strip()
                    if not target or not find_and_open_app(target):
                        raise RuntimeError(f"I couldn't find the app '{target}'.")
                    seen = wait_for_window(target, 8)
                    if seen is True:
                        focus_target = target
                        results.append(f"Opened {target} (window confirmed)")
                    elif seen is False:
                        focus_target = None
                        results.append(f"Launched {target}, but I couldn't confirm its window appeared")
                    else:
                        results.append(f"Launched {target}")

                elif kind == "open_website":
                    target = str(step.get("target", "")).strip()
                    if not re.fullmatch(r"(?:https?://)?[a-zA-Z0-9.-]+(?:/[^\s]*)?", target):
                        raise ValueError("The website address was not valid.")
                    url = target if target.startswith(("http://", "https://")) else "https://" + target
                    webbrowser.open(url)
                    results.append(f"Opened {url}")

                elif kind == "type":
                    value = step.get("text", "")
                    if not isinstance(value, str) or len(value) > 4000:
                        raise ValueError("Text must be a string of up to 4,000 characters.")
                    ensure_focus()
                    paste_text(value)
                    results.append("Typed the requested text")

                elif kind == "press":
                    norm = validate_keys([str(step.get("key", ""))])
                    ensure_focus()
                    send_keys(norm)
                    results.append(f"Pressed {norm[0]}")

                elif kind == "hotkey":
                    norm = validate_keys(step.get("keys", []))
                    if len(norm) < 2:
                        raise ValueError("A keyboard shortcut must contain 2 or 3 keys.")
                    ensure_focus()
                    send_keys(norm)
                    results.append("Used keyboard shortcut " + "+".join(norm))

                elif kind == "click":
                    x, y = step.get("x"), step.get("y")
                    if not isinstance(x, int) or not isinstance(y, int):
                        raise ValueError("Click coordinates must be whole numbers.")
                    width, height = pyautogui.size()
                    if not (0 <= x < width and 0 <= y < height):
                        raise ValueError("The click coordinates are outside the screen.")
                    pyautogui.click(x, y)
                    results.append(f"Clicked screen position {x}, {y}")

                elif kind in {"right_click", "double_click", "drag"}:
                    x, y = step.get("x"), step.get("y")
                    if not isinstance(x, int) or not isinstance(y, int):
                        raise ValueError("Mouse coordinates must be whole numbers.")
                    width, height = pyautogui.size()
                    if not (0 <= x < width and 0 <= y < height):
                        raise ValueError("The mouse coordinates are outside the screen.")
                    if kind == "right_click":
                        pyautogui.rightClick(x, y)
                        results.append(f"Right-clicked screen position {x}, {y}")
                    elif kind == "double_click":
                        pyautogui.doubleClick(x, y)
                        results.append(f"Double-clicked screen position {x}, {y}")
                    else:
                        x2, y2 = step.get("x2"), step.get("y2")
                        if not isinstance(x2, int) or not isinstance(y2, int):
                            raise ValueError("Drag destination coordinates must be whole numbers.")
                        if not (0 <= x2 < width and 0 <= y2 < height):
                            raise ValueError("Drag destination is outside the screen.")
                        pyautogui.moveTo(x, y)
                        pyautogui.dragTo(x2, y2, duration=0.45)
                        results.append(f"Dragged from {x}, {y} to {x2}, {y2}")

                elif kind == "scroll":
                    amount = step.get("amount", 0)
                    if not isinstance(amount, int) or not -10 <= amount <= 10:
                        raise ValueError("Scroll amount must be between -10 and 10.")
                    pyautogui.scroll(amount)
                    results.append("Scrolled the active window")

                elif kind == "wait":
                    seconds = step.get("seconds", 1)
                    if not isinstance(seconds, (int, float)) or not 0 <= seconds <= 10:
                        raise ValueError("Wait duration must be between 0 and 10 seconds.")
                    time.sleep(seconds)
                    results.append(f"Waited {seconds} seconds")

                elif kind == "screenshot":
                    ok, info = tool_take_screenshot({}, None)
                    if not ok:
                        raise RuntimeError(info)
                    results.append(info)

                else:
                    raise ValueError(f"Unsupported desktop action: {kind}")

            self.task_finished.emit(True, "Task completed:\n" + "\n".join(f"• {item}" for item in results))
        except Exception as error:
            done = ("\nDone before the error:\n" + "\n".join(f"• {item}" for item in results)) if results else ""
            self.task_finished.emit(False, f"Desktop task stopped: {error}{done}")


# --------------------------------------------------------------------------
# Main window
# --------------------------------------------------------------------------

ACTION_WORDS = (
    r"\b(?:open|launch|start|create|make|find|search|edit|update|change|modify|write|type|click|"
    r"press|scroll|screenshot|take|close|delete|remove|lock|mute|volume|louder|quieter|focus|"
    r"generate|prepare|draft|build|export|save|copy|move|rename|install|"
    r"minimize|maximize|battery|cpu|ram|wifi|bluetooth|settings)\b"
    r"|\b(?:banao|bana\s+do|kholo|open\s+kar\s+do|chala\s+do|band\s+kar|delete\s+kar)\b"
)


class UltronApp(QWidget):
    @timed("ui.window_initialization")
    def __init__(self):
        super().__init__()

        self.setWindowTitle("ULTRON | AI Desktop Assistant")
        self.resize(1120, 760)
        self.setMinimumSize(850, 600)

        self.messages = [{"role": "system", "content": SYSTEM_MESSAGE}]
        self.folder_search_worker = None
        self.desktop_task_worker = None
        self.agent_worker = None
        self.bg_workers = []
        self.workflow_store = WorkflowStore(
            ultron_app_data_dir() / "ultron_workflows.sqlite3"
        )
        self.settings_store = SettingsStore(
            ultron_app_data_dir() / "ultron_settings.sqlite3"
        )
        global MODEL_NAME
        MODEL_NAME = self.settings_store.get("model", MODEL_NAME)
        # Tracks the document ULTRON most recently opened/created in Notepad.
        self.active_document_app = None
        self.active_document_path = None
        self.active_document_unsaved = False
        self.pending_folder_matches = []
        self.agent_reply_mode = False
        self.awaiting_agent_clarification = False
        self.chat_worker = None
        self.speech_worker = None
        self.voice_worker = None
        self.voice_retry = False
        self.whisper_loader = None
        self.whisper_ready = False
        self.voice_load_pending = False
        self.release_whisper_after_capture = False
        self.speak_mode_active = False
        self.voice_page = None
        self.voice_orb = None
        self.voice_status = None
        self.task_context = TaskContext()

        self.setStyleSheet("""
            QWidget { background: #0b1020; color: #e5e7eb; font-family: 'Segoe UI'; font-size: 13px; }
            QFrame#Sidebar { background: #10182a; border-right: 1px solid #202c42; }
            QLabel#Brand { color: #f8fafc; font-size: 22px; font-weight: 800; letter-spacing: 2px; }
            QLabel#BrandSub { color: #8292ad; font-size: 11px; }
            QLabel#Section { color: #71819d; font-size: 10px; font-weight: 700; letter-spacing: 1.5px; }
            QLabel#Status { color: #86efac; font-size: 11px; font-weight: 700; }
            QLabel#PageTitle { color: #f8fafc; font-size: 18px; font-weight: 700; }
            QLabel#Muted { color: #8493ad; font-size: 12px; }
            QPushButton { background: #1a2740; color: #dbeafe; border: 1px solid #2a3a58;
                          border-radius: 9px; padding: 10px 14px; font-weight: 600; }
            QPushButton:hover { background: #243858; border-color: #42618f; }
            QPushButton:pressed { background: #17243a; }
            QPushButton:disabled { color: #65738a; background: #151e2f; border-color: #202b40; }
            QPushButton#PrimaryButton { background: #2563eb; color: white; border: 1px solid #3b82f6; padding: 11px 18px; }
            QPushButton#PrimaryButton:hover { background: #3478f6; }
            QPushButton#VoiceButton { background: #172b43; border: 1px solid #315477; color: #bae6fd; }
            QLineEdit { background: #131d30; color: #f1f5f9; border: 1px solid #2a3953; border-radius: 12px;
                        padding: 14px 16px; selection-background-color: #2563eb; font-size: 14px; }
            QLineEdit:focus { border: 1px solid #3b82f6; }
            QCheckBox { color: #b7c4d8; spacing: 8px; }
            QCheckBox::indicator { width: 16px; height: 16px; }
            QCheckBox::indicator:unchecked { background: #17243a; border: 1px solid #43536d; border-radius: 4px; }
            QCheckBox::indicator:checked { background: #2563eb; border: 1px solid #60a5fa; border-radius: 4px; }
        """)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(225)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(18, 24, 18, 20)
        side_layout.setSpacing(14)

        brand = QLabel("✦  ULTRON")
        brand.setObjectName("Brand")
        side_layout.addWidget(brand)
        brand_sub = QLabel("OFFLINE AI DESKTOP ASSISTANT")
        brand_sub.setObjectName("BrandSub")
        side_layout.addWidget(brand_sub)
        side_layout.addSpacing(22)

        new_chat_button = QPushButton("＋   New conversation")
        new_chat_button.clicked.connect(lambda: self.clear_chat())
        side_layout.addWidget(new_chat_button)
        workflow_button = QPushButton("▤   Task history")
        workflow_button.clicked.connect(lambda: self.show_workflow_history())
        side_layout.addWidget(workflow_button)
        settings_button = QPushButton("⚙   Settings")
        settings_button.clicked.connect(lambda: self.show_settings())
        side_layout.addWidget(settings_button)

        section = QLabel("WORKSPACE")
        section.setObjectName("Section")
        side_layout.addSpacing(14)
        side_layout.addWidget(section)
        workspace_label = QLabel("◉   AI Assistant\n\n▣   File & Folder Tools\n\n◌   Voice Control")
        workspace_label.setObjectName("Muted")
        workspace_label.setStyleSheet("line-height: 1.8;")
        side_layout.addWidget(workspace_label)
        side_layout.addStretch(1)

        self.speak_checkbox = QCheckBox("Speak replies")
        self.speak_checkbox.setChecked(True)
        side_layout.addWidget(self.speak_checkbox)
        side_footer = QLabel(f"LOCAL MODEL  •  {MODEL_NAME.upper()}")
        side_footer.setObjectName("BrandSub")
        side_layout.addWidget(side_footer)
        root.addWidget(sidebar)

        self.mode_stack = QStackedWidget()
        root.addWidget(self.mode_stack, 1)

        chat_page = QWidget()
        self.mode_stack.addWidget(chat_page)

        main = QVBoxLayout(chat_page)
        main.setContentsMargins(26, 22, 26, 22)
        main.setSpacing(14)

        top_bar = QHBoxLayout()
        heading_column = QVBoxLayout()
        page_title = QLabel("AI Assistant")
        page_title.setObjectName("PageTitle")
        heading_column.addWidget(page_title)
        subtitle = QLabel("Your private assistant for conversations and desktop tasks")
        subtitle.setObjectName("Muted")
        heading_column.addWidget(subtitle)
        top_bar.addLayout(heading_column)
        top_bar.addStretch(1)

        self.status_label = QLabel("●  STARTING")
        self.status_label.setObjectName("Status")
        top_bar.addWidget(self.status_label)
        self.model_status_label = QLabel("MODEL  •  BALANCED")
        self.model_status_label.setObjectName("Muted")
        top_bar.addWidget(self.model_status_label)
        self.clear_button = QPushButton("Clear chat")
        self.clear_button.clicked.connect(lambda: self.clear_chat())
        top_bar.addWidget(self.clear_button)
        main.addLayout(top_bar)

        divider = QFrame()
        divider.setFrameShape(QFrame.HLine)
        divider.setStyleSheet("color:#202c42; background:#202c42; max-height:1px;")
        main.addWidget(divider)

        self.chat = ChatView()
        main.addWidget(self.chat, 1)

        input_panel = QFrame()
        input_panel.setStyleSheet("QFrame { background:#10182a; border:1px solid #202c42; border-radius:16px; }")
        input_layout = QHBoxLayout(input_panel)
        input_layout.setContentsMargins(12, 10, 12, 10)
        input_layout.setSpacing(9)

        self.input_box = QLineEdit()
        self.input_box.setPlaceholderText("Message ULTRON or give a desktop command...")
        # Lambdas matter: QPushButton.clicked passes a bool that would be taken as the message text.
        self.input_box.returnPressed.connect(lambda: self.send_message())
        self.send_button = QPushButton("Send  ➤")
        self.send_button.setObjectName("PrimaryButton")
        self.send_button.clicked.connect(lambda: self.send_message())
        self.voice_button = QPushButton("🎙  Speak Mode")
        self.voice_button.setObjectName("VoiceButton")
        self.voice_button.setEnabled(False)
        self.voice_button.clicked.connect(lambda: self.toggle_speak_mode())

        self.stop_button = QPushButton("■  Stop")
        self.stop_button.setStyleSheet(
            "QPushButton { background:#7f1d1d; color:#fee2e2; border:1px solid #b91c1c; }"
            "QPushButton:hover { background:#991b1b; }"
            "QPushButton:disabled { background:#151e2f; color:#65738a; border:1px solid #202b40; }")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(lambda: self.stop_agent())

        input_layout.addWidget(self.input_box, 1)
        input_layout.addWidget(self.stop_button)
        input_layout.addWidget(self.voice_button)
        input_layout.addWidget(self.send_button)
        main.addWidget(input_panel)

        footer = QLabel("ULTRON can chat, open apps and websites, control windows, search folders, and create or edit files.")
        footer.setObjectName("Muted")
        footer.setAlignment(Qt.AlignCenter)
        main.addWidget(footer)

        workflow_page = QWidget()
        workflow_layout = QVBoxLayout(workflow_page)
        workflow_layout.setContentsMargins(26, 22, 26, 22)
        workflow_layout.setSpacing(14)

        workflow_title = QLabel("Task History")
        workflow_title.setObjectName("PageTitle")
        workflow_layout.addWidget(workflow_title)

        workflow_buttons = QHBoxLayout()
        refresh_workflows = QPushButton("Refresh")
        refresh_workflows.clicked.connect(lambda: self.refresh_workflow_history())
        cancel_workflow = QPushButton("Cancel selected")
        cancel_workflow.clicked.connect(lambda: self.cancel_selected_workflow())
        resume_workflow = QPushButton("Resume selected")
        resume_workflow.clicked.connect(lambda: self.resume_selected_workflow())
        retry_workflow = QPushButton("Retry failed steps")
        retry_workflow.clicked.connect(lambda: self.retry_selected_workflow())
        workflow_buttons.addWidget(refresh_workflows)
        workflow_buttons.addWidget(cancel_workflow)
        workflow_buttons.addWidget(resume_workflow)
        workflow_buttons.addWidget(retry_workflow)
        workflow_buttons.addStretch(1)
        workflow_layout.addLayout(workflow_buttons)

        self.workflow_table = QTableWidget(0, 4)
        self.workflow_table.setHorizontalHeaderLabels(["Workflow", "Status", "Request", "Updated"])
        self.workflow_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.workflow_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.workflow_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.workflow_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.workflow_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.workflow_table.setSelectionMode(QTableWidget.SingleSelection)
        self.workflow_table.itemSelectionChanged.connect(self.refresh_workflow_detail)
        workflow_layout.addWidget(self.workflow_table, 2)

        self.workflow_detail = QTextBrowser()
        self.workflow_detail.setOpenExternalLinks(False)
        workflow_layout.addWidget(self.workflow_detail, 1)
        self.mode_stack.addWidget(workflow_page)

        settings_page = QWidget()
        settings_layout = QVBoxLayout(settings_page)
        settings_layout.setContentsMargins(26, 22, 26, 22)
        settings_layout.setSpacing(14)
        settings_title = QLabel("Settings")
        settings_title.setObjectName("PageTitle")
        settings_layout.addWidget(settings_title)

        settings_layout.addWidget(QLabel("Ollama model"))
        self.settings_model = QLineEdit()
        self.settings_model.setReadOnly(True)
        settings_layout.addWidget(self.settings_model)

        settings_layout.addWidget(QLabel("Model strategy"))
        self.settings_model_strategy = QComboBox()
        self.settings_model_strategy.addItem("Balanced Mode", "balanced")
        self.settings_model_strategy.addItem("Performance Mode", "performance")
        self.settings_model_strategy.addItem("Quality Mode", "quality")
        settings_layout.addWidget(self.settings_model_strategy)

        settings_layout.addWidget(QLabel("Per-request model override"))
        self.settings_model_override = QComboBox()
        self.settings_model_override.addItem("Use strategy", "")
        self.settings_model_override.addItem("Qwen 2.5 3B", "3b")
        self.settings_model_override.addItem("Qwen 2.5 7B", "7b")
        settings_layout.addWidget(self.settings_model_override)

        self.model_availability_label = QLabel("Checking local Ollama models...")
        settings_layout.addWidget(self.model_availability_label)

        self.settings_voice_input = QCheckBox("Enable voice input")
        self.settings_voice_output = QCheckBox("Enable voice output")
        self.settings_confirmations = QCheckBox("Require confirmation for high-impact actions")
        self.settings_confirmations.setChecked(True)
        self.settings_confirmations.setEnabled(False)
        self.settings_startup_speak = QCheckBox("Enter Speak Mode automatically after voice loads")
        self.settings_workflow_logging = QCheckBox("Persist workflow history")
        settings_layout.addWidget(self.settings_voice_input)
        settings_layout.addWidget(self.settings_voice_output)
        settings_layout.addWidget(self.settings_confirmations)
        settings_layout.addWidget(self.settings_startup_speak)
        settings_layout.addWidget(self.settings_workflow_logging)

        settings_layout.addWidget(QLabel("Tesseract executable path"))
        self.settings_ocr_path = QLineEdit()
        settings_layout.addWidget(self.settings_ocr_path)

        save_settings = QPushButton("Save Settings")
        save_settings.clicked.connect(lambda: self.save_settings())
        settings_layout.addWidget(save_settings)
        settings_layout.addStretch(1)
        self.mode_stack.addWidget(settings_page)

        self.voice_page = QWidget()
        self.voice_page.setStyleSheet("background:#080e1c;")
        voice_layout = QVBoxLayout(self.voice_page)
        voice_layout.setContentsMargins(35, 28, 35, 28)
        voice_layout.setSpacing(14)

        voice_title = QLabel("ULTRON")
        voice_title.setAlignment(Qt.AlignCenter)
        voice_title.setStyleSheet("color:#f8fafc; font-size:28px; font-weight:800; letter-spacing:4px;")
        voice_layout.addWidget(voice_title)

        voice_subtitle = QLabel("SPEAK MODE")
        voice_subtitle.setAlignment(Qt.AlignCenter)
        voice_subtitle.setStyleSheet("color:#7187a8; font-size:11px; font-weight:700; letter-spacing:3px;")
        voice_layout.addWidget(voice_subtitle)
        voice_layout.addStretch(1)

        self.voice_orb = VoiceOrb()
        self.voice_orb.setMinimumSize(280, 280)
        voice_layout.addWidget(self.voice_orb, 0, Qt.AlignCenter)

        self.voice_status = QLabel("Ready when you are")
        self.voice_status.setAlignment(Qt.AlignCenter)
        self.voice_status.setStyleSheet("color:#9fb2ce; font-size:15px;")
        voice_layout.addWidget(self.voice_status)

        voice_hint = QLabel("Speak naturally. ULTRON will listen and reply.")
        voice_hint.setAlignment(Qt.AlignCenter)
        voice_hint.setStyleSheet("color:#64748b; font-size:12px;")
        voice_layout.addWidget(voice_hint)
        voice_layout.addStretch(1)

        self.stop_speech_button = QPushButton("Stop Speaking")
        self.stop_speech_button.setMinimumWidth(190)
        self.stop_speech_button.clicked.connect(lambda: self.stop_speech())
        voice_layout.addWidget(self.stop_speech_button, 0, Qt.AlignCenter)

        self.text_mode_button = QPushButton("Switch to Text Mode")
        self.text_mode_button.setMinimumWidth(190)
        self.text_mode_button.clicked.connect(lambda: self.switch_to_text_mode())
        voice_layout.addWidget(self.text_mode_button, 0, Qt.AlignCenter)

        self.mode_stack.addWidget(self.voice_page)
        self.mode_stack.setCurrentWidget(chat_page)
        self.load_settings()

        self.chat.append("ULTRON: Hello! I'm ULTRON. How can I help you today?")
        self.chat.append("ULTRON: Voice recognition loads the first time you enter Speak Mode.")
        QTimer.singleShot(1200, lambda: threading.Thread(
            target=self.check_first_run_dependencies,
            daemon=True,
        ).start())

        # Warm the Start Menu app cache so the first "open app" is fast.
        threading.Thread(target=get_start_apps, daemon=True).start()

        voice_input_enabled = self.settings_store.get("voice_input", "true").lower() == "true"
        self.voice_button.setEnabled(voice_input_enabled)
        if voice_input_enabled and self.settings_store.get("startup_speak", "false").lower() == "true":
            self.voice_load_pending = True
            self.ensure_whisper_loaded()

    # ---- status helpers -------------------------------------------------

    def set_status(self, text, color="#86efac"):
        self.status_label.setText(f"●  {text.upper()}")
        self.status_label.setStyleSheet(f"color:{color}; font-size:11px; font-weight:700;")

    @timed("setup.first_run_checks")
    def check_first_run_dependencies(self):
        model = self.settings_store.get("model", MODEL_NAME)
        ollama_ok, ollama_message = check_ollama(model)
        microphone_ok, microphone_message = check_microphone()
        optional = check_optional_dependencies()
        browser_status = optional["browser"]
        ocr_status = optional["ocr"]
        lines = [
            ollama_message,
            microphone_message,
            browser_status.message,
            ocr_status.message,
        ]
        reply = "First-run dependency check:\n• " + "\n• ".join(lines)
        QTimer.singleShot(0, lambda: self.chat.append("ULTRON: " + reply))
        if not ollama_ok or not microphone_ok:
            QTimer.singleShot(0, lambda: self.set_status("Setup needed", "#fca5a5"))

    def set_voice_state(self, state, message=None):
        if self.voice_orb:
            self.voice_orb.set_state(state)
        labels = {
            "ready": "Ready when you are",
            "listening": "Listening... speak now",
            "processing": "Understanding your words...",
            "speaking": "ULTRON is speaking...",
        }
        if self.voice_status:
            self.voice_status.setText(message or labels.get(state, "Speak Mode"))

    def run_in_background(self, fn, on_done):
        """Run fn() off the GUI thread. on_done(ok, payload) is called on the GUI thread."""
        worker = FuncWorker(fn)
        self.bg_workers.append(worker)
        self.set_controls_enabled(False)

        def finished(ok, payload):
            self.set_controls_enabled(True)
            on_done(ok, payload)

        worker.done.connect(finished)
        worker.finished.connect(lambda: self.bg_workers.remove(worker) if worker in self.bg_workers else None)
        worker.start()

    # ---- voice mode -----------------------------------------------------

    def ensure_whisper_loaded(self):
        if self.settings_store.get("voice_input", "true").lower() != "true":
            self.voice_load_pending = False
            self.show_error("Voice input is disabled in Settings.")
            return
        if _whisper_model is not None:
            self.whisper_loaded()
            return
        if self.whisper_loader and self.whisper_loader.isRunning():
            return

        self.voice_button.setText("Loading voice...")
        self.voice_button.setEnabled(False)
        self.set_voice_state("processing", "Loading local voice recognition...")
        self.chat.append("ULTRON: Loading the local voice-recognition model...")
        self.whisper_loader = WhisperLoader()
        self.whisper_loader.loaded.connect(self.whisper_loaded)
        self.whisper_loader.error_occurred.connect(self.whisper_load_failed)
        self.whisper_loader.finished.connect(self.whisper_loader_finished)
        self.whisper_loader.start()

    def whisper_loaded(self):
        self.whisper_ready = True
        self.voice_button.setText("🎙  Speak Mode")
        voice_input_enabled = self.settings_store.get("voice_input", "true").lower() == "true"
        self.voice_button.setEnabled(voice_input_enabled and not self.speak_mode_active)
        requested = self.voice_load_pending
        self.voice_load_pending = False
        self.set_status("Ready")
        if not voice_input_enabled:
            self.release_whisper()
            return
        self.chat.append("ULTRON: Voice recognition is ready.")
        if requested:
            if self.speak_mode_active:
                self.start_voice_input()
            else:
                self.start_speak_mode()
        elif self.speak_mode_active:
            self.start_voice_input()
        else:
            self.release_whisper_after_capture = True

    def whisper_loader_finished(self):
        if (
            self.release_whisper_after_capture
            and not self.speak_mode_active
            and not (self.voice_worker and self.voice_worker.isRunning())
        ):
            self.release_whisper_after_capture = False
            with measure_performance("voice.model_unload"):
                unload_whisper_model()
            self.whisper_ready = False
            self.voice_button.setText("🎙  Speak Mode")
            self.voice_button.setEnabled(
                self.settings_store.get("voice_input", "true").lower() == "true"
            )

    def whisper_load_failed(self, message):
        self.voice_load_pending = False
        self.whisper_ready = False
        if self.speak_mode_active:
            self.speak_mode_active = False
            self.mode_stack.setCurrentIndex(0)
            self.set_text_controls_enabled(True)
        self.voice_button.setText("🎙  Speak Mode")
        self.voice_button.setEnabled(
            self.settings_store.get("voice_input", "true").lower() == "true"
        )
        self.set_voice_state("ready")
        self.show_error(message)

    def release_whisper(self):
        self.release_whisper_after_capture = True
        if self.voice_worker and self.voice_worker.isRunning():
            self.voice_worker.requestInterruption()
            return
        if self.whisper_loader and self.whisper_loader.isRunning():
            return
        self.whisper_loader_finished()

    def toggle_speak_mode(self):
        if self.settings_store.get("voice_input", "true").lower() != "true":
            self.show_error("Voice input is disabled in Settings.")
            return
        if not self.whisper_ready:
            self.voice_load_pending = True
            self.ensure_whisper_loaded()
            return
        if self.speak_mode_active:
            return
        self.start_speak_mode()

    def start_speak_mode(self):
        if not self.whisper_ready or self.speak_mode_active:
            return
        self.speak_mode_active = True
        self.input_box.clear()
        self.set_text_controls_enabled(False)
        self.mode_stack.setCurrentWidget(self.voice_page)
        self.voice_button.setText("●  Speak Mode Active")
        self.voice_button.setEnabled(False)
        self.set_status("Speak mode", "#38bdf8")
        self.set_voice_state("ready")
        QTimer.singleShot(350, self.start_voice_input)

    def switch_to_text_mode(self):
        self.speak_mode_active = False
        self.voice_load_pending = False
        if self.voice_worker and self.voice_worker.isRunning():
            self.voice_worker.requestInterruption()
            self.release_whisper_after_capture = True
        elif self.whisper_loader and self.whisper_loader.isRunning():
            self.release_whisper_after_capture = True
        else:
            self.release_whisper()
        self.mode_stack.setCurrentIndex(0)
        self.set_text_controls_enabled(True)
        self.voice_button.setText("🎙  Switch to Speak Mode")
        self.voice_button.setEnabled(
            self.settings_store.get("voice_input", "true").lower() == "true"
        )
        self.set_status("Text mode", "#86efac")
        self.chat.append("ULTRON: Text Mode is active. Voice input is disabled.")

    def set_text_controls_enabled(self, enabled):
        self.input_box.setEnabled(enabled)
        self.send_button.setEnabled(enabled)

    def start_voice_input(self):
        if not self.speak_mode_active:
            return
        if not self.whisper_ready:
            self.voice_load_pending = True
            self.ensure_whisper_loaded()
            return
        if self.voice_worker and self.voice_worker.isRunning():
            return
        self.voice_retry = False
        self.voice_button.setEnabled(False)
        self.set_status("Listening", "#fbbf24")
        self.set_voice_state("listening")
        self.voice_worker = VoiceInputWorker()
        self.voice_worker.text_recognized.connect(self.voice_text_received)
        self.voice_worker.error_occurred.connect(self.show_error)
        self.voice_worker.status_changed.connect(self.voice_status_changed)
        self.voice_worker.retry_needed.connect(self.voice_retry_needed)
        self.voice_worker.finished.connect(self._voice_capture_finished)
        self.voice_worker.start()

    def voice_status_changed(self, state, message):
        self.set_voice_state(state, message)
        if state == "listening":
            self.set_status("Listening", "#fbbf24")
        else:
            self.set_status("Processing", "#fbbf24")

    def voice_retry_needed(self, message):
        self.voice_retry = True
        self.set_voice_state("ready", message)
        self.set_status("Ready")

    def _voice_capture_finished(self):
        if self.release_whisper_after_capture:
            self.release_whisper_after_capture = False
            with measure_performance("voice.model_unload"):
                unload_whisper_model()
            self.whisper_ready = False
        self.voice_button.setEnabled(
            self.settings_store.get("voice_input", "true").lower() == "true"
            and not self.speak_mode_active
            and not self.voice_load_pending
        )
        if self.speak_mode_active and self.voice_retry:
            self.voice_retry = False
            QTimer.singleShot(700, self.start_voice_input)

    def voice_text_received(self, text):
        cleaned = text.strip()
        if re.fullmatch(r"(?:please\s+)?(?:stop|cancel|abort|ruk\s+jao|ruko)[.!?]*", cleaned, re.IGNORECASE) \
                and self.agent_worker and self.agent_worker.isRunning():
            self.stop_agent()
            return
        # Whisper sometimes hears "open" as "coupon". Correct only when an
        # app name and a desktop action are also clearly present.
        if re.match(r"^coupon\b", cleaned, re.IGNORECASE):
            has_app = re.search(r"\b(notepad|calculator|paint|word|chrome|file explorer)\b", cleaned, re.IGNORECASE)
            has_action = re.search(r"\b(write|type|enter|open|launch)\b", cleaned, re.IGNORECASE)
            if has_app and has_action:
                cleaned = re.sub(r"^coupon\b", "Open", cleaned, count=1, flags=re.IGNORECASE)
        self.send_message(cleaned, source="voice")

    # ---- folder search --------------------------------------------------

    def start_folder_search(self, folder_name):
        folder_name = folder_name.strip().strip('"')
        if not folder_name:
            self.show_error("Please tell me the folder name to search for.")
            return
        if self.folder_search_worker and self.folder_search_worker.isRunning():
            self.show_error("A folder search is already running. Please wait.")
            return
        self.pending_folder_matches = []
        self.chat.append(f"ULTRON: Searching for folders named '{folder_name}'... Search started.")
        self.set_status("Searching", "#fbbf24")
        self.folder_search_worker = FolderSearchWorker(folder_name)
        self.folder_search_worker.search_finished.connect(self.folder_search_finished)
        self.folder_search_worker.start()

    def folder_search_finished(self, folder_name, matches):
        self.pending_folder_matches = matches
        self.set_status("Ready")
        if not matches:
            self.chat.append(f"ULTRON: Search finished. No folders named '{folder_name}' were found.")
            return
        if len(matches) == 1:
            self.chat.append(f"ULTRON: Search finished. I found one matching folder:\n{matches[0]}")
            try:
                os.startfile(matches[0])
            except OSError as error:
                self.show_error(f"Couldn't open that folder: {error}")
            return
        self.chat.append(f"ULTRON: Search finished. I found {len(matches)} folders named '{folder_name}':")
        for index, path in enumerate(matches, start=1):
            self.chat.append(f"{index}. {path}")
        self.chat.append("ULTRON: Which one should I open? Say or type 'open number 2'.")

    def open_folder_choice(self, choice):
        if not self.pending_folder_matches:
            self.show_error("There isn't a folder search result to choose from.")
            return
        if choice < 1 or choice > len(self.pending_folder_matches):
            self.show_error(f"Please choose a number from 1 to {len(self.pending_folder_matches)}.")
            return
        selected_path = self.pending_folder_matches[choice - 1]
        try:
            os.startfile(selected_path)
            self.chat.append(f"ULTRON: Opening {selected_path}")
            self.pending_folder_matches = []
        except OSError as error:
            self.show_error(f"Couldn't open that folder: {error}")

    # ---- main command router -------------------------------------------

    def send_message(self, text=None, source="text"):
        global MODEL_NAME
        if source == "voice" and not self.speak_mode_active:
            return
        if source == "text" and self.speak_mode_active:
            return
        if not isinstance(text, str):
            text = self.input_box.text()
        text = text.strip()
        if not text:
            return
        self.input_box.clear()
        self.chat.append(f"You (voice): {text}" if source == "voice" else f"You: {text}")
        self.set_status("Processing", "#fbbf24")
        if source == "voice":
            self.set_voice_state("processing")

        strategy = self.settings_store.get("model_strategy", "balanced")
        override = (
            self.settings_model_override.currentData()
            if hasattr(self, "settings_model_override")
            else ""
        )
        routing = route_model(
            text,
            strategy=strategy,
            override=override,
            active_model=model_manager.active_model or MODEL_NAME,
        )
        MODEL_NAME = routing.model
        model_label = "Qwen 2.5 3B" if routing.model == LIGHT_MODEL else "Qwen 2.5 7B"
        switch_text = "Switching to " if routing.switch_required else "Using "
        self.model_status_label.setText(
            f"{switch_text}{model_label}  •  {routing.category.title()}  •  {strategy.title()} Mode"
        )
        self.chat.append(
            f"ULTRON: {switch_text}{model_label} — {routing.reason}."
        )
        if hasattr(self, "settings_model_override"):
            self.settings_model_override.setCurrentIndex(0)

        if is_compound_request(text):
            self.start_agent(text, model_name=routing.model)
            return

        # 1) Follow-ups for the Notepad document ULTRON is working on.
        save_match = re.search(
            r"\b(?:save|save this|save it)\b.*?\b(?:as|named|called)\s+([\w .-]+?)(?:\s+(?:on|to)\s+(desktop|documents|downloads))?[.!?]*$",
            text, re.IGNORECASE
        )
        if self.active_document_app == "notepad" and save_match:
            filename = save_match.group(1).strip().strip(" .")
            folder = (save_match.group(2) or "Desktop").title()
            if not Path(filename).suffix:
                filename += ".txt"
            try:
                destination = resolve_user_file_path(filename, folder)
                steps = [
                    {"type": "hotkey", "keys": ["ctrl", "s"]},
                    {"type": "wait", "seconds": 1.5},
                    {"type": "type", "text": str(destination)},
                    {"type": "press", "key": "enter"},
                    {"type": "wait", "seconds": 1},
                ]
                self.active_document_path = str(destination)
                self.active_document_unsaved = False
                self.start_desktop_task(steps)
            except Exception as error:
                self.show_error(f"Couldn't prepare the save location: {error}")
            return

        if self.active_document_app == "notepad" and re.search(
            r"\b(?:in this file|in the (?:same )?file|in this document|in notepad|this document)\b|^\s*(?:now\s+)?(?:write|type|rewrite|replace|add)\b",
            text, re.IGNORECASE
        ):
            self.chat.append("ULTRON: Preparing the document text with the local AI model...")

            def make_document():
                return generate_code_for_file(
                    "document.txt",
                    "Write the requested document content. User request: " + text +
                    "\nReturn only the finished document text. Do not include explanations or Markdown fences.",
                    "",
                )

            def document_ready(ok, payload):
                if not ok:
                    reply = f"Couldn't prepare the document: {payload}"
                    self.chat.append(f"ULTRON: {reply}")
                    self.set_status("Needs attention", "#fca5a5")
                    self.speak_or_resume(reply)
                    return
                self.active_document_unsaved = True
                self.start_desktop_task([
                    {"type": "hotkey", "keys": ["ctrl", "a"]},
                    {"type": "type", "text": payload},
                ])

            self.run_in_background(make_document, document_ready)
            return

        # A short answer to an agent clarification (for example, a requested filename)
        # belongs to the previous agent task, even if the answer contains no action verb.
        if self.awaiting_agent_clarification:
            self.awaiting_agent_clarification = False
            self.start_agent(text, model_name=routing.model)
            return

        # 2) Choosing from folder-search results.
        choice_match = re.fullmatch(r"\s*(?:open\s+)?(?:number\s+)?(\d+)\s*", text.strip().lower())
        if self.pending_folder_matches and choice_match:
            self.open_folder_choice(int(choice_match.group(1)))
            self.set_status("Ready")
            return

        # 3) Standard folders.
        normalized_text = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
        standard_folders = {
            "desktop": "Desktop", "destop": "Desktop", "desk top": "Desktop",
            "downloads": "Downloads", "download": "Downloads",
            "documents": "Documents", "document": "Documents",
            "pictures": "Pictures", "picture": "Pictures", "picture folder": "Pictures",
            "pictures folder": "Pictures", "music": "Music", "music folder": "Music",
            "videos": "Videos", "video": "Videos", "video folder": "Videos",
        }
        folder_to_open = None
        for phrase, folder_name in standard_folders.items():
            if normalized_text in {
                f"open {phrase}", f"open {phrase} folder", f"{phrase} folder ko open karo",
                f"{phrase} ko open karo", f"{phrase} kholo", f"{phrase} open karo",
            }:
                folder_to_open = folder_name
                break
        if folder_to_open:
            folder_path = known_folders()[folder_to_open.lower()]
            if folder_path.is_dir():
                try:
                    os.startfile(str(folder_path))
                    reply = f"Opening {folder_to_open}."
                    self.chat.append(f"ULTRON: {reply}")
                    self.set_status("Ready")
                    self.speak_or_resume(reply)
                except OSError as error:
                    self.show_error(f"Couldn't open {folder_to_open}: {error}")
            else:
                self.start_folder_search(folder_to_open)
            return

        folder_match = re.match(r"^\s*(?:open|find|search for)\s+(?:the\s+)?folder\s+(.+?)\s*$", text, re.IGNORECASE)
        if not folder_match:
            folder_match = re.match(r"^\s*(?:open|find|search for)\s+(.+?)\s+folder\s*$", text, re.IGNORECASE)
        if not folder_match:
            folder_match = re.match(r"^\s*(.+?)\s+folder\s+(?:ko\s+)?(?:open\s+karo|kholo)\s*$", text, re.IGNORECASE)
        if folder_match:
            self.start_folder_search(folder_match.group(1))
            return

        # 4) Fast local parser, then the tool-calling agent, then plain chat.
        intent = quick_detect_intent(text)
        if intent is None:
            file_edit_words = r"\b(?:edit|update|change|modify|rewrite|write|add|remove)\b"
            mentions_file = bool(re.search(r"\bfile\b|\.[a-z0-9]{1,8}\b", text, re.IGNORECASE))
            if re.search(ACTION_WORDS, text, re.IGNORECASE) or (mentions_file and re.search(file_edit_words, text, re.IGNORECASE)):
                self.start_agent(text, model_name=routing.model)
                return
            self.start_plain_chat(text, model_name=routing.model)
            return

        action = intent.get("action", "chat")
        target = intent.get("target", "").strip() if isinstance(intent.get("target", ""), str) else ""

        if action == "desktop_task":
            self.start_desktop_task(intent.get("steps", []))
            return

        if action == "create_file":
            file_name = intent.get("file_name", "")
            location = intent.get("location", "Desktop")
            content = intent.get("content", "")
            code_request = intent.get("code_request", "")

            def make_file():
                body = content
                if code_request:
                    body = generate_code_for_file(file_name, code_request)
                    if not body.strip():
                        raise ValueError("The AI generated empty content, so I did not create an empty file.")
                result = create_text_file(file_name, location, body)
                if result[0] and intent.get("open_after"):
                    try:
                        path_match = re.search(r"successfully: (.+)$", result[1])
                        if path_match:
                            os.startfile(path_match.group(1))
                            result = (True, result[1] + "\nOpened the saved document in its default text editor.")
                    except OSError as error:
                        result = (True, result[1] + f"\nThe file is saved, but I couldn't open it automatically: {error}")
                return result

            def file_done(ok, payload):
                success = bool(ok and isinstance(payload, tuple) and payload[0])
                reply = payload[1] if success else str(payload[1] if isinstance(payload, tuple) and len(payload) > 1 else payload)
                self.chat.append(f"ULTRON: {reply}")
                self.set_status("Ready" if success else "Needs attention",
                                "#86efac" if success else "#fca5a5")
                self.speak_or_resume(reply)

            if code_request:
                self.chat.append("ULTRON: Writing the requested content with the local AI model...")
            self.run_in_background(make_file, file_done)
            return

        if action == "create_folder":
            success, reply = create_folder(intent.get("folder_name", ""), intent.get("location", "Desktop"))
            self.chat.append(f"ULTRON: {reply}")
            self.set_status("Ready" if success else "Needs attention", "#86efac" if success else "#fca5a5")
            self.speak_or_resume(reply)
            return

        if action == "open_app" and target:
            try:
                opened = find_and_open_app(target)
                if opened:
                    seen = wait_for_window(target, 5)
                    reply = (f"Opened {target}." if seen is not False
                             else f"Launched {target}, but I couldn't confirm that its window appeared.")
                else:
                    reply = f"I couldn't find '{target}' in the Windows Start Menu. Check the app name or its shortcut."
            except Exception as error:
                opened, reply = False, f"I couldn't open {target}: {error}"
            self.chat.append(f"ULTRON: {reply}")
            self.set_status("Ready" if opened else "Needs attention", "#86efac" if opened else "#fca5a5")
            self.speak_or_resume(reply)
            return

        if action == "open_website" and target:
            website = target.strip().lower()
            website = re.sub(r"^(?:open|launch|visit)(?=[a-z0-9])", "", website)
            if not website.startswith(("http://", "https://")):
                website = "https://" + website
            if re.fullmatch(r"https?://[a-zA-Z0-9.-]+(?:/[^\s]*)?", website, re.IGNORECASE):
                webbrowser.open(website)
                reply = f"Opening {website}."
            else:
                reply = "I understood that you want to open a website, but I couldn't identify a valid website address."
            self.chat.append(f"ULTRON: {reply}")
            self.set_status("Ready")
            self.speak_or_resume(reply)
            return

        self.start_plain_chat(text, model_name=routing.model)

    # ---- LLM paths ------------------------------------------------------

    def start_plain_chat(self, text, model_name=None):
        self.agent_reply_mode = False
        self.messages.append({"role": "user", "content": text})
        self.set_controls_enabled(False)
        self.chat.append("ULTRON is thinking...")
        self.chat_worker = ChatWorker(self.messages.copy(), model_name=model_name)
        self.chat_worker.reply_ready.connect(self.show_reply)
        self.chat_worker.error_occurred.connect(self.worker_failed)
        self.chat_worker.stream_started.connect(self.chat.begin_stream)
        self.chat_worker.token_received.connect(self.chat.append_stream_chunk)
        self.chat_worker.finished.connect(lambda: self.set_controls_enabled(True))
        self.chat_worker.start()

    def start_agent(self, text, model_name=None):
        if self.agent_worker and self.agent_worker.isRunning():
            self.show_error("ULTRON is still working on the previous request. Please wait.")
            return
        self.agent_reply_mode = True
        self.messages.append({"role": "user", "content": text})
        self.set_controls_enabled(False)
        self.chat.append("ULTRON is thinking...")
        self.set_status("Working", "#fbbf24")
        worker = AgentWorker(self.messages.copy(), self.task_context, model_name=model_name)
        self.agent_worker = worker
        worker.reply_ready.connect(self.show_reply)
        worker.error_occurred.connect(self.worker_failed)
        worker.progress.connect(lambda line: self.chat.append(f"ULTRON: {line}"))
        worker.confirm_requested.connect(self.agent_confirm)
        worker.finished.connect(lambda: (self.set_controls_enabled(True), self.stop_button.setEnabled(False)))
        self.stop_button.setEnabled(True)
        worker.start()

    def stop_agent(self):
        if self.agent_worker and self.agent_worker.isRunning():
            self.chat.append("ULTRON: Stopping... I will finish the current step and then stop.")
            self.agent_worker.requestInterruption()
            self.agent_worker.provide_answer(False)

    def agent_confirm(self, text):
        answer = QMessageBox.question(
            self, "Confirm action", text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if self.agent_worker:
            self.agent_worker.provide_answer(answer == QMessageBox.StandardButton.Yes)

    def worker_failed(self, message):
        self.chat.finish_stream()
        self.agent_reply_mode = False
        self.awaiting_agent_clarification = False
        self.show_error(message)
        if self.speak_mode_active:
            QTimer.singleShot(1500, self.start_voice_input)

    # ---- fixed desktop step lists ---------------------------------------

    def start_desktop_task(self, steps):
        if not isinstance(steps, list) or not steps or len(steps) > 20:
            self.show_error("I couldn't prepare a valid desktop action plan.")
            return

        risky = False
        for step in steps:
            if step.get("type") == "press" and str(step.get("key", "")).lower() in {"delete", "backspace"}:
                risky = True
            if step.get("type") == "hotkey":
                keys = {str(key).lower() for key in step.get("keys", [])}
                if {"alt", "f4"}.issubset(keys) or {"ctrl", "w"}.issubset(keys) or {"ctrl", "shift", "delete"}.issubset(keys):
                    risky = True

        if risky:
            answer = QMessageBox.question(
                self, "Confirm desktop action",
                "This task includes a keyboard action that may close a window or delete content. Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                reply = "Desktop task cancelled. No keyboard actions were performed."
                self.chat.append(f"ULTRON: {reply}")
                self.set_status("Ready")
                self.speak_or_resume(reply)
                return

        if self.desktop_task_worker and self.desktop_task_worker.isRunning():
            self.show_error("A desktop task is already running. Please wait.")
            return

        for step in steps:
            if step.get("type") == "open_app" and str(step.get("target", "")).strip().lower() in {"notepad", "notepad.exe"}:
                self.active_document_app = "notepad"
                self.active_document_path = None
                self.active_document_unsaved = False
            elif step.get("type") == "type" and self.active_document_app == "notepad":
                self.active_document_unsaved = True

        self.chat.append("ULTRON: I understood your command. Starting the Windows actions...")
        self.set_status("Controlling Windows", "#fbbf24")
        self.desktop_task_worker = DesktopTaskWorker(steps)
        self.desktop_task_worker.task_finished.connect(self.desktop_task_finished)
        self.desktop_task_worker.start()

    def desktop_task_finished(self, success, message):
        self.chat.append(f"ULTRON: {message}")
        self.set_status("Ready" if success else "Needs attention", "#86efac" if success else "#fca5a5")
        self.speak_or_resume(message)

    # ---- replies, speech, errors ---------------------------------------

    def show_reply(self, answer):
        if self.chat.stream_active:
            self.chat.finish_stream()
        else:
            self.chat.append(f"ULTRON: {answer}")
        self.messages.append({"role": "assistant", "content": answer})
        if self.agent_reply_mode:
            self.awaiting_agent_clarification = (
                answer.strip().endswith("?")
                or bool(re.search(
                    r"\\b(what filename|what name|which filename|which name|please provide a filename|"
                    r"tell me the filename|choose a different filename|overwrite this file)\\b",
                    answer, re.IGNORECASE
                ))
            )
            self.agent_reply_mode = False
        self.set_status("Ready")
        self.speak_or_resume(answer)

    def speak_or_resume(self, text):
        if self.speak_checkbox.isChecked():
            self.start_speech(text)
        elif self.speak_mode_active:
            QTimer.singleShot(500, self.start_voice_input)

    def start_speech(self, text):
        # Keep speech short so long reports don't block voice mode.
        spoken = text if len(text) <= 400 else text[:400].rsplit(" ", 1)[0] + "..."
        self.speech_worker = SpeechWorker(spoken)
        self.speech_worker.error_occurred.connect(self.show_error)
        self.speech_worker.started.connect(self._speech_started)
        self.speech_worker.finished.connect(self._speech_finished)
        self.speech_worker.start()

    def stop_speech(self):
        if self.speech_worker and self.speech_worker.isRunning():
            self.speech_worker.stop_speech()
            self.speech_worker.requestInterruption()
            self.set_status("Ready")

    def _speech_started(self):
        if self.speak_mode_active:
            self.set_status("Speaking", "#a78bfa")
            self.set_voice_state("speaking")

    def _speech_finished(self):
        if self.speak_mode_active:
            self.set_voice_state("ready")
            self.set_status("Ready")
            QTimer.singleShot(450, self.start_voice_input)

    def show_error(self, message):
        self.chat.append(f"ULTRON: {message}")
        lowered = message.lower()
        if "error" in lowered or "could not" in lowered or "cannot" in lowered or "couldn't" in lowered:
            self.set_status("Needs attention", "#fca5a5")
        else:
            self.set_status("Ready")

    def set_controls_enabled(self, enabled):
        text_enabled = enabled and not self.speak_mode_active
        self.send_button.setEnabled(text_enabled)
        self.input_box.setEnabled(text_enabled)
        voice_enabled = self.settings_store.get("voice_input", "true").lower() == "true"
        self.voice_button.setEnabled(
            enabled and voice_enabled and not self.speak_mode_active and not self.voice_load_pending
        )
        self.clear_button.setEnabled(enabled)

    def show_settings(self):
        self.mode_stack.setCurrentIndex(2)
        self.load_settings()

    def load_settings(self):
        values = self.settings_store.load_all()
        self.settings_model.setText(HIGH_MODEL)
        strategy_index = self.settings_model_strategy.findData(values.get("model_strategy", "balanced"))
        self.settings_model_strategy.setCurrentIndex(strategy_index if strategy_index >= 0 else 0)
        self.settings_model_override.setCurrentIndex(0)
        available = model_manager.available_models()
        availability = []
        availability.append("3B: " + ("available" if LIGHT_MODEL in available else "missing - run ollama pull qwen2.5:3b"))
        availability.append("7B: " + ("available" if HIGH_MODEL in available else "missing - run ollama pull qwen2.5:7b-instruct-q4_K_M"))
        resident = model_manager.resident_models()
        if resident:
            availability.append("Resident: " + ", ".join(sorted(resident)))
        else:
            availability.append("Resident: none")
        self.model_availability_label.setText("  |  ".join(availability))
        self.speak_checkbox.setChecked(values["voice_output"].lower() == "true")
        self.settings_voice_input.setChecked(values["voice_input"].lower() == "true")
        self.settings_voice_output.setChecked(values["voice_output"].lower() == "true")
        self.settings_confirmations.setChecked(values["require_confirmations"].lower() == "true")
        self.settings_startup_speak.setChecked(values["startup_speak"].lower() == "true")
        self.settings_workflow_logging.setChecked(values["workflow_logging"].lower() == "true")
        self.settings_ocr_path.setText(values["ocr_tesseract_path"])
        if values["ocr_tesseract_path"]:
            os.environ["ULTRON_TESSERACT_PATH"] = values["ocr_tesseract_path"]

    def save_settings(self):
        model = self.settings_model.text().strip()
        if not model:
            self.show_error("AI model name cannot be empty.")
            return
        if model != HIGH_MODEL:
            self.show_error("The configured 7B quality model is protected. ULTRON keeps qwen2.5:7b-instruct-q4_K_M for Quality Mode.")
            return
        settings = {
            "model": model,
            "model_strategy": self.settings_model_strategy.currentData() or "balanced",
            "voice_input": "true" if self.settings_voice_input.isChecked() else "false",
            "voice_output": "true" if self.settings_voice_output.isChecked() else "false",
            "require_confirmations": "true",
            "startup_speak": "true" if self.settings_startup_speak.isChecked() else "false",
            "ocr_tesseract_path": self.settings_ocr_path.text().strip(),
            "workflow_logging": "true" if self.settings_workflow_logging.isChecked() else "false",
        }
        for key, value in settings.items():
            self.settings_store.set(key, value)
        global MODEL_NAME
        MODEL_NAME = model
        if settings["ocr_tesseract_path"]:
            os.environ["ULTRON_TESSERACT_PATH"] = settings["ocr_tesseract_path"]
        else:
            os.environ.pop("ULTRON_TESSERACT_PATH", None)
        self.speak_checkbox.setChecked(settings["voice_output"] == "true")
        if settings["voice_input"] != "true":
            self.voice_load_pending = False
            if self.speak_mode_active:
                self.switch_to_text_mode()
            else:
                self.release_whisper()
        self.voice_button.setEnabled(
            settings["voice_input"] == "true"
            and not self.speak_mode_active
            and not self.voice_load_pending
        )
        self.chat.append("ULTRON: Settings saved.")

    def clear_chat(self):
        self.chat.clear()
        self.agent_reply_mode = False
        self.awaiting_agent_clarification = False
        self.messages = [{"role": "system", "content": SYSTEM_MESSAGE}]
        self.chat.append("ULTRON: New conversation started. How can I help?")
        self.set_status("Ready")

    def show_workflow_history(self):
        self.mode_stack.setCurrentIndex(1)
        self.refresh_workflow_history()

    def _selected_workflow_id(self):
        rows = self.workflow_table.selectionModel().selectedRows()
        if not rows:
            return None
        row = rows[0].row()
        item = self.workflow_table.item(row, 0)
        return item.text() if item else None

    def refresh_workflow_history(self):
        workflows = self.workflow_store.list_workflows(50)
        self.workflow_table.setRowCount(len(workflows))
        for row, workflow in enumerate(workflows):
            values = [
                workflow["id"],
                workflow["status"].upper(),
                workflow["request"],
                workflow["updated_at"],
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column == 0:
                    item.setData(Qt.UserRole, workflow["id"])
                self.workflow_table.setItem(row, column, item)
        if workflows:
            self.workflow_table.selectRow(0)
        else:
            self.workflow_detail.clear()

    def refresh_workflow_detail(self):
        workflow_id = self._selected_workflow_id()
        if not workflow_id:
            self.workflow_detail.clear()
            return
        workflow = self.workflow_store.get_workflow(workflow_id)
        if not workflow:
            self.workflow_detail.clear()
            return
        from html import escape
        lines = [
            f"<b>Workflow:</b> {escape(workflow['id'])}",
            f"<b>Status:</b> {escape(workflow['status'].upper())}",
            f"<b>Request:</b> {escape(workflow['request'])}",
            f"<b>Created:</b> {escape(workflow['created_at'])}",
            f"<b>Updated:</b> {escape(workflow['updated_at'])}",
        ]
        if workflow.get("error"):
            lines.append(f"<b>Error:</b> {escape(workflow['error'])}")
        lines.append("<br><b>Steps</b>")
        for step in workflow["steps"]:
            status = escape(step["status"].upper())
            name = escape(step["name"])
            detail = step.get("result") or step.get("error") or ""
            lines.append(
                f"<br>{step['step_index']}. [{status}] {name}"
                + (f"<br>&nbsp;&nbsp;{escape(detail)}" if detail else "")
            )
        self.workflow_detail.setHtml("<br>".join(lines))

    def cancel_selected_workflow(self):
        workflow_id = self._selected_workflow_id()
        if not workflow_id:
            self.show_error("Select a workflow first.")
            return
        answer = QMessageBox.question(
            self,
            "Cancel workflow",
            "Cancel this running workflow and leave completed results unchanged?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.workflow_store.cancel_workflow(workflow_id)
            self.refresh_workflow_history()
            self.chat.append("ULTRON: Selected workflow cancelled.")

    def resume_selected_workflow(self):
        workflow_id = self._selected_workflow_id()
        if not workflow_id:
            self.show_error("Select a workflow first.")
            return
        workflow = self.workflow_store.get_workflow(workflow_id)
        if not workflow:
            self.show_error("The selected workflow could not be found.")
            return
        if workflow["status"] not in {"paused", "cancelled", "failed"}:
            self.show_error("Only paused, cancelled, or failed workflows can be resumed.")
            return
        self.workflow_store.resume_workflow(workflow_id)
        self.refresh_workflow_history()
        self.chat.append("ULTRON: Selected workflow resumed as pending recoverable steps.")

    def retry_selected_workflow(self):
        workflow_id = self._selected_workflow_id()
        if not workflow_id:
            self.show_error("Select a workflow first.")
            return
        workflow = self.workflow_store.get_workflow(workflow_id)
        if not workflow:
            self.show_error("The selected workflow could not be found.")
            return
        retried = 0
        for step in workflow["steps"]:
            if step["status"] == "failed":
                self.workflow_store.retry_step(workflow_id, step["id"])
                retried += 1
        self.refresh_workflow_history()
        if retried:
            self.chat.append(f"ULTRON: Retried {retried} failed workflow step(s).")
        else:
            self.chat.append("ULTRON: There are no failed steps to retry.")

    def closeEvent(self, event):
        self.speak_mode_active = False
        if self.speech_worker and self.speech_worker.isRunning():
            self.speech_worker.stop_speech()
        global _browser_engine
        if _browser_engine is not None:
            try:
                _browser_engine.close()
            except Exception:
                pass
            _browser_engine = None
        if self.agent_worker:
            self.agent_worker.provide_answer(False)  # unblock a pending confirmation
        workers = [
            self.chat_worker, self.agent_worker, self.speech_worker, self.voice_worker,
            self.whisper_loader, self.folder_search_worker, self.desktop_task_worker,
        ] + list(self.bg_workers)
        for worker in workers:
            if worker and worker.isRunning():
                worker.requestInterruption()
                if not worker.wait(2500):
                    worker.terminate()
                    worker.wait(500)
        event.accept()


if __name__ == "__main__":
    startup_started = time.perf_counter()
    app = QApplication(sys.argv)
    window = UltronApp()
    window.show()
    app.processEvents()
    record_performance(
        "ui.process_to_window_ready",
        time.perf_counter() - startup_started,
    )
    sys.exit(app.exec())