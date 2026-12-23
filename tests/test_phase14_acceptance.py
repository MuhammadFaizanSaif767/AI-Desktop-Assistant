import gc
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import main
from agent.context import TaskContext
from agent.workflow import WorkflowStore


SEARCH_RESULTS = (
    "Search provider=Bing; query=artificial intelligence; title=AI results; HTTP status=200; "
    "visible text:\nArtificial intelligence is a field of computer science focused on systems "
    "that perform tasks associated with human intelligence. Machine learning is one approach "
    "that uses data to improve performance. Applications include language processing, "
    "recommendation systems, and image recognition. Researchers also study evaluation, "
    "reliability, privacy, and the social effects of these systems."
)

LEAVE_CONTENT = (
    "Leave Application\n\n"
    "To, The Manager\n\n"
    "Subject: Request for Leave\n\n"
    "Dear Sir/Madam,\n\n"
    "I respectfully request leave from [start date] to [end date] due to [reason]. "
    "I will ensure that my responsibilities are appropriately covered during my absence. "
    "Please consider and approve my request.\n\n"
    "Yours sincerely,\n[Your Name]\n[Date]"
)


def plan_for(actions, risk="medium"):
    return {
        "decision": "proceed",
        "question": "",
        "plan": [action["name"] for action in actions],
        "workflow": actions,
        "workflow_error": "",
        "risk": risk,
    }


