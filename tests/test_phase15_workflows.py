import unittest
import json
import threading
import time
from unittest.mock import Mock, patch

import main
from browser.engine import BrowserOperationCancelled, PlaywrightBrowser
from runtime.resource_manager import MemorySnapshot, ResourceScheduler, process_usage


COMPOUND_REQUESTS = [
    "Open Notepad and save this note as memo.txt.",
    "Open Word and create a leave application.",
    "Open File Explorer and find the Downloads folder.",
    "Open Chrome and search for artificial intelligence, then summarize it.",
    "Open the browser, search for information about artificial intelligence, and summarize it.",
    "Create a professional leave application in Word and save it on my Desktop.",
]


class CompoundIntentRoutingTests(unittest.TestCase):
    def test_exact_compound_requests_do_not_fall_through_to_single_action(self):
        for request in COMPOUND_REQUESTS:
            with self.subTest(request=request):
                self.assertIsNone(main.quick_detect_intent(request))
                self.assertTrue(main.is_compound_request(request))

    def test_send_message_routes_exact_requests_to_agent_planner(self):
        class AppStub:
            speak_mode_active = False

            def __init__(self):
                self.input_box = Mock()
                self.chat = Mock()
                self.settings_store = Mock()
                self.settings_store.get.return_value = "balanced"
                self.model_status_label = Mock()
                self.start_agent = Mock()
                self.set_status = Mock()

        original_model = main.MODEL_NAME
        try:
            for request in COMPOUND_REQUESTS:
                with self.subTest(request=request):
                    app = AppStub()
                    main.UltronApp.send_message(app, request)
                    app.start_agent.assert_called_once_with(
                        request,
                        model_name=main.MODEL_NAME,
                    )
        finally:
            main.MODEL_NAME = original_model

    def test_reasonable_compound_wording_variations_stay_with_planner(self):
        variations = [
            "Please launch Notepad, then save this note as memo.txt.",
            "Start Microsoft Word and make a leave application.",
            "Launch File Explorer, then locate Downloads.",
            "Start Edge and look up AI, then give me a summary.",
            "Search the web for AI and summarize the results in the browser.",
            "Create a professional leave application in Word, then save it on Desktop.",
        ]
        for request in variations:
            with self.subTest(request=request):
                self.assertIsNone(main.quick_detect_intent(request))
                self.assertTrue(main.is_compound_request(request))


class BrowserSearchDiagnosticsTests(unittest.TestCase):
    class FakeLocator:
        def __init__(self, text):
            self.text = text

        def inner_text(self, timeout=None):
            return self.text

    class FakePage:
        def __init__(self, outcomes, text=""):
            self.outcomes = list(outcomes)
            self.text = text
            self.calls = []

        def goto(self, url, **kwargs):
            self.calls.append(url)
            outcome = self.outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        def title(self):
            return "Search results"

        def locator(self, _selector):
            return BrowserSearchDiagnosticsTests.FakeLocator(self.text)

    def _engine(self, outcomes, text=""):
        engine = PlaywrightBrowser.__new__(PlaywrightBrowser)
        engine.timeout_ms = 25
        engine.page = self.FakePage(outcomes, text)
        return engine

    def test_provider_timeout_is_classified_and_falls_back(self):
        response = Mock(status=200)
        usable = "Artificial intelligence results " + ("supported extracted content. " * 10)
        engine = self._engine([TimeoutError("navigation timed out"), response], usable)
        result = engine.search("artificial intelligence")
        self.assertIn("provider=DuckDuckGo", result)
        self.assertEqual(len(engine.page.calls), 2)

    def test_empty_and_challenge_results_return_diagnostics_not_content(self):
        challenge = "Verify you are human. " + ("security challenge " * 20)
        engine = self._engine(
            [Mock(status=200), Mock(status=200), Mock(status=200)],
            challenge,
        )
        result = engine.search("artificial intelligence")
        self.assertIn("anti_bot_challenge", result)
        self.assertFalse(main._search_result_is_usable(result))

        empty = self._engine([Mock(status=200)] * 3, "")
        result = empty.search("artificial intelligence")
        self.assertIn("empty_results", result)
        self.assertFalse(main._search_result_is_usable(result))

    def test_timeout_network_incomplete_and_http_errors_are_distinguished(self):
        response = Mock(status=503)
        engine = self._engine([
            TimeoutError("navigation timed out"),
            OSError("net::ERR_CONNECTION_REFUSED"),
            response,
        ], "brief error")
        result = engine.search("AI")
        self.assertIn("navigation_timeout", result)
        self.assertIn("network_failure", result)
        self.assertIn("http_failure", result)

        incomplete = self._engine([Mock(status=200)] * 3, "short")
        result = incomplete.search("AI")
        self.assertIn("incomplete_page_content", result)

    def test_cancelled_search_does_not_try_a_provider(self):
        engine = self._engine([Mock(status=200)], "unused")
        with self.assertRaises(BrowserOperationCancelled):
            engine.search("AI", cancelled=lambda: True)
        self.assertEqual(engine.page.calls, [])

    def test_missing_playwright_does_not_claim_search_or_fall_back_to_ui_typing(self):
        status = Mock(available=False, message="Playwright is unavailable.")
        with patch("main._browser_engine", None), \
             patch("main.browser_status", return_value=status), \
             patch("main.get_gui", side_effect=AssertionError("UI typing is not result extraction")):
            success, message = main.tool_browser_action(
                {"action": "search", "value": "artificial intelligence"},
                lambda _message: True,
            )
        self.assertFalse(success)
        self.assertIn("No search was completed", message)

    def test_cancellation_during_navigation_stops_provider_fallback(self):
        cancelled = {"value": False}

        class CancellingPage(self.FakePage):
            def goto(self, url, **kwargs):
                self.calls.append(url)
                cancelled["value"] = True
                return Mock(status=200)

        engine = PlaywrightBrowser.__new__(PlaywrightBrowser)
        engine.timeout_ms = 25
        engine.page = CancellingPage([], "irrelevant")
        with self.assertRaises(BrowserOperationCancelled):
            engine.search("AI", cancelled=lambda: cancelled["value"])
        self.assertEqual(len(engine.page.calls), 1)


