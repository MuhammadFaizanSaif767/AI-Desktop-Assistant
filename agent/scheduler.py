import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable, Dict, Iterable, List, Optional

from agent.workflow import WorkflowStore


class DependencyScheduler:
    """Dependency-aware workflow scheduler backed by WorkflowStore."""

    def __init__(self, store: WorkflowStore, cancel_event=None):
        self.store = store
        self.cancel_event = cancel_event

    def add_step(
        self,
        workflow_id: str,
        name: str,
        dependencies: Optional[Iterable[str]] = None,
        retry_limit: int = 0,
    ) -> str:
        dependencies = list(dependencies or [])
        step_id = self.store.add_step(
            workflow_id,
            name,
            dependencies=dependencies,
            retry_limit=max(0, int(retry_limit)),
        )
        if self.has_cycle(workflow_id):
            self.store.set_step_status(
                workflow_id,
                step_id,
                "failed",
                error="Circular workflow dependency detected.",
            )
            raise ValueError("Circular workflow dependency detected.")
        return step_id

    def get_steps(self, workflow_id: str) -> List[Dict]:
        return self.store.get_steps(workflow_id)

    def has_cycle(self, workflow_id: str) -> bool:
        steps = self.get_steps(workflow_id)
        graph = {step["id"]: self._dependencies(step) for step in steps}
        visiting = set()
        visited = set()

        def visit(step_id):
            if step_id in visiting:
                return True
            if step_id in visited:
                return False
            visiting.add(step_id)
            for dependency in graph.get(step_id, []):
                if dependency in graph and visit(dependency):
                    return True
            visiting.remove(step_id)
            visited.add(step_id)
            return False

        return any(visit(step_id) for step_id in graph)

    def get_ready_steps(self, workflow_id: str) -> List[Dict]:
        steps = self.get_steps(workflow_id)
        by_id = {step["id"]: step for step in steps}
        ready = []
        for step in steps:
            if step["status"] != "pending":
                continue
            dependencies = self._dependencies(step)
            if not dependencies:
                ready.append(step)
                continue
            states = [by_id.get(dependency, {}).get("status") for dependency in dependencies]
            if any(state in {"failed", "cancelled", "blocked"} for state in states):
                self.store.set_step_status(
                    workflow_id,
                    step["id"],
                    "blocked",
                    error="Blocked by a failed or cancelled dependency.",
                )
                by_id[step["id"]]["status"] = "blocked"
            elif all(state == "completed" for state in states):
                ready.append(step)
        return ready

    def mark_running(self, workflow_id: str, step_id: str) -> None:
        self.store.set_step_status(
            workflow_id,
            step_id,
            "running",
            increment_attempt=True,
        )

    def mark_completed(self, workflow_id: str, step_id: str, result: str) -> None:
        self.store.set_step_status(
            workflow_id,
            step_id,
            "completed",
            result=result,
        )

    def mark_failed(self, workflow_id: str, step_id: str, error: str) -> None:
        step = self.store.get_step(workflow_id, step_id)
        attempts = int(step.get("attempt_count", 0) if step else 0)
        retry_limit = int(step.get("retry_limit", 0) if step else 0)
        if attempts <= retry_limit:
            self.store.set_step_status(
                workflow_id,
                step_id,
                "pending",
                error=error,
            )
        else:
            self.store.set_step_status(
                workflow_id,
                step_id,
                "failed",
                error=error,
            )

    def execute_ready(
        self,
        workflow_id: str,
        callback: Callable[[Dict], tuple],
        max_workers: int = 1,
    ) -> List[Dict]:
        results = []
        while True:
            if self.cancel_event and self.cancel_event.is_set():
                self.store.cancel_workflow(workflow_id)
                break
            ready = self.get_ready_steps(workflow_id)
            if not ready:
                break

            if max_workers > 1 and len(ready) > 1:
                with ThreadPoolExecutor(max_workers=max_workers) as executor:
                    futures = {}
                    for step in ready:
                        if self.cancel_event and self.cancel_event.is_set():
                            break
                        self.mark_running(workflow_id, step["id"])
                        futures[executor.submit(callback, step)] = step
                    for future in as_completed(futures):
                        step = futures[future]
                        try:
                            ok, output = future.result()
                        except Exception as error:
                            ok, output = False, f"{type(error).__name__}: {error}"
                        self._finish_step(workflow_id, step, ok, str(output))
                        results.append({
                            "step_id": step["id"],
                            "name": step["name"],
                            "ok": ok,
                            "output": str(output),
                        })
            else:
                for step in ready:
                    if self.cancel_event and self.cancel_event.is_set():
                        self.store.cancel_workflow(workflow_id)
                        break
                    self.mark_running(workflow_id, step["id"])
                    try:
                        ok, output = callback(step)
                    except Exception as error:
                        ok, output = False, f"{type(error).__name__}: {error}"
                    self._finish_step(workflow_id, step, ok, str(output))
                    results.append({
                        "step_id": step["id"],
                        "name": step["name"],
                        "ok": ok,
                        "output": str(output),
                    })

            steps = self.get_steps(workflow_id)
            if not any(step["status"] in {"pending", "running", "paused"} for step in steps):
                break

        workflow_status = self.store.get_workflow(workflow_id)["status"]
        if workflow_status not in {"cancelled", "completed", "failed"}:
            steps = self.get_steps(workflow_id)
            if any(step["status"] == "failed" or step["status"] == "blocked" for step in steps):
                self.store.set_workflow_status(workflow_id, "failed")
            elif not any(step["status"] in {"pending", "running", "paused"} for step in steps):
                self.store.set_workflow_status(workflow_id, "completed")
        return results

    def _finish_step(self, workflow_id: str, step: Dict, ok: bool, output: str) -> None:
        if ok:
            self.mark_completed(workflow_id, step["id"], output)
        else:
            self.mark_failed(workflow_id, step["id"], output)

    def _dependencies(self, step: Dict) -> List[str]:
        try:
            value = json.loads(step.get("dependencies") or "[]")
            return [str(item) for item in value if isinstance(item, (str, int))]
        except Exception:
            return []