class Phase15GeneralWorkflowAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.addCleanup(gc.collect)
        self.root = Path(self.tempdir.name)
        self.context = TaskContext()

    def _workflow(self):
        return WorkflowStore(self.root / "ultron_workflows.sqlite3").get_workflow(
            self.context.active_task_id
        )

    def test_browser_search_summary_are_dependency_driven_and_use_selected_model(self):
        actions = [
            {"id": "search", "name": "Search for AI", "tool": "browser_action",
             "arguments": {"action": "search", "value": "artificial intelligence"},
             "depends_on": [], "retry_safe": True},
            {"id": "summary", "name": "Summarize search", "tool": "summarize_search_results",
             "arguments": {"source_step": "search", "query": "artificial intelligence"},
             "depends_on": ["search"], "retry_safe": False},
        ]
        response = Mock()
        response.raise_for_status = Mock()
        response.json.return_value = {"message": {"content": "AI includes machine learning, language processing, and image recognition."}}
        with patch("main.ultron_app_data_dir", return_value=self.root), \
             patch("main.plan_agent_task", return_value=plan_for(actions)), \
             patch("main.tool_browser_action", return_value=(True, SEARCH_RESULTS)), \
             patch("main._post_ollama", return_value=response) as post:
            result = main.run_agent(
                [{"role": "system", "content": "test"},
                 {"role": "user", "content": "Open the browser, search about AI and summarize it."}],
                lambda _message: True,
                lambda _message: None,
                task_context=self.context,
                model_name="qwen2.5:3b",
            )
        self.assertIn("Completed and verified", result)
        self.assertIn("machine learning", result)
        self.assertEqual(post.call_args.kwargs["json"]["model"], "qwen2.5:3b")
        self.assertEqual(self._workflow()["status"], "completed")

    def test_empty_search_blocks_summary_without_calling_model(self):
        actions = [
            {"id": "search", "name": "Search for AI", "tool": "browser_action",
             "arguments": {"action": "search", "value": "artificial intelligence"},
             "depends_on": [], "retry_safe": True},
            {"id": "summary", "name": "Summarize search", "tool": "summarize_search_results",
             "arguments": {"source_step": "search", "query": "artificial intelligence"},
             "depends_on": ["search"], "retry_safe": False},
        ]
        with patch("main.ultron_app_data_dir", return_value=self.root), \
             patch("main.plan_agent_task", return_value=plan_for(actions)), \
             patch("main.tool_browser_action", return_value=(
                 False,
                 "No search provider returned usable results. Bing [empty_results]: no visible results.",
             )), \
             patch("main._post_ollama", side_effect=AssertionError("empty results must not be summarized")):
            result = main.run_agent(
                [{"role": "system", "content": "test"},
                 {"role": "user", "content": "Search and summarize AI"}],
                lambda _message: True,
                lambda _message: None,
                task_context=self.context,
            )
        self.assertIn("Incomplete workflow", result)
        self.assertIn("empty_results", result)
        workflow = self._workflow()
        self.assertEqual(workflow["status"], "failed")
        self.assertEqual(workflow["steps"][0]["status"], "failed")
        self.assertEqual(workflow["steps"][1]["status"], "blocked")

    def test_word_leave_application_creates_and_verifies_real_docx(self):
        action = {
            "id": "create",
            "name": "Create leave application",
            "tool": "create_file",
            "arguments": {
                "file_name": "Leave_Application.docx",
                "location": "Desktop",
                "content_request": "Create a professional leave application.",
            },
            "depends_on": [],
            "retry_safe": False,
        }
        with patch("main.ultron_app_data_dir", return_value=self.root), \
             patch("main.resolve_base_path", return_value=self.root), \
             patch("main.plan_agent_task", return_value=plan_for([action])), \
             patch("main.generate_document_for_file", return_value=LEAVE_CONTENT) as generate:
            result = main.run_agent(
                [{"role": "system", "content": "test"},
                 {"role": "user", "content": "Create a professional leave application in Word and save it on my Desktop."}],
                lambda _message: True,
                lambda _message: None,
                task_context=self.context,
                model_name="qwen2.5:7b-instruct-q4_K_M",
            )
        path = self.root / "Leave_Application.docx"
        self.assertTrue(path.is_file())
        self.assertIn("Completed and verified", result)
        self.assertIn(str(path), result)
        content = main._read_any_file(path)
        self.assertIn("Subject: Request for Leave", content)
        self.assertIn("[Your Name]", content)
        self.assertEqual(generate.call_args.kwargs["model_name"], "qwen2.5:7b-instruct-q4_K_M")
        self.assertEqual(self._workflow()["status"], "completed")

    def test_document_generation_failure_does_not_create_file_or_complete_workflow(self):
        action = {
            "id": "create",
            "name": "Create leave application",
            "tool": "create_file",
            "arguments": {
                "file_name": "Leave_Application.docx",
                "location": "Desktop",
                "content_request": "Create a professional leave application.",
            },
            "depends_on": [],
            "retry_safe": False,
        }
        with patch("main.ultron_app_data_dir", return_value=self.root), \
             patch("main.resolve_base_path", return_value=self.root), \
             patch("main.plan_agent_task", return_value=plan_for([action])), \
             patch("main.generate_document_for_file", side_effect=RuntimeError("generation timeout")):
            result = main.run_agent(
                [{"role": "system", "content": "test"},
                 {"role": "user", "content": "Create a leave application"}],
                lambda _message: True,
                lambda _message: None,
                task_context=self.context,
            )
        self.assertIn("generation timeout", result)
        self.assertFalse((self.root / "Leave_Application.docx").exists())
        self.assertEqual(self._workflow()["status"], "failed")

    def test_unverified_application_launch_cannot_complete_request(self):
        actions = [{
            "id": "open",
            "name": "Open Notepad",
            "tool": "open_app",
            "arguments": {"name": "Notepad"},
            "depends_on": [],
            "retry_safe": False,
        }]
        with patch("main.ultron_app_data_dir", return_value=self.root), \
             patch("main.plan_agent_task", return_value=plan_for(actions)), \
             patch.dict(main.REGISTRY, {
                 "open_app": Mock(return_value=(
                     True, "Launched Notepad, but I could not confirm that its window appeared.",
                 )),
             }, clear=False):
            result = main.run_agent(
                [{"role": "system", "content": "test"}, {"role": "user", "content": "Open Notepad"}],
                lambda _message: True,
                lambda _message: None,
                task_context=self.context,
            )
        self.assertIn("Incomplete workflow", result)
        self.assertIn("could not confirm", result.lower())
        self.assertEqual(self._workflow()["status"], "failed")

    def test_non_idempotent_launch_is_not_retried_even_if_planner_requests_it(self):
        actions = [{
            "id": "open",
            "name": "Open Notepad",
            "tool": "open_app",
            "arguments": {"name": "Notepad"},
            "depends_on": [],
            "retry_safe": True,
        }]
        launch = Mock(return_value=(False, "Temporary launch failure."))
        with patch("main.ultron_app_data_dir", return_value=self.root), \
             patch("main.plan_agent_task", return_value=plan_for(actions)), \
             patch.dict(main.REGISTRY, {"open_app": launch}, clear=False):
            main.run_agent(
                [{"role": "system", "content": "test"}, {"role": "user", "content": "Open Notepad"}],
                lambda _message: True,
                lambda _message: None,
                task_context=self.context,
            )
        self.assertEqual(launch.call_count, 1)


class StructuredToolResultTests(unittest.TestCase):
    def test_launch_result_requires_confirmed_window(self):
        with patch("main.find_and_open_app", return_value=True), \
             patch("main.wait_for_window", return_value=True):
            success, message = main.tool_open_app({"name": "Notepad"}, lambda _message: True)
        result = main._tool_execution_result("open_app", {"name": "Notepad"}, (success, message))
        self.assertTrue(result.success)
        self.assertEqual(result.verification_status, "verified")

    def test_unverified_launch_is_distinct_from_verified_launch(self):
        launched = main._tool_execution_result(
            "open_app",
            {"name": "Word"},
            (True, "Launched Word, but I could not confirm that its window appeared."),
        )
        opened = main._tool_execution_result(
            "open_app",
            {"name": "Notepad"},
            (True, "Opened Notepad; its window is on screen."),
        )
        self.assertEqual(launched.verification_status, "unverified")
        self.assertEqual(opened.verification_status, "verified")
        self.assertEqual(set(opened.as_dict()), {
            "operation", "success", "output", "verification_status", "error",
        })


if __name__ == "__main__":
    unittest.main()