class CancellableInferenceTests(unittest.TestCase):
    def test_cancellation_closes_stream_and_defers_cleanup_until_worker_stops(self):
        cancelled = threading.Event()

        class StreamingResponse:
            status_code = 200
            url = "http://localhost:11434/api/chat"

            def __init__(self):
                self.closed = threading.Event()

            def raise_for_status(self):
                return None

            def iter_lines(self, decode_unicode=True):
                yield json.dumps({"message": {"content": "partial"}}).encode()
                while not self.closed.wait(0.01):
                    time.sleep(0.01)

            def close(self):
                self.closed.set()

        response = StreamingResponse()
        cleanup = Mock()
        timer = threading.Timer(0.08, cancelled.set)
        timer.start()
        try:
            with patch("main.requests.post", return_value=response):
                with self.assertRaises(main.OllamaRequestCancelled) as caught:
                    main._post_ollama_streaming(
                        "http://localhost:11434/api/chat",
                        json={"model": "qwen2.5:3b", "stream": False},
                        cancelled=cancelled.is_set,
                        cleanup=cleanup,
                        timeout=5,
                    )
        finally:
            timer.cancel()
        self.assertTrue(response.closed.is_set())
        self.assertTrue(caught.exception.cleanup_transferred)
        cleanup.assert_called_once()


class ResourceCoordinationTests(unittest.TestCase):
    def test_inference_defers_under_pressure_when_browser_is_active(self):
        scheduler = ResourceScheduler()
        scheduler._browser_active = 1
        pressured = MemorySnapshot(
            total_mb=7582.8,
            available_mb=900.0,
            used_mb=6682.8,
            percent=88.1,
            committed_mb=12000.0,
            commit_limit_mb=16000.0,
            commit_percent=75.0,
            swap_used_mb=500.0,
        )
        with patch("runtime.resource_manager.memory_snapshot", return_value=pressured):
            allowed, message = scheduler.begin("inference")
        self.assertFalse(allowed)
        self.assertIn("browser automation is active", message)
        self.assertEqual(scheduler.counts()["inference"], 0)

    def test_edge_process_memory_is_included_in_browser_category(self):
        class FakeProcess:
            info = {
                "name": "msedge.exe",
                "pid": 42,
                "memory_info": Mock(rss=50 * 1048576),
                "cpu_percent": 0.0,
                "num_threads": 4,
            }

            def cpu_percent(self, _interval):
                return 0.0

        with patch("runtime.resource_manager.psutil.process_iter", return_value=[FakeProcess()]):
            usage = process_usage()
        self.assertEqual(usage["browser"]["process_count"], 1)
        self.assertEqual(usage["browser"]["working_set_mb"], 50.0)


if __name__ == "__main__":
    unittest.main()
