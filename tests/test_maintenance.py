"""模拟板端校时、时钟跳变和各场景的空闲轮询。"""

import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from xiaosong.maintenance import DailyCleanup


def counts(reminders=0, messages=0, notes=0):
    return dict(reminders=reminders, messages=messages, personal_notes=notes)


class MaintenanceTests(TestCase):
    def setUp(self):
        self.core = SimpleNamespace(db=object(), scene="home", tz=timezone(timedelta(hours=8)))
        self.now = datetime(2026, 12, 31, 2, 59, 50, tzinfo=self.core.tz).timestamp()
        self.tick = 1000
        self.patches = {}
        for name in ("_SYNC", "monotonic", "cleanup"):
            p = patch("xiaosong.maintenance." + name)
            self.patches[name] = p.start()
            self.addCleanup(p.stop)
        self.patches["monotonic"].side_effect = lambda: self.tick
        self.stat = self.patches["_SYNC"].stat
        self.stat.return_value.st_mtime = self.now - 40
        self.clean = self.patches["cleanup"]
        self.clean.return_value = counts()
        self.task = DailyCleanup(self.core)

    def poll(self, delay=0):
        self.now += delay
        self.tick += delay
        self.task.poll(self.now)

    def test_restart_catches_up_then_runs_at_local_three_across_year_boundary(self):
        self.poll()
        self.clean.assert_not_called()
        self.poll(5)
        self.clean.assert_called_once_with(
            self.core.db, "home", self.now, self.core.tz, limit=64
        )
        self.poll(5)  # 12 月 31 日 03:00
        self.assertEqual(self.clean.call_count, 2)
        self.poll(86400 - 5)
        self.assertEqual(self.clean.call_count, 2)
        self.poll(5)  # 1 月 1 日 03:00
        self.assertEqual(self.clean.call_count, 3)
        self.poll(3 * 86400)  # 设备几天都忙，只需要一次补扫
        self.assertEqual(self.clean.call_count, 4)

    def test_no_per_frame_io_or_repeated_scans_during_same_slot(self):
        self.poll()
        self.poll(20)
        for _ in range(1000):
            self.poll(0.025)
        self.stat.assert_called_once()
        self.clean.assert_called_once()

    def test_no_sync_no_deletion_and_late_sync_triggers_catchup(self):
        self.stat.side_effect = FileNotFoundError
        self.poll()
        self.poll(10)
        self.poll(59)
        self.stat.assert_called_once()
        self.clean.assert_not_called()
        self.stat.side_effect = None
        self.stat.return_value.st_mtime = self.now
        self.poll(1)
        self.clean.assert_called_once()

    def test_untrusted_markers_and_invalid_times_are_ignored(self):
        for value in (float("nan"), float("inf"), -1, None, True, 10**20):
            self.task.poll(value)
            self.tick += 5
        self.poll()
        self.stat.return_value.st_mtime = self.now - self.tick - 30
        self.poll(5)
        self.stat.return_value.st_mtime = self.now + 3600
        self.poll(60)
        self.clean.assert_not_called()

    def test_clock_jump_needs_new_sync_even_with_old_marker_from_same_boot(self):
        self.poll()
        self.now += 600
        self.poll(10)
        self.poll(10)
        self.clean.assert_not_called()
        self.stat.return_value.st_mtime = self.now
        self.poll(60)
        self.clean.assert_called_once()

    def test_clock_rollback_does_not_repeat_completed_day(self):
        self.poll()
        self.poll(300)
        self.now -= 3600
        self.poll(10)
        self.stat.return_value.st_mtime = self.now
        self.poll(900)
        self.poll(3600)
        self.clean.assert_called_once()

    def test_batch_cap_yields_and_multiple_categories_contribute(self):
        self.clean.side_effect = [counts(1, 60, 3), counts(64), counts(1)]
        self.poll()
        with self.assertLogs("xiaosong", level="INFO") as records:
            self.poll(10)
            self.poll(4)
            self.clean.assert_called_once()
            self.poll(1)
            self.poll(5)
            self.poll(5)
        self.assertEqual(self.clean.call_count, 3)
        self.assertIn("提醒 1 留言 60 个人备忘 3", records.output[0])

    def test_database_busy_retries_without_logging_record_or_exception(self):
        self.clean.side_effect = [sqlite3.OperationalError("模拟隐私信息"), counts()]
        self.poll()
        with self.assertLogs("xiaosong", level="WARNING") as records:
            self.poll(10)
        self.assertNotIn("模拟隐私信息", str(records.output))
        self.poll(59)
        self.clean.assert_called_once()
        self.poll(1)
        self.poll(60)
        self.assertEqual(self.clean.call_count, 2)
