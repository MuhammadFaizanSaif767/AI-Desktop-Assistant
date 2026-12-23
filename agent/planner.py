import json
from dataclasses import dataclass, field
from typing import Any, Dict, List


@dataclass
class AgentPlan:
    decision: str = "proceed"
    question: str = ""
    steps: List[str] = field(default_factory=list)
    workflow: List[Dict[str, Any]] = field(default_factory=list)
    risk: str = "unknown"
    workflow_error: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "decision": self.decision,
            "question": self.question,
            "plan": list(self.steps),
            "workflow": [dict(step) for step in self.workflow],
            "risk": self.risk,
            "workflow_error": self.workflow_error,
        }


def parse_agent_plan(raw_content: str) -> AgentPlan:
    try:
        data = json.loads(raw_content)
    except (TypeError, ValueError):
        return AgentPlan(workflow_error="The planner returned invalid JSON.")
    if not isinstance(data, dict):
        return AgentPlan(workflow_error="The planner response must be a JSON object.")

    decision = data.get("decision")
    if decision not in {"clarify", "proceed"}:
        decision = "proceed"
    question = str(data.get("question", "")).strip() if decision == "clarify" else ""
    steps = data.get("plan", [])
    if not isinstance(steps, list):
        steps = []
    steps = [
        str(step).strip()
        for step in steps
        if isinstance(step, (str, int, float)) and str(step).strip()
    ]
    raw_workflow = data.get("workflow", [])
    workflow = []
    workflow_error = ""
    if not isinstance(raw_workflow, list):
        workflow_error = "The workflow plan must be a list."
    elif len(raw_workflow) > 20:
        workflow_error = "The workflow exceeds 20 required steps; no steps were started."
    else:
        seen_ids = set()
        for index, item in enumerate(raw_workflow):
            if not isinstance(item, dict):
                workflow_error = f"Workflow step {index + 1} must be an object."
                break
            step_id = item.get("id")
            step_id = step_id.strip() if isinstance(step_id, str) else step_id
            name = item.get("name")
            tool = item.get("tool")
            arguments = item.get("arguments", {})
            dependencies = item.get("depends_on", [])
            retry_safe = item.get("retry_safe", False)
            if not isinstance(step_id, str) or not step_id or step_id in seen_ids:
                workflow_error = f"Workflow step {index + 1} has a missing or duplicate id."
                break
            if not isinstance(name, str) or not name.strip():
                workflow_error = f"Workflow step {step_id} has no description."
                break
            if not isinstance(tool, str) or not tool.strip():
                workflow_error = f"Workflow step {step_id} has no tool."
                break
            if not isinstance(arguments, dict):
                workflow_error = f"Workflow step {step_id} arguments must be an object."
                break
            if not isinstance(dependencies, list) or not all(
                isinstance(dependency, str) and dependency.strip()
                for dependency in dependencies
            ):
                workflow_error = f"Workflow step {step_id} dependencies must be a list of ids."
                break
            if not isinstance(retry_safe, bool):
                workflow_error = f"Workflow step {step_id} retry_safe must be boolean."
                break
            seen_ids.add(step_id)
            workflow.append({
                "id": step_id.strip(),
                "name": name.strip(),
                "tool": tool.strip(),
                "arguments": arguments,
                "depends_on": list(dict.fromkeys(dependency.strip() for dependency in dependencies)),
                "retry_safe": retry_safe,
            })
        if not workflow_error:
            for item in workflow:
                unknown = set(item["depends_on"]) - seen_ids
                if unknown:
                    workflow_error = (
                        f"Workflow step {item['id']} references unknown dependency "
                        f"{sorted(unknown)[0]}."
                    )
                    break
    risk = str(data.get("risk", "unknown")).strip().lower()
    if risk not in {"low", "medium", "high", "unknown"}:
        risk = "unknown"
    return AgentPlan(
        decision=decision,
        question=question,
        steps=steps[:12],
        workflow=workflow,
        risk=risk,
        workflow_error=workflow_error,
    )

