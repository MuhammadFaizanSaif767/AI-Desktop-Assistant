import sqlite3
import threading
from pathlib import Path
from typing import Optional


DEFAULT_SETTINGS = {
    "model": "qwen2.5:7b-instruct-q4_K_M",
    "model_strategy": "balanced",
    "voice_input": "true",
    "voice_output": "true",
    "require_confirmations": "true",
    "startup_speak": "false",
    "ocr_tesseract_path": "",
    "workflow_logging": "true",
}


class SettingsStore:
    def __init__(self, database_path: Path):
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self):
        connection = sqlite3.connect(str(self.database_path), timeout=30)
        return connection

    def _initialize(self):
        with self._lock, self._connect() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS settings "
                "(key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )

    def get(self, key: str, default: Optional[str] = None) -> str:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT value FROM settings WHERE key = ?",
                (key,),
            ).fetchone()
            if row:
                return str(row[0])
        return default if default is not None else DEFAULT_SETTINGS.get(key, "")

    def set(self, key: str, value: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO settings(key, value, updated_at) VALUES (?, ?, datetime('now')) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, str(value)),
            )

    def load_all(self):
        values = dict(DEFAULT_SETTINGS)
        with self._lock, self._connect() as connection:
            rows = connection.execute("SELECT key, value FROM settings").fetchall()
            values.update({str(key): str(value) for key, value in rows})
        return values
