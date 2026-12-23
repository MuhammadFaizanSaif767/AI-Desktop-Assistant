import gc
import tempfile
import unittest
from unittest.mock import Mock, patch

from memory.settings_store import SettingsStore
from runtime.model_manager import (
    HIGH_MODEL,
    LIGHT_MODEL,
    ModelManager,
)
from runtime.model_router import route_model
from runtime.resource_manager import MemorySnapshot


class ModelRouterTests(unittest.TestCase):
    def test_balanced_routes_simple_conversation_to_3b(self):
        decision = route_model("Hello, how are you?", "balanced", active_model=HIGH_MODEL)
        self.assertEqual(decision.model, LIGHT_MODEL)
        self.assertTrue(decision.switch_required)
        self.assertIn("everyday", decision.category)

    def test_balanced_routes_open_app_to_3b(self):
        decision = route_model("Open Notepad", "balanced", active_model=LIGHT_MODEL)
        self.assertEqual(decision.model, LIGHT_MODEL)
        self.assertFalse(decision.switch_required)

    def test_balanced_routes_professional_document_to_7b(self):
        decision = route_model(
            "Create a professional project report in PDF format",
            "balanced",
            active_model=LIGHT_MODEL,
        )
        self.assertEqual(decision.model, HIGH_MODEL)
        self.assertIn("document", decision.category)

    def test_balanced_routes_complex_workflow_to_7b(self):
        decision = route_model(
            "Open Notepad, write a report, save it, then debug a Python script",
            "balanced",
            active_model=LIGHT_MODEL,
        )
        self.assertEqual(decision.model, HIGH_MODEL)

    def test_performance_routes_nearly_all_tasks_to_3b(self):
        decision = route_model("Create a text file on the Desktop", "performance")
        self.assertEqual(decision.model, LIGHT_MODEL)

    def test_performance_reserves_7b_for_explicit_quality_request(self):
        decision = route_model(
            "Use 7B and think carefully before creating a report",
            "performance",
            active_model=LIGHT_MODEL,
        )
        self.assertEqual(decision.model, HIGH_MODEL)

    def test_quality_routes_conversation_to_7b(self):
        decision = route_model("Hello", "quality", active_model=LIGHT_MODEL)
        self.assertEqual(decision.model, HIGH_MODEL)

    def test_per_request_override_is_not_ignored(self):
        decision = route_model(
            "Hello",
            "balanced",
            override="3b",
            active_model=HIGH_MODEL,
        )
        self.assertEqual(decision.model, LIGHT_MODEL)
        decision = route_model(
            "Open Notepad",
            "performance",
            override="7b",
            active_model=LIGHT_MODEL,
        )
        self.assertEqual(decision.model, HIGH_MODEL)


