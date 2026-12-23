import gc
import tempfile
import unittest
from pathlib import Path

import main
from browser.engine import browser_status
from vision.ocr import ocr_status
from memory.settings_store import SettingsStore


class DocumentOutputTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.base = Path(self.tempdir.name)

    def tearDown(self):
        gc.collect()
        self.tempdir.cleanup()

    def test_text_output_exists_and_reopens(self):
        path = self.base / "Leave_Application.txt"
        main._write_any_file(path, "Subject: Leave\n\nYours sincerely,\n", create_new=True)
        self.assertTrue(path.is_file())
        self.assertIn("Leave", main._read_any_file(path))

    def test_docx_output_exists_and_reopens(self):
        path = self.base / "Proposal.docx"
        main._write_any_file(
            path,
            "# Project Proposal\n\n## Objective\n\nBuild and verify the project.",
            create_new=True,
        )
        self.assertTrue(path.is_file())
        self.assertGreater(path.stat().st_size, 0)
        text = main._read_any_file(path)
        self.assertIn("Project Proposal", text)

    def test_pdf_output_exists_and_reopens(self):
        path = self.base / "Report.pdf"
        main._write_any_file(
            path,
            "ULTRON Test Report\n\nThe generated PDF was created in a temporary test directory.",
            create_new=True,
        )
        self.assertTrue(path.is_file())
        self.assertGreater(path.stat().st_size, 0)
        text = main._read_any_file(path)
        self.assertIn("ULTRON", text)

    def test_xlsx_output_exists_and_reopens(self):
        path = self.base / "Table.xlsx"
        main._write_any_file(path, "Name,Value\nULTRON,1\n", create_new=True)
        self.assertTrue(path.is_file())
        text = main._read_any_file(path)
        self.assertIn("ULTRON", text)

    def test_pptx_output_exists_and_reopens(self):
        path = self.base / "Presentation.pptx"
        main._write_any_file(
            path,
            "# Artificial Intelligence\n\n- A professional overview\n\n# Next Steps\n\n- Test and verify",
            create_new=True,
        )
        self.assertTrue(path.is_file())
        self.assertGreater(path.stat().st_size, 0)
        text = main._read_any_file(path)
        self.assertIn("Artificial Intelligence", text)

    def test_html_and_source_outputs_exist(self):
        html = self.base / "index.html"
        python = self.base / "main.py"
        cpp = self.base / "main.cpp"
        main._write_any_file(html, "<html><body>ULTRON</body></html>", create_new=True)
        main._write_any_file(python, "print('ULTRON')\n", create_new=True)
        main._write_any_file(cpp, "int main() { return 0; }\n", create_new=True)
        self.assertTrue(all(path.is_file() for path in (html, python, cpp)))


class SettingsStoreTests(unittest.TestCase):
    def test_settings_persist_across_store_instances(self):
        tempdir = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        database = Path(tempdir.name) / "settings.sqlite3"
        first = SettingsStore(database)
        first.set("model", "qwen2.5:7b-instruct-q4_K_M")
        first.set("startup_speak", "true")

        second = SettingsStore(database)
        self.assertEqual(second.get("model"), "qwen2.5:7b-instruct-q4_K_M")
        self.assertEqual(second.get("startup_speak"), "true")
        gc.collect()
        tempdir.cleanup()


class OptionalIntegrationStatusTests(unittest.TestCase):
    def test_ocr_status_is_explicit(self):
        status = ocr_status()
        self.assertIsInstance(status.available, bool)
        self.assertIsInstance(status.message, str)
        if not status.available:
            self.assertIn("OCR", status.message)

    def test_browser_status_is_explicit(self):
        status = browser_status()
        self.assertIsInstance(status.available, bool)
        self.assertIsInstance(status.message, str)
        if not status.available:
            self.assertIn("Playwright", status.message)

    def test_tool_screen_ocr_reports_missing_dependency_without_crashing(self):
        import pyautogui
        with __import__("unittest.mock").mock.patch("main.get_gui", return_value=(pyautogui, None)):
            ok, message = main.tool_screen_ocr({}, lambda text: True)
        self.assertIsInstance(ok, bool)
        self.assertIsInstance(message, str)


if __name__ == "__main__":
    unittest.main()
