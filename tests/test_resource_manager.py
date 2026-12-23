import unittest
from unittest.mock import patch

from runtime.resource_manager import (
    MemorySnapshot,
    ResourceScheduler,
    memory_snapshot,
    process_usage,
)


class MemorySnapshotTests(unittest.TestCase):
    def test_real_memory_snapshot_has_valid_windows_counters(self):
        snapshot = memory_snapshot()

        self.assertGreater(snapshot.total_mb, 4096)
        self.assertGreaterEqual(snapshot.available_mb, 0)
        self.assertGreater(snapshot.commit_limit_mb, 0)
        self.assertGreaterEqual(snapshot.committed_mb, 0)
        self.assertGreaterEqual(snapshot.commit_percent, 0)
        self.assertLessEqual(snapshot.commit_percent, 100)

    def test_process_usage_reports_separate_categories(self):
        usage = process_usage()

        self.assertIsInstance(usage, dict)
        for category, values in usage.items():
            self.assertIn("process_count", values)
            self.assertIn("rss_mb", values)
            self.assertGreaterEqual(values["rss_mb"], 0)


class ResourceSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.scheduler = ResourceScheduler()

    def test_inference_and_whisper_are_mutually_exclusive(self):
        allowed, _ = self.scheduler.begin("inference")
        self.assertTrue(allowed)
        allowed, message = self.scheduler.begin("whisper")
        self.assertFalse(allowed)
        self.assertIn("AI response", message)
        self.scheduler.end("inference")

    def test_whisper_prevents_inference(self):
        snapshot = MemorySnapshot(
            total_mb=7582.8,
            available_mb=3000.0,
            used_mb=4582.8,
            percent=60.0,
            committed_mb=10000.0,
            commit_limit_mb=19870.8,
            commit_percent=50.0,
            swap_used_mb=400.0,
        )
        with patch("runtime.resource_manager.memory_snapshot", return_value=snapshot):
            allowed, _ = self.scheduler.begin("whisper")
            self.assertTrue(allowed)
            allowed, message = self.scheduler.begin("inference")
            self.assertFalse(allowed)
            self.assertIn("voice recognition", message)
            self.scheduler.end("whisper")

    def test_low_memory_blocks_whisper_not_inference(self):
        snapshot = MemorySnapshot(
            total_mb=7582.8,
            available_mb=900.0,
            used_mb=6682.8,
            percent=88.1,
            committed_mb=12000.0,
            commit_limit_mb=16000.0,
            commit_percent=75.0,
            swap_used_mb=500.0,
        )
        with patch("runtime.resource_manager.memory_snapshot", return_value=snapshot):
            allowed, message = self.scheduler.begin("whisper")
        self.assertFalse(allowed)
        self.assertIn("Low memory", message)

        allowed, _ = self.scheduler.begin("inference")
        self.assertTrue(allowed)
        self.scheduler.end("inference")

    def test_browser_waits_when_inference_and_memory_are_both_pressure(self):
        snapshot = MemorySnapshot(
            total_mb=7582.8,
            available_mb=900.0,
            used_mb=6682.8,
            percent=88.1,
            committed_mb=12000.0,
            commit_limit_mb=16000.0,
            commit_percent=75.0,
            swap_used_mb=500.0,
        )
        allowed, _ = self.scheduler.begin("inference")
        self.assertTrue(allowed)
        with patch("runtime.resource_manager.memory_snapshot", return_value=snapshot):
            allowed, message = self.scheduler.begin("browser")
        self.assertFalse(allowed)
        self.assertIn("browser automation", message)
        self.scheduler.end("inference")

    def test_browser_can_start_without_resource_pressure(self):
        allowed, _ = self.scheduler.begin("browser")
        self.assertTrue(allowed)
        self.assertEqual(self.scheduler.counts()["browser"], 1)
        self.scheduler.end("browser")
        self.assertEqual(self.scheduler.counts()["browser"], 0)

    def test_end_never_makes_active_counts_negative(self):
        self.scheduler.end("inference")
        self.scheduler.end("whisper")
        self.scheduler.end("browser")
        self.assertEqual(
            self.scheduler.counts(),
            {"inference": 0, "whisper": 0, "browser": 0},
        )


if __name__ == "__main__":
    unittest.main()