class ModelManagerTests(unittest.TestCase):
    def setUp(self):
        self.manager = ModelManager()

    def test_missing_3b_is_explicit(self):
        with patch.object(self.manager, "available_models", return_value={HIGH_MODEL}), \
             patch.object(self.manager, "resident_models", return_value=set()):
            prepared, message = self.manager.prepare_model(LIGHT_MODEL)
        self.assertFalse(prepared)
        self.assertIn("qwen2.5:3b", message)
        self.assertIn("can continue with 7B", message)

    def test_missing_7b_is_explicit(self):
        with patch.object(self.manager, "available_models", return_value={LIGHT_MODEL}), \
             patch.object(self.manager, "resident_models", return_value=set()):
            prepared, message = self.manager.prepare_model(HIGH_MODEL)
        self.assertFalse(prepared)
        self.assertIn("qwen2.5:7b-instruct-q4_K_M", message)

    def test_switch_from_3b_to_7b_unloads_other_model(self):
        calls = []
        with patch.object(self.manager, "available_models", return_value={HIGH_MODEL, LIGHT_MODEL}), \
             patch.object(self.manager, "resident_models", side_effect=[
                 {LIGHT_MODEL},
                 {LIGHT_MODEL},
                 set(),
                 set(),
             ]), \
             patch.object(self.manager, "unload_model", side_effect=lambda model, cancelled=None: (calls.append(model) or (True, ""))), \
             patch("runtime.model_manager.resource_scheduler.snapshot", return_value=MemorySnapshot(
                 total_mb=7582.8,
                 available_mb=3000.0,
                 used_mb=4582.8,
                 percent=60.0,
                 committed_mb=10000.0,
                 commit_limit_mb=19870.8,
                 commit_percent=50.0,
                 swap_used_mb=400.0,
             )):
            prepared, message = self.manager.prepare_model(HIGH_MODEL)
        self.assertTrue(prepared, message)
        self.assertEqual(calls, [LIGHT_MODEL])
        self.assertEqual(self.manager.active_model, HIGH_MODEL)

    def test_switch_from_7b_to_3b_unloads_other_model(self):
        calls = []
        with patch.object(self.manager, "available_models", return_value={HIGH_MODEL, LIGHT_MODEL}), \
             patch.object(self.manager, "resident_models", side_effect=[
                 {HIGH_MODEL},
                 {HIGH_MODEL},
                 set(),
                 set(),
             ]), \
             patch.object(self.manager, "unload_model", side_effect=lambda model, cancelled=None: (calls.append(model) or (True, ""))), \
             patch("runtime.model_manager.resource_scheduler.snapshot", return_value=MemorySnapshot(
                 total_mb=7582.8,
                 available_mb=3000.0,
                 used_mb=4582.8,
                 percent=60.0,
                 committed_mb=10000.0,
                 commit_limit_mb=19870.8,
                 commit_percent=50.0,
                 swap_used_mb=400.0,
             )):
            prepared, message = self.manager.prepare_model(LIGHT_MODEL)
        self.assertTrue(prepared, message)
        self.assertEqual(calls, [HIGH_MODEL])
        self.assertEqual(self.manager.active_model, LIGHT_MODEL)

    def test_prevented_simultaneous_resident_models(self):
        with patch.object(self.manager, "available_models", return_value={HIGH_MODEL, LIGHT_MODEL}), \
             patch.object(self.manager, "resident_models", side_effect=[
                 {HIGH_MODEL, LIGHT_MODEL},
                 {HIGH_MODEL, LIGHT_MODEL},
                 {HIGH_MODEL},
                 {HIGH_MODEL},
             ]), \
             patch.object(self.manager, "unload_model", return_value=(True, "")), \
             patch("runtime.resource_manager.memory_snapshot", return_value=MemorySnapshot(
                 total_mb=7582.8,
                 available_mb=3000.0,
                 used_mb=4582.8,
                 percent=60.0,
                 committed_mb=10000.0,
                 commit_limit_mb=19870.8,
                 commit_percent=50.0,
                 swap_used_mb=400.0,
             )):
            prepared, message = self.manager.prepare_model(HIGH_MODEL)
        self.assertTrue(prepared)
        resident = self.manager.resident_models()

    def test_cancellation_during_switch(self):
        with patch.object(self.manager, "available_models", return_value={HIGH_MODEL, LIGHT_MODEL}), \
             patch.object(self.manager, "resident_models", return_value=set()):
            prepared, message = self.manager.prepare_model(HIGH_MODEL, cancelled=lambda: True)
        self.assertFalse(prepared)
        self.assertIn("cancelled", message.lower())

    def test_memory_pressure_during_switch_is_bounded_and_explained(self):
        snapshot = MemorySnapshot(
            total_mb=7582.8,
            available_mb=500.0,
            used_mb=7082.8,
            percent=93.0,
            committed_mb=14000.0,
            commit_limit_mb=19870.8,
            commit_percent=70.0,
            swap_used_mb=600.0,
        )
        with patch.object(self.manager, "available_models", return_value={HIGH_MODEL, LIGHT_MODEL}), \
             patch.object(self.manager, "resident_models", return_value=set()), \
             patch("runtime.model_manager.resource_scheduler.snapshot", return_value=snapshot):
            prepared, message = self.manager.prepare_model(HIGH_MODEL, max_attempts=2)
        self.assertFalse(prepared)
        self.assertIn("too low", message)
        self.assertIn("Available RAM", message)

    def test_failed_switch_unload_is_reported(self):
        with patch.object(self.manager, "available_models", return_value={HIGH_MODEL, LIGHT_MODEL}), \
             patch.object(self.manager, "resident_models", return_value={LIGHT_MODEL}), \
             patch.object(self.manager, "unload_model", return_value=(False, "Unload failed")):
            prepared, message = self.manager.prepare_model(HIGH_MODEL)
        self.assertFalse(prepared)
        self.assertEqual(message, "Unload failed")

    def test_unload_timeout_is_reported_without_live_ollama(self):
        with patch("runtime.model_manager.urllib.request.urlopen", side_effect=TimeoutError("timed out")):
            unloaded, message = self.manager.unload_model(LIGHT_MODEL)
        self.assertFalse(unloaded)
        self.assertIn("timed out", message)

    def test_unload_wait_observes_cancellation(self):
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        checks = {"count": 0}

        def cancelled():
            checks["count"] += 1
            return checks["count"] >= 2

        with patch("runtime.model_manager.urllib.request.urlopen", return_value=response), \
             patch.object(self.manager, "resident_models", return_value={LIGHT_MODEL}):
            unloaded, message = self.manager.unload_model(LIGHT_MODEL, cancelled=cancelled)
        self.assertFalse(unloaded)
        self.assertIn("cancelled", message.lower())

    def test_manager_recovers_after_a_failed_switch(self):
        with patch.object(self.manager, "available_models", return_value={HIGH_MODEL, LIGHT_MODEL}), \
             patch.object(self.manager, "resident_models", side_effect=[
                 {LIGHT_MODEL}, {LIGHT_MODEL}, set(), set(),
             ]), \
             patch.object(self.manager, "unload_model", side_effect=[
                 (False, "temporary unload timeout"),
                 (True, ""),
             ]), \
             patch("runtime.model_manager.resource_scheduler.snapshot", return_value=MemorySnapshot(
                 total_mb=7582.8,
                 available_mb=3000.0,
                 used_mb=4582.8,
                 percent=60.0,
                 committed_mb=10000.0,
                 commit_limit_mb=19870.8,
                 commit_percent=50.0,
                 swap_used_mb=400.0,
             )):
            prepared, error = self.manager.prepare_model(HIGH_MODEL)
            self.assertFalse(prepared)
            self.assertIn("temporary unload timeout", error)
            self.manager.unload_model = Mock(return_value=(True, ""))
            self.manager.resident_models = Mock(return_value=set())
            prepared, message = self.manager.prepare_model(HIGH_MODEL)
        self.assertTrue(prepared, message)
        self.assertEqual(self.manager.active_model, HIGH_MODEL)

    def test_inference_lock_wait_is_cancellable(self):
        acquired, message = self.manager.begin_inference(cancelled=lambda: True)
        self.assertFalse(acquired)
        self.assertIn("cancelled", message.lower())

    def test_inference_lock_prevents_overlapping_model_sessions(self):
        first, _ = self.manager.begin_inference()
        self.assertTrue(first)
        cancelled = {"value": False}

        def cancel_after_wait():
            cancelled["value"] = True
            return True

        second, message = self.manager.begin_inference(cancelled=cancel_after_wait)
        self.assertFalse(second)
        self.assertIn("cancelled", message.lower())
        self.manager.end_inference()


class ModelSettingsPersistenceTests(unittest.TestCase):
    def test_model_strategy_persists_across_store_instances(self):
        temp_dir = tempfile.mkdtemp(prefix="ultron_model_settings_")
        try:
            store = SettingsStore(temp_dir + "/settings.sqlite3")
            store.set("model_strategy", "performance")
            restored = SettingsStore(temp_dir + "/settings.sqlite3")
            self.assertEqual(restored.get("model_strategy", "balanced"), "performance")
        finally:
            gc.collect()
            import shutil
            shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
