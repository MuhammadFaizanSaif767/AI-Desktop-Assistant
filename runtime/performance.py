import json
import logging
import os
import re
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path


_lock = threading.Lock()
_MAX_LOG_BYTES = 1024 * 1024


def performance_log_path():
    if getattr(sys, "frozen", False):
        root = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ULTRON AI"
    else:
        root = Path(__file__).resolve().parent.parent / "memory"
    return root / "performance.jsonl"


def _safe_metadata(metadata):
    sensitive_terms = ("prompt", "content", "text", "path", "query", "url", "secret", "credential")
    safe = {}
    for key, value in metadata.items():
        name = str(key)
        if any(term in name.lower() for term in sensitive_terms):
            continue
        if isinstance(value, (str, int, float, bool)) and len(str(value)) <= 100:
            safe[name] = value
    return safe


def record_performance(stage, duration_seconds, **metadata):
    if os.environ.get("ULTRON_DISABLE_PERFORMANCE_LOG", "").strip().lower() in {"1", "true", "yes"}:
        return
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", str(stage)):
        raise ValueError("Performance stage names must be short identifiers.")
    event = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "stage": stage,
        "duration_seconds": round(max(0.0, float(duration_seconds)), 6),
        **_safe_metadata(metadata),
    }
    path = performance_log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(event, ensure_ascii=True, separators=(",", ":")) + "\n"
        with _lock:
            if path.exists() and path.stat().st_size + len(encoded) > _MAX_LOG_BYTES:
                rotated = path.with_name(path.name + ".1")
                if rotated.exists():
                    rotated.unlink()
                path.replace(rotated)
            with path.open("a", encoding="utf-8") as log_file:
                log_file.write(encoded)
    except OSError as error:
        logging.getLogger(__name__).warning("Could not write performance metrics: %s", error)


@contextmanager
def measure_performance(stage, **metadata):
    started = time.perf_counter()
    outcome = "ok"
    try:
        yield
    except Exception as error:
        outcome = "error"
        metadata["error_type"] = type(error).__name__
        raise
    finally:
        metadata["outcome"] = outcome
        record_performance(stage, time.perf_counter() - started, **metadata)


def timed(stage, **metadata):
    def decorate(function):
        @wraps(function)
        def wrapped(*args, **kwargs):
            with measure_performance(stage, **metadata):
                return function(*args, **kwargs)
        return wrapped
    return decorate
