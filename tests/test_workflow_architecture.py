import tempfile
import unittest
import gc
from pathlib import Path
from unittest.mock import Mock, patch

import main
from agent.context import TaskContext
from agent.tool_registry import build_capability_registry
from agent.workflow import WorkflowStore
from agent.scheduler import DependencyScheduler


class CapabilityRegistryTests(unittest.TestCase):
    def test_registry_contains_unique_available_tools(self):
        registry = build_capability_registry(main.TOOLS)
        names = registry.names()
        self.assertGreater(len(names), 20)
        self.assertEqual(len(names), len(set(names)))

    def test_registry_rejects_unavailable_tool(self):
        registry = build_capability_registry(main.TOOLS)
        self.assertFalse(registry.validate_name("run_arbitrary_code"))

    def test_capability_selection_accepts_only_registered_tools(self):
        response = Mock()
        response.raise_for_status = Mock()
        response.json.return_value = {
            "message": {
                "content": '{"tools":["open_app","run_arbitrary_code"],"dependencies":[]}'
            }
        }
        history = [
            {"role": "system", "content": "test"},
            {"role": "user", "content": "Close the app and read its visible text"},
        ]
        with patch("main._post_ollama", return_value=response):
            tools = main.select_tools_by_capability(history, TaskContext())
        names = [tool["function"]["name"] for tool in tools]
        self.assertEqual(names, ["open_app"])

    def test_explicit_single_file_creation_skips_model_tool_selection(self):
        request = "Create a short summary file named status.txt in Documents."
        context = TaskContext()
        context.begin_request(request)
        history = [
            {"role": "system", "content": "test"},
            {"role": "user", "content": request},
        ]
        with patch("main._post_ollama", side_effect=AssertionError("unexpected model request")):
            tools = main.select_tools_by_capability(history, context)
        self.assertEqual([tool["function"]["name"] for tool in tools], ["create_file"])

    def test_multi_action_file_request_keeps_model_tool_selection(self):
        request = "Create a file named status.txt and then open Notepad."
        response = Mock()
        response.raise_for_status = Mock()
        response.json.return_value = {
            "message": {
                "content": '{"tools":["create_file","open_app"],"dependencies":[]}'
            }
        }
        history = [
            {"role": "system", "content": "test"},
            {"role": "user", "content": request},
        ]
        with patch("main._post_ollama", return_value=response) as post:
            tools = main.select_tools_by_capability(history, TaskContext())
        self.assertEqual(
            [tool["function"]["name"] for tool in tools],
            ["open_app", "create_file"],
        )
        post.assert_called_once()


class TaskContextTests(unittest.TestCase):
    def test_new_request_clears_previous_variables(self):
        context = TaskContext()
        context.begin_request("Create report.docx")
        context.remember("file_name", "report.docx")

        kind = context.begin_request("Open Calculator")

        self.assertEqual(kind, "new")
        self.assertNotIn("file_name", context.variables)

    def test_continuation_preserves_relevant_variables(self):
        context = TaskContext()
        context.begin_request("Create proposal.docx")
        context.remember("file_name", "proposal.docx")

        kind = context.begin_request("Now save it in Documents")

        self.assertEqual(kind, "continuation")
        self.assertEqual(context.variables["file_name"], "proposal.docx")


class WorkflowStoreTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.store = WorkflowStore(Path(self.tempdir.name) / "workflow.sqlite3")

    def tearDown(self):
        gc.collect()
        self.tempdir.cleanup()

    def test_workflow_steps_persist_and_restore(self):
        workflow_id = self.store.create_workflow(
            "Create a report",
            "medium",
            ["Understand request", "Create file", "Verify file"],
        )
        steps = self.store.get_steps(workflow_id)

        self.assertEqual(len(steps), 3)
        self.store.set_step_status(
            workflow_id,
            steps[0]["id"],
            "completed",
            result="Request understood",
            increment_attempt=True,
        )
        restored = self.store.get_workflow(workflow_id)

        self.assertEqual(restored["status"], "pending")
        self.assertEqual(restored["steps"][0]["status"], "completed")
        self.assertEqual(restored["steps"][0]["attempt_count"], 1)

    def test_cancellation_updates_workflow_and_running_steps(self):
        workflow_id = self.store.create_workflow(
            "Open an application",
            "low",
            ["Open app", "Verify app"],
        )
        steps = self.store.get_steps(workflow_id)
        self.store.set_workflow_status(workflow_id, "running")
        self.store.set_step_status(workflow_id, steps[0]["id"], "running")

        self.store.cancel_workflow(workflow_id)
        restored = self.store.get_workflow(workflow_id)

        self.assertEqual(restored["status"], "cancelled")
        self.assertTrue(all(step["status"] == "cancelled" for step in restored["steps"]))

    def test_duplicate_dynamic_step_can_be_recorded(self):
        workflow_id = self.store.create_workflow("Open Notepad", "medium", ["Open app"])
        first = self.store.add_step(workflow_id, "tool:open_app")
        self.store.set_step_status(
            workflow_id,
            first,
            "completed",
            result="Opened Notepad",
            increment_attempt=True,
        )

        restored = self.store.get_workflow(workflow_id)
        tool_steps = [step for step in restored["steps"] if step["name"] == "tool:open_app"]
        self.assertEqual(len(tool_steps), 1)
        self.assertEqual(tool_steps[0]["status"], "completed")

    def test_paused_workflow_is_recoverable_and_retryable(self):
        workflow_id = self.store.create_workflow(
            "Create a file",
            "medium",
            ["Create file", "Verify file"],
        )
        steps = self.store.get_steps(workflow_id)
        self.store.set_workflow_status(workflow_id, "running")
        self.store.set_step_status(
            workflow_id,
            steps[0]["id"],
            "failed",
            error="Temporary file service failure",
            increment_attempt=True,
        )
        self.store.pause_workflow(workflow_id, "Application interrupted")

        incomplete = self.store.list_incomplete_workflows()
        self.assertTrue(any(workflow["id"] == workflow_id for workflow in incomplete))

        self.store.retry_step(workflow_id, steps[0]["id"])
        restored = self.store.get_workflow(workflow_id)
        self.assertEqual(restored["status"], "running")
        self.assertEqual(restored["steps"][0]["status"], "pending")

    def test_dependent_step_waits_until_dependency_succeeds(self):
        workflow_id = self.store.create_workflow("Two-step task", "low", [])
        scheduler = DependencyScheduler(self.store)
        first = scheduler.add_step(workflow_id, "create")
        second = scheduler.add_step(workflow_id, "verify", dependencies=[first])

        self.assertEqual([step["id"] for step in scheduler.get_ready_steps(workflow_id)], [first])
        scheduler.mark_running(workflow_id, first)
        scheduler.mark_completed(workflow_id, first, "Created")

        ready = scheduler.get_ready_steps(workflow_id)
        self.assertEqual([step["id"] for step in ready], [second])

    def test_failed_dependency_blocks_dependent_step(self):
        workflow_id = self.store.create_workflow("Failing task", "low", [])
        scheduler = DependencyScheduler(self.store)
        first = scheduler.add_step(workflow_id, "create")
        second = scheduler.add_step(workflow_id, "verify", dependencies=[first])

        scheduler.mark_running(workflow_id, first)
        scheduler.mark_failed(workflow_id, first, "Create failed")
        ready = scheduler.get_ready_steps(workflow_id)

        self.assertEqual(ready, [])
        restored = self.store.get_workflow(workflow_id)
        dependent = next(step for step in restored["steps"] if step["id"] == second)
        self.assertEqual(dependent["status"], "blocked")

    def test_circular_dependency_is_detected(self):
        workflow_id = self.store.create_workflow("Circular task", "low", [])
        scheduler = DependencyScheduler(self.store)
        first = scheduler.add_step(workflow_id, "first")
        second = scheduler.add_step(workflow_id, "second", dependencies=[first])
        self.store.update_step_dependencies(workflow_id, first, [second])

        self.assertTrue(scheduler.has_cycle(workflow_id))


if __name__ == "__main__":
    unittest.main()
