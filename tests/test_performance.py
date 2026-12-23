import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import main
from runtime.performance import measure_performance, record_performance


class PerformanceLoggingTests(unittest.TestCase):
    def test_metrics_log_excludes_content_and_paths(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            log_path = Path(temp_dir) / "performance.jsonl"
            with patch("runtime.performance.performance_log_path", return_value=log_path):
                record_performance(
                    "test.operation",
                    0.125,
                    tool="create_file",
                    user_text="private request",
                    file_path="C:\\Users\\private\\document.txt",
                    output_token_count=12,
                )

            event = json.loads(log_path.read_text(encoding="utf-8"))
            self.assertEqual(event["stage"], "test.operation")
            self.assertEqual(event["duration_seconds"], 0.125)
            self.assertEqual(event["tool"], "create_file")
            self.assertEqual(event["output_token_count"], 12)
            self.assertNotIn("user_text", event)
            self.assertNotIn("file_path", event)
            self.assertNotIn("private request", log_path.read_text(encoding="utf-8"))

    def test_measurement_records_errors_and_reraises(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            log_path = Path(temp_dir) / "performance.jsonl"
            with patch("runtime.performance.performance_log_path", return_value=log_path):
                with self.assertRaisesRegex(RuntimeError, "test failure"):
                    with measure_performance("test.failure"):
                        raise RuntimeError("test failure")

            event = json.loads(log_path.read_text(encoding="utf-8"))
            self.assertEqual(event["outcome"], "error")
            self.assertEqual(event["error_type"], "RuntimeError")


class StreamingChatTests(unittest.TestCase):
    def test_chat_worker_streams_and_assembles_response(self):
        response = Mock()
        response.iter_lines.return_value = [
            json.dumps({"message": {"content": "Hello "}, "done": False}).encode("utf-8"),
            json.dumps({
                "message": {"content": "there."},
                "done": True,
                "prompt_eval_count": 8,
                "eval_count": 2,
            }).encode("utf-8"),
        ]
        events = []
        worker = main.ChatWorker([
            {"role": "system", "content": "test"},
            {"role": "user", "content": "Say hello."},
        ])
        worker.stream_started.connect(lambda: events.append(("started", "")))
        worker.token_received.connect(lambda text: events.append(("token", text)))
        worker.reply_ready.connect(lambda text: events.append(("reply", text)))

        with patch("main.requests.post", return_value=response) as post, \
             patch("main.model_manager.prepare_model", return_value=(True, "")), \
             patch("main.record_performance") as record:
            worker.run()

        self.assertEqual(
            events,
            [
                ("started", ""),
                ("token", "Hello "),
                ("token", "there."),
                ("reply", "Hello there."),
            ],
        )
        self.assertTrue(post.call_args.kwargs["stream"])
        self.assertTrue(post.call_args.kwargs["json"]["stream"])
        response.close.assert_called_once()
        self.assertEqual(record.call_args.args[0], "ollama.plain_chat_stream")


class StreamingChatViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_streamed_text_is_inserted_as_plain_text_once(self):
        chat = main.ChatView()
        chat.begin_stream()
        chat.append_stream_chunk("Answer ")
        chat.append_stream_chunk("<complete>")
        chat.finish_stream()

        displayed = chat.toPlainText()
        self.assertIn("Answer <complete>", displayed)
        self.assertEqual(displayed.count("Answer"), 1)
        self.assertFalse(chat.stream_active)


if __name__ == "__main__":
    unittest.main()
