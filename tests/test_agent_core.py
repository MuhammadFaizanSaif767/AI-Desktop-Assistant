import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import main
from agent.context import TaskContext
from agent.planner import parse_agent_plan
from agent.workflow import WorkflowStore


class AgentCoreTests(unittest.TestCase):
    def test_tool_argument_validation_accepts_valid_open_app(self):
        ok, message = main._validate_tool_arguments("open_app", {"name": "Notepad"})
        self.assertTrue(ok, message)

    def test_tool_argument_validation_rejects_missing_required_argument(self):
        ok, message = main._validate_tool_arguments("open_app", {})
        self.assertFalse(ok)
        self.assertIn("Missing required", message)

    def test_tool_argument_validation_rejects_wrong_type(self):
        ok, message = main._validate_tool_arguments("scroll", {"amount": "down"})
        self.assertFalse(ok)
        self.assertIn("whole number", message)

    def test_tool_argument_validation_rejects_unknown_argument(self):
        ok, message = main._validate_tool_arguments("open_app", {"name": "Notepad", "shell": "cmd"})
        self.assertFalse(ok)
        self.assertIn("Unexpected argument", message)

    def test_tool_argument_validation_rejects_invalid_enum(self):
        ok, message = main._validate_tool_arguments("set_volume", {"action": "explode"})
        self.assertFalse(ok)
        self.assertIn("must be one of", message)

    def test_extract_text_tool_call_rejects_unknown_tool(self):
        call = main._extract_text_tool_call('{"name":"delete_everything","arguments":{}}')
        self.assertIsNone(call)

    def test_parse_planner_plan_accepts_dependency_graph(self):
        plan = parse_agent_plan(json.dumps({
            "decision": "proceed",
            "plan": ["Search", "Summarize"],
            "workflow": [
                {"id": "search", "name": "Search for facts", "tool": "browser_action",
                 "arguments": {"action": "search", "value": "AI"},
                 "depends_on": [], "retry_safe": True},
                {"id": "summary", "name": "Summarize results", "tool": "summarize_search_results",
                 "arguments": {"source_step": "search", "query": "AI"},
                 "depends_on": ["search"], "retry_safe": False},
            ],
            "risk": "medium",
        }))
        self.assertEqual(len(plan.workflow), 2)
        self.assertEqual(plan.workflow[1]["depends_on"], ["search"])
        self.assertFalse(plan.workflow_error)

    def test_parse_planner_plan_rejects_unknown_dependencies(self):
        plan = parse_agent_plan(json.dumps({
            "decision": "proceed",
            "workflow": [{
                "id": "open", "name": "Open Notepad", "tool": "open_app",
                "arguments": {"name": "Notepad"}, "depends_on": ["missing"],
                "retry_safe": False,
            }],
        }))
        self.assertIn("unknown dependency", plan.workflow_error)

    def test_plan_agent_task_returns_clarification_without_live_ollama(self):
        response = Mock()
        response.raise_for_status = Mock()
        response.json.return_value = {"message": {"content": json.dumps({
            "decision": "clarify",
            "question": "What text should I save in memo.txt?",
            "plan": [],
            "workflow": [],
            "risk": "low",
        })}}
        history = [
            {"role": "system", "content": "test"},
            {"role": "user", "content": "Open Notepad and save this note as memo.txt"},
        ]
        with patch("main._post_ollama", return_value=response) as post:
            plan = main.plan_agent_task(history)
        self.assertEqual(plan["decision"], "clarify")
        self.assertIn("text", plan["question"])
        post.assert_called_once()

    def _plan(self, actions):
        return {
            "decision": "proceed",
            "question": "",
            "plan": [action["name"] for action in actions],
            "workflow": actions,
            "risk": "low",
            "workflow_error": "",
        }

    def test_explicit_workflow_completes_without_model_continuation(self):
        actions = [
            {"id": "open", "name": "Open Notepad", "tool": "open_app",
             "arguments": {"name": "Notepad"}, "depends_on": [], "retry_safe": False},
            {"id": "verify", "name": "Check active window", "tool": "active_window",
             "arguments": {}, "depends_on": ["open"], "retry_safe": True},
        ]
        open_app = Mock(return_value=(True, "Opened Notepad; its window is on screen."))
        active_window = Mock(return_value=(True, "Current window: Notepad"))
        context = TaskContext()
        progress = []
        with tempfile.TemporaryDirectory() as temp_dir, \
             patch("main.ultron_app_data_dir", return_value=Path(temp_dir)), \
             patch("main.plan_agent_task", return_value=self._plan(actions)), \
             patch("main._post_ollama", side_effect=AssertionError("unexpected continuation")), \
             patch.dict(main.REGISTRY, {
                 "open_app": open_app,
                 "active_window": active_window,
             }, clear=False):
            result = main.run_agent(
                [{"role": "system", "content": "test"},
                 {"role": "user", "content": "Open Notepad"}],
                lambda _message: True,
                progress.append,
                task_context=context,
            )
            workflow = WorkflowStore(Path(temp_dir) / "ultron_workflows.sqlite3").get_workflow(
                context.active_task_id
            )
        self.assertEqual(workflow["status"], "completed")
        self.assertTrue(all(step["status"] == "completed" for step in workflow["steps"]))
        self.assertEqual(open_app.call_count, 1)
        self.assertEqual(active_window.call_count, 1)
        self.assertIn("Completed and verified", result)

    def test_unverified_step_blocks_dependent_actions_and_completion(self):
        actions = [
            {"id": "open", "name": "Open Notepad", "tool": "open_app",
             "arguments": {"name": "Notepad"}, "depends_on": [], "retry_safe": False},
            {"id": "type", "name": "Type note", "tool": "type_text",
             "arguments": {"text": "memo"}, "depends_on": ["open"], "retry_safe": False},
        ]
        open_app = Mock(return_value=(True, "Launched Notepad, but I could not confirm its window."))
        type_text = Mock(return_value=(True, "Typed 4 characters."))
        context = TaskContext()
        with tempfile.TemporaryDirectory() as temp_dir, \
             patch("main.ultron_app_data_dir", return_value=Path(temp_dir)), \
             patch("main.plan_agent_task", return_value=self._plan(actions)), \
             patch.dict(main.REGISTRY, {
                 "open_app": open_app,
                 "type_text": type_text,
             }, clear=False):
            result = main.run_agent(
                [{"role": "system", "content": "test"},
                 {"role": "user", "content": "Open Notepad and type memo"}],
                lambda _message: True,
                lambda _message: None,
                task_context=context,
            )
            workflow = WorkflowStore(Path(temp_dir) / "ultron_workflows.sqlite3").get_workflow(
                context.active_task_id
            )
        self.assertIn("Incomplete workflow", result)
        self.assertEqual(workflow["status"], "failed")
        self.assertEqual(workflow["steps"][0]["status"], "failed")
        self.assertEqual(workflow["steps"][1]["status"], "blocked")
        type_text.assert_not_called()

    def test_partial_workflow_reports_verified_steps_and_failed_steps(self):
        actions = [
            {"id": "window", "name": "Read active window", "tool": "active_window",
             "arguments": {}, "depends_on": [], "retry_safe": True},
            {"id": "launch", "name": "Open unavailable app", "tool": "open_app",
             "arguments": {"name": "Missing App"}, "depends_on": [], "retry_safe": False},
        ]
        with tempfile.TemporaryDirectory() as temp_dir, \
             patch("main.ultron_app_data_dir", return_value=Path(temp_dir)), \
             patch("main.plan_agent_task", return_value=self._plan(actions)), \
             patch.dict(main.REGISTRY, {
                 "active_window": Mock(return_value=(True, "Current window: ULTRON")),
                 "open_app": Mock(return_value=(False, "App was not found.")),
             }, clear=False):
            result = main.run_agent(
                [{"role": "system", "content": "test"},
                 {"role": "user", "content": "Read the window and open an app"}],
                lambda _message: True,
                lambda _message: None,
                task_context=TaskContext(),
            )
        self.assertIn("Verified completed steps: Read active window", result)
        self.assertIn("Open unavailable app (failed)", result)

    def test_verified_dependency_output_is_passed_to_downstream_tool(self):
        actions = [
            {"id": "inspect", "name": "Read active window", "tool": "active_window",
             "arguments": {}, "depends_on": [], "retry_safe": True},
            {"id": "create", "name": "Create context file", "tool": "create_file",
             "arguments": {
                 "file_name": "context.txt",
                 "location": "Documents",
                 "content_request": {"$result": "inspect"},
             },
             "depends_on": ["inspect"], "retry_safe": False},
        ]
        create = Mock(return_value=main.ToolExecutionResult(
            "create_file", True, "File created and verified successfully: context.txt", "verified"
        ))
        with tempfile.TemporaryDirectory() as temp_dir, \
             patch("main.ultron_app_data_dir", return_value=Path(temp_dir)), \
             patch("main.plan_agent_task", return_value=self._plan(actions)), \
             patch.dict(main.REGISTRY, {
                 "active_window": Mock(return_value=(True, "Current window: ULTRON")),
             }, clear=False), \
             patch("main.tool_create_file", create):
            result = main.run_agent(
                [{"role": "system", "content": "test"},
                 {"role": "user", "content": "Create a file using the current window information"}],
                lambda _message: True,
                lambda _message: None,
                task_context=TaskContext(),
            )
        self.assertIn("Completed and verified", result)
        self.assertEqual(
            create.call_args.args[0]["content_request"],
            "Current window: ULTRON",
        )

    def test_cancellation_prevents_dependent_operation(self):
        actions = [
            {"id": "open", "name": "Open Notepad", "tool": "open_app",
             "arguments": {"name": "Notepad"}, "depends_on": [], "retry_safe": False},
            {"id": "inspect", "name": "Inspect window", "tool": "active_window",
             "arguments": {}, "depends_on": ["open"], "retry_safe": False},
        ]
        cancel = {"value": False}

        def open_and_cancel(_args, _confirm):
            cancel["value"] = True
            return True, "Opened Notepad; its window is on screen."

        inspect = Mock(return_value=(True, "Current window: Notepad"))
        with tempfile.TemporaryDirectory() as temp_dir, \
             patch("main.ultron_app_data_dir", return_value=Path(temp_dir)), \
             patch("main.plan_agent_task", return_value=self._plan(actions)), \
             patch.dict(main.REGISTRY, {
                 "open_app": open_and_cancel,
                 "active_window": inspect,
             }, clear=False):
            result = main.run_agent(
                [{"role": "system", "content": "test"},
                 {"role": "user", "content": "Open Notepad and inspect it"}],
                lambda _message: True,
                lambda _message: None,
                cancelled=lambda: cancel["value"],
                task_context=TaskContext(),
            )
        self.assertIn("cancelled", result.lower())
        inspect.assert_not_called()

    def test_only_declared_safe_read_steps_retry_after_transient_failure(self):
        actions = [{
            "id": "list",
            "name": "List Documents",
            "tool": "list_folder",
            "arguments": {"location": "Documents"},
            "depends_on": [],
            "retry_safe": True,
        }]
        listing = Mock(side_effect=[
            (False, "Temporary file-system read failure."),
            (True, "C:\\Users\\test\\Documents is empty."),
        ])
        with tempfile.TemporaryDirectory() as temp_dir, \
             patch("main.ultron_app_data_dir", return_value=Path(temp_dir)), \
             patch("main.plan_agent_task", return_value=self._plan(actions)), \
             patch.dict(main.REGISTRY, {"list_folder": listing}, clear=False):
            result = main.run_agent(
                [{"role": "system", "content": "test"},
                 {"role": "user", "content": "List Documents"}],
                lambda _message: True,
                lambda _message: None,
                task_context=TaskContext(),
            )
        self.assertIn("Completed and verified", result)
        self.assertEqual(listing.call_count, 2)

    def test_missing_workflow_fails_without_executing_tools(self):
        with patch("main.plan_agent_task", return_value={
            "decision": "proceed", "plan": ["Open Notepad"], "workflow": [],
            "workflow_error": "No structured workflow.",
        }), patch.dict(main.REGISTRY, {"open_app": Mock()}):
            result = main.run_agent(
                [{"role": "system", "content": "test"},
                 {"role": "user", "content": "Open Notepad"}],
                lambda _message: True,
                lambda _message: None,
            )
        self.assertIn("No operations were started", result)

    def test_model_prepare_failure_releases_inference_and_resource_locks(self):
        with patch("main.resource_scheduler.begin", return_value=(True, "")), \
             patch("main.resource_scheduler.end") as end_resource, \
             patch("main.model_manager.begin_inference", return_value=(True, "")), \
             patch("main.model_manager.prepare_model", return_value=(False, "model load timed out")), \
             patch("main.model_manager.end_inference") as end_inference:
            with self.assertRaisesRegex(RuntimeError, "model load timed out"):
                main._post_ollama(
                    "test",
                    "http://localhost:11434/api/chat",
                    json={"model": "qwen2.5:3b"},
                )
        end_inference.assert_called_once()
        end_resource.assert_called_once_with("inference")


if __name__ == "__main__":
    unittest.main()
