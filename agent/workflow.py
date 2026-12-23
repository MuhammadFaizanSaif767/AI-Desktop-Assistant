import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterable, List, Optional


VALID_WORKFLOW_STATES = {
    "pending", "running", "completed", "failed", "cancelled", "paused", "blocked",
}


class WorkflowStore:
    def __init__(self, database_path: Path):
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize()

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(str(self.database_path), timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        try:
            yield connection
        except Exception:
            connection.rollback()
            raise
        else:
            connection.commit()
        finally:
            connection.close()

    def _initialize(self):
        with self._lock, self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS workflows (
                    id TEXT PRIMARY KEY,
                    request TEXT NOT NULL,
                    status TEXT NOT NULL,
                    risk TEXT NOT NULL DEFAULT 'unknown',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT,
                    error TEXT
                );
                CREATE TABLE IF NOT EXISTS workflow_steps (
                    id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    step_index INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    depends_on TEXT,
                    dependencies TEXT NOT NULL DEFAULT '[]',
                    retry_limit INTEGER NOT NULL DEFAULT 0,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    result TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(workflow_id) REFERENCES workflows(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_workflow_steps_workflow
                    ON workflow_steps(workflow_id, step_index);
                """
            )
            step_columns = {
                row["name"]: row
                for row in connection.execute("PRAGMA table_info(workflow_steps)").fetchall()
            }
            if "dependencies" not in step_columns:
                connection.execute(
                    "ALTER TABLE workflow_steps ADD COLUMN dependencies TEXT NOT NULL DEFAULT '[]'"
                )
            if "retry_limit" not in step_columns:
                connection.execute(
                    "ALTER TABLE workflow_steps ADD COLUMN retry_limit INTEGER NOT NULL DEFAULT 0"
                )

    def create_workflow(self, request: str, risk: str = "unknown", steps: Optional[Iterable[str]] = None) -> str:
        workflow_id = str(uuid.uuid4())
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO workflows "
                "(id, request, status, risk, created_at, updated_at) "
                "VALUES (?, ?, 'pending', ?, datetime('now'), datetime('now'))",
                (workflow_id, request, risk),
            )
            for index, name in enumerate(steps or [], 1):
                depends_on = None if index == 1 else str(index - 1)
                connection.execute(
                    "INSERT INTO workflow_steps "
                    "(id, workflow_id, step_index, name, status, depends_on, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, 'pending', ?, datetime('now'), datetime('now'))",
                    (str(uuid.uuid4()), workflow_id, index, name, depends_on),
                )
        return workflow_id

    def add_step(
        self,
        workflow_id: str,
        name: str,
        depends_on: Optional[str] = None,
        dependencies: Optional[Iterable[str]] = None,
        retry_limit: int = 0,
    ) -> str:
        import json
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(MAX(step_index), 0) + 1 FROM workflow_steps WHERE workflow_id = ?",
                (workflow_id,),
            ).fetchone()
            step_index = int(row[0])
            step_id = str(uuid.uuid4())
            connection.execute(
                "INSERT INTO workflow_steps "
                "(id, workflow_id, step_index, name, status, depends_on, dependencies, retry_limit, "
                "created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, datetime('now'), datetime('now'))",
                (
                    step_id,
                    workflow_id,
                    step_index,
                    name,
                    depends_on,
                    json.dumps(list(dependencies or [])),
                    max(0, int(retry_limit)),
                ),
            )
            return step_id

    def set_workflow_status(self, workflow_id: str, status: str, error: str = "") -> None:
        if status not in VALID_WORKFLOW_STATES:
            raise ValueError(f"Invalid workflow status: {status}")
        with self._lock, self._connect() as connection:
            completed = ", completed_at = datetime('now')" if status in {"completed", "failed", "cancelled"} else ""
            connection.execute(
                f"UPDATE workflows SET status = ?, updated_at = datetime('now'), error = ? {completed} "
                "WHERE id = ?",
                (status, error or None, workflow_id),
            )

    def set_step_status(
        self,
        workflow_id: str,
        step_id: str,
        status: str,
        result: str = "",
        error: str = "",
        increment_attempt: bool = False,
    ) -> None:
        if status not in VALID_WORKFLOW_STATES:
            raise ValueError(f"Invalid step status: {status}")
        with self._lock, self._connect() as connection:
            if increment_attempt:
                connection.execute(
                    "UPDATE workflow_steps "
                    "SET attempt_count = attempt_count + 1, updated_at = datetime('now') "
                    "WHERE id = ? AND workflow_id = ?",
                    (step_id, workflow_id),
                )
            connection.execute(
                "UPDATE workflow_steps "
                "SET status = ?, result = ?, error = ?, updated_at = datetime('now') "
                "WHERE id = ? AND workflow_id = ?",
                (status, result or None, error or None, step_id, workflow_id),
            )
            connection.execute(
                "UPDATE workflows SET updated_at = datetime('now') WHERE id = ?",
                (workflow_id,),
            )

    def get_steps(self, workflow_id: str) -> List[Dict]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM workflow_steps WHERE workflow_id = ? ORDER BY step_index",
                (workflow_id,),
            ).fetchall()
            return [dict(row) for row in rows]

    def get_workflow(self, workflow_id: str) -> Optional[Dict]:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM workflows WHERE id = ?",
                (workflow_id,),
            ).fetchone()
            if not row:
                return None
            workflow = dict(row)
            workflow["steps"] = self.get_steps(workflow_id)
            return workflow

    def get_step(self, workflow_id: str, step_id: str) -> Optional[Dict]:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM workflow_steps WHERE workflow_id = ? AND id = ?",
                (workflow_id, step_id),
            ).fetchone()
            return dict(row) if row else None

    def list_workflows(self, limit: int = 50) -> List[Dict]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM workflows ORDER BY updated_at DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            workflows = [dict(row) for row in rows]
            for workflow in workflows:
                workflow["steps"] = self.get_steps(workflow["id"])
            return workflows

    def resume_workflow(self, workflow_id: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE workflow_steps "
                "SET status = 'pending', error = NULL, updated_at = datetime('now') "
                "WHERE workflow_id = ? AND status IN ('paused', 'failed')",
                (workflow_id,),
            )
        self.set_workflow_status(workflow_id, "running")

    def update_step_dependencies(
        self,
        workflow_id: str,
        step_id: str,
        dependencies: Iterable[str],
        retry_limit: int = 0,
    ) -> None:
        import json
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE workflow_steps "
                "SET dependencies = ?, retry_limit = ?, updated_at = datetime('now') "
                "WHERE id = ? AND workflow_id = ?",
                (
                    json.dumps(list(dependencies)),
                    max(0, int(retry_limit)),
                    step_id,
                    workflow_id,
                ),
            )

    def cancel_workflow(self, workflow_id: str, error: str = "Cancelled by user") -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE workflow_steps SET status = 'cancelled', error = ?, updated_at = datetime('now') "
                "WHERE workflow_id = ? AND status IN ('pending', 'running', 'paused')",
                (error, workflow_id),
            )
        self.set_workflow_status(workflow_id, "cancelled", error)

    def pause_workflow(self, workflow_id: str, error: str = "Interrupted") -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE workflow_steps SET status = 'paused', error = ?, updated_at = datetime('now') "
                "WHERE workflow_id = ? AND status = 'running'",
                (error, workflow_id),
            )
        self.set_workflow_status(workflow_id, "paused", error)

    def list_incomplete_workflows(self) -> List[Dict]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM workflows "
                "WHERE status IN ('pending', 'running', 'paused') "
                "ORDER BY updated_at DESC"
            ).fetchall()
            return [dict(row) for row in rows]

    def retry_step(self, workflow_id: str, step_id: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE workflow_steps "
                "SET status = 'pending', error = NULL, updated_at = datetime('now') "
                "WHERE id = ? AND workflow_id = ?",
                (step_id, workflow_id),
            )
            connection.execute(
                "UPDATE workflows SET status = 'running', updated_at = datetime('now') "
                "WHERE id = ?",
                (workflow_id,),
            )

