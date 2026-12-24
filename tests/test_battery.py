"""电池节点、掉电趋势及重启去重。仅使用临时目录和逻辑时钟。"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from xiaosong.battery import INTERVAL, BatteryMonitor, Reading, read_battery


class BatteryNodeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cell = self.root / "power_supply/cw2015-battery"
        self.connector = self.root / "extcon/extcon0/state"
        self.udc = self.root / "udc/8000000.dwc3/state"
        for folder in (self.cell, self.connector.parent, self.udc.parent):
            folder.mkdir(parents=True)
        self.nodes = dict(present=1, capacity=98, voltage_now=4186000, status="Discharging")
        for node, value in self.nodes.items():
            (self.cell / node).write_text(str(value) + "\n", encoding="ascii")
        self.connector.write_text("USB=1\nUSB-HOST=0\n", encoding="ascii")
        self.udc.write_text("configured\n", encoding="ascii")

    def test_connected_usb_does_not_imply_charging(self):
        self.assertEqual(read_battery(self.root), Reading(98, "Discharging", True))
        self.connector.write_text("USB=0\nUSB-HOST=1", encoding="ascii")
        self.assertTrue(read_battery(self.root).usb)
        self.udc.write_text("not attached", encoding="ascii")
        self.assertFalse(read_battery(self.root).usb)
        self.connector.write_text("USB=1\nUSB-HOST=0", encoding="ascii")
        self.assertTrue(read_battery(self.root).usb)
        self.connector.unlink()
        self.assertIsNone(read_battery(self.root))

    def test_missing_invalid_and_unavailable_readings_are_not_zero(self):
        self.assertIsNone(read_battery(self.root / "missing"))
        for node, invalid in (
            ("present", "0"),
            ("capacity", "-1"),
            ("capacity", "101"),
            ("capacity", "abc"),
            ("status", "Unknown"),
            ("voltage_now", "0"),
            ("voltage_now", "4186"),
            ("voltage_now", "6000000"),
        ):
            with self.subTest(node=node, invalid=invalid):
                path = self.cell / node
                path.write_text(invalid, encoding="ascii")
                self.assertIsNone(read_battery(self.root))
                path.write_text(str(self.nodes[node]), encoding="ascii")
        with patch.object(Path, "read_text", side_effect=PermissionError):
            self.assertIsNone(read_battery(self.root))


class BatteryMonitorTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.reader = Mock()
        self.root = Path(tmp.name)
        self.now = 0
        self.restart()

    def restart(self):
        self.b = BatteryMonitor(self.root, self.reader)

    def feed(self, *values, usb=False, status="Discharging"):
        for value in values:
            self.now += INTERVAL
            self.reader.return_value = (
                Reading(value, status, usb) if value is not None else None
            )
            self.b.poll(self.now)
        return self.b.prepare(self.now)

    def complete(self, item):
        self.b.finish(item["battery"], True, self.now)

    def test_each_level_once_across_restarts_and_recovery(self):
        self.assertIsNone(self.feed(21, 20, 20))
        first = self.feed(20)
        self.assertIn("20%", first["text"])
        self.assertTrue(first["local_only"])
        self.complete(first)
        self.restart()
        self.assertIsNone(self.feed(21, 20, 19, 18, 10, 11, 10, 10))
        urgent = self.feed(10)
        self.assertIn("尽快", urgent["text"])
        self.complete(urgent)
        self.restart()
        self.assertIsNone(self.feed(25, 25, 25, 26, 26, 24, 19, 19, 19, 9, 9, 9))
        self.assertIsNone(self.feed(26, 27, 28, usb=True, status="Charging"))
        self.restart()
        self.assertIsNotNone(self.feed(20, 20, 20))

    def test_skipped_warning_and_overlapping_pending_only_emit_urgent(self):
        self.assertIsNone(self.feed(98, 8, 8))
        alert = self.feed(8)
        self.assertEqual(alert["battery"], (2, False))
        self.complete(alert)
        self.assertIsNone(self.feed(12, 12, 12))
        self.feed(30, 30, 30)
        stale = self.feed(19, 19, 19)
        self.assertIsNone(self.feed(8))
        self.b.finish(stale["battery"], True, self.now)
        self.assertEqual(self.b.announced, 0)
        self.assertEqual(self.feed(8, 8)["battery"], (2, False))

    def test_short_fluctuations_and_long_sampling_gap_require_new_confirmation(self):
        self.assertIsNone(self.feed(19, 19, 21, 19, 19, None, 19, 19))
        self.reader.reset_mock()
        for _ in range(100):
            self.b.poll(self.now + 0.25)
        self.reader.assert_not_called()
        self.now += INTERVAL * 4
        self.assertIsNone(self.feed(18, 18))
        self.assertIsNotNone(self.feed(18))

    def test_charging_or_removal_cancels_waiting_and_playing(self):
        for replacement in (Reading(11, "Charging", True), Reading(100, "Full", True), None):
            with self.subTest(replacement=replacement):
                self.assertIsNotNone(self.feed(14, 14, 14))
                self.reader.return_value = replacement
                self.assertIsNone(self.b.prepare(self.now))
                self.assertEqual(self.b.hint, "")
                self.assertIsNotNone(self.feed(14, 14, 14))
                self.reader.return_value = replacement
                self.b.poll(self.now + 1, playing=True)
                self.assertIsNone(self.b.alert)

    def test_usb_needs_sustained_decline_and_uses_power_supply_wording(self):
        self.assertIsNone(self.feed(98, 98, 98, 18, 18, 18, 17, 17, 18, 17, 17, usb=True))
        self.assertEqual(self.b.hint, "")
        power = self.feed(16, usb=True)
        self.assertIn("检查", power["text"])
        self.assertIn("供电", self.b.hint)
        self.assertNotIn("充电", power["text"])
        self.complete(power)
        self.assertIsNone(self.feed(15, 14, 14, usb=True))
        self.assertEqual(self.feed(10, 9, 8, usb=True)["battery"], (2, True))
        self.assertIsNone(self.feed(7, 6, 5, usb=True, status="Charging"))
        self.assertFalse(self.b.hint)

    def test_usb_single_jump_plateau_or_new_source_cannot_reuse_evidence(self):
        self.assertIsNone(self.feed(20, 8, 8, 8, usb=True))
        self.assertIsNone(self.feed(*([8] * 62), usb=True))
        self.assertIsNone(self.feed(7, 7, usb=True))
        self.assertIsNone(self.feed(7, 7))
        self.assertIsNone(self.feed(6, 5, 5, usb=True))
        self.assertIsNotNone(self.feed(4, usb=True))

    def test_failed_playback_and_read_only_disk(self):
        alert = self.feed(20, 20, 20)
        self.b.finish(alert["battery"], False, self.now)
        self.assertIsNone(self.feed(20, 20, 20, 20, 20))
        retry = self.feed(19)
        with (
            patch("xiaosong.battery.os.replace", side_effect=PermissionError),
            self.assertLogs("xiaosong", "WARNING"),
        ):
            self.complete(retry)
        self.assertIsNone(self.feed(18, 18, 18))
        self.assertEqual(list(self.root.iterdir()), [])
