import gc
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import main


class VoiceResourceLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir_patcher = patch(
            "main.ultron_app_data_dir",
            return_value=Path(self.temp_dir.name),
        )
        self.data_dir_patcher.start()
        self.start_apps_patcher = patch("main.get_start_apps")
        self.start_apps_patcher.start()
        self.dependencies_patcher = patch(
            "main.UltronApp.check_first_run_dependencies",
            lambda self: None,
        )
        self.dependencies_patcher.start()
        self.window = main.UltronApp()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.window = None
        gc.collect()
        self.dependencies_patcher.stop()
        self.start_apps_patcher.stop()
        self.data_dir_patcher.stop()
        self.temp_dir.cleanup()

    def test_text_mode_startup_does_not_load_whisper(self):
        self.assertIsNone(self.window.whisper_loader)
        self.assertFalse(self.window.whisper_ready)
        self.assertFalse(self.window.voice_load_pending)
        self.assertTrue(self.window.voice_button.isEnabled())

    def test_entering_speak_mode_starts_lazy_loader(self):
        loader = Mock()
        loader.isRunning.return_value = False

        with patch("main.WhisperLoader", return_value=loader):
            self.window.toggle_speak_mode()

        loader.loaded.connect.assert_called_once_with(self.window.whisper_loaded)
        loader.error_occurred.connect.assert_called_once_with(self.window.whisper_load_failed)
        loader.start.assert_called_once()
        self.assertTrue(self.window.voice_load_pending)
        self.assertFalse(self.window.whisper_ready)

    def test_unloading_releases_the_global_model_reference(self):
        model = Mock()
        with patch.object(main, "_whisper_model", model):
            main.unload_whisper_model()
            self.assertIsNone(main._whisper_model)

    def test_switching_to_text_mode_releases_loaded_whisper(self):
        model = Mock()
        with patch.object(main, "_whisper_model", model):
            self.window.whisper_ready = True
            self.window.switch_to_text_mode()

            self.assertIsNone(main._whisper_model)
            self.assertFalse(self.window.whisper_ready)


if __name__ == "__main__":
    unittest.main()
