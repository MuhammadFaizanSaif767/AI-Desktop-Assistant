import re
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional


CONTINUATION_PATTERNS = (
    r"\b(?:this|that|it|the same|same)\b",
    r"\b(?:continue|then|next|now|again|also|update|change|replace|save it|save this)\b",
)


@dataclass
class TaskContext:
    active_task_id: Optional[str] = None
    active_request: str = ""
    variables: Dict[str, str] = field(default_factory=dict)
    completed_steps: List[str] = field(default_factory=list)
    clarification_pending: bool = False

    def begin_request(self, text: str) -> str:
        low = (text or "").lower()
        is_continuation = (
            self.active_task_id is not None
            and any(re.search(pattern, low, re.IGNORECASE) for pattern in CONTINUATION_PATTERNS)
        )
        if not is_continuation:
            self.active_task_id = str(uuid.uuid4())
            self.active_request = (text or "").strip()
            self.variables = {}
            self.completed_steps = []
        else:
            self.completed_steps = list(dict.fromkeys(self.completed_steps))
        return "continuation" if is_continuation else "new"

    def set_task_id(self, task_id: str) -> None:
        self.active_task_id = task_id

    def remember(self, key: str, value: str) -> None:
        key = key.strip().lower()
        value = (value or "").strip()
        if key and value:
            self.variables[key] = value

    def remember_completed_step(self, step: str) -> None:
        step = (step or "").strip()
        if step:
            self.completed_steps.append(step)
            self.completed_steps = list(dict.fromkeys(self.completed_steps))

    def context_prompt(self) -> str:
        if not self.active_request and not self.variables:
            return ""
        lines = ["TASK CONTEXT:"]
        if self.active_request:
            lines.append(f"Active request: {self.active_request}")
        if self.variables:
            lines.append("Relevant variables: " + ", ".join(
                f"{key}={value}" for key, value in sorted(self.variables.items())
            ))
        if self.completed_steps:
            lines.append("Completed steps: " + "; ".join(self.completed_steps[-12:]))
        return "\n".join(lines)

