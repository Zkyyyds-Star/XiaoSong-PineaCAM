"""使用真实主循环的调度逻辑，模拟电池、麦克风、临时数据库和播放器。"""

from unittest import TestCase
from unittest.mock import Mock

from tests import test_runtime as fakes
from xiaosong.audio import AudioError, _phrases
from xiaosong.battery import INTERVAL, Reading


class BatteryRuntimeTests(TestCase):
    def setUp(self):
        self.h = fakes.RuntimeTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.d = self.h.device
        self.d.warmed = True
        self.b = self.d.battery
        self.b.reader = Mock(return_value=Reading(8, "Discharging", False))

    def low(self):
        for n in (2, 1, 0):
            self.b.poll(self.h.now - n * INTERVAL)
        self.assertTrue(self.b.ready(self.h.now))

    def test_offline_even_with_cloud_enabled_and_no_one_present(self):
        self.h.frames()
        self.h.client.replies = True
        self.low()
        self.d.show(self.h.now, 0)
        self.assertIn("电量 8%", str(self.h.vision.render.call_args))
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "play")
        self.assertIsNone(self.d.active.get("recipient"))
        self.d.show(self.h.now, 0)
        self.assertIn("电量提醒", self.h.vision.render.call_args.args[0])
        self.assertFalse(self.h.vision.render.call_args.args[2])
        self.h.resolve()
        line = self.h.audio.speak.call_args.args[0]
        self.assertIn("百分之八", "".join(_phrases(line)))
        self.assertEqual(self.h.client.mock_calls, [])
        self.assertEqual(self.h.count_saved(), 0)
        self.assertEqual(self.b.announced, 2)
        self.h.frames()
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "listen")
        self.h.audio.speak.assert_called_once()

    def test_passive_detector_pauses_and_recovers(self):
        self.d.schedule(self.h.now)
        self.low()
        self.h.frames()
        self.d.schedule(self.h.now)
        self.assertTrue(self.d.stop.is_set())
        self.assertIsNone(self.d.pending)
        self.h.resolve()
        self.d.schedule(self.h.now)
        self.assertTrue(self.d.active["local_only"])
        self.h.resolve()
        self.h.frames()
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "listen")
        self.assertFalse(self.d.stop.is_set())

    def test_no_interruption_during_wake_capture_recognition_or_answer(self):
        self.d.schedule(self.h.now)
        self.low()
        self.h.frames("lin")
        self.d.awake.set()  # 提示音刚结束、录音器尚未打开。
        self.d.schedule(self.h.now)
        self.assertFalse(self.d.stop.is_set())
        self.h.audio.listening.set()
        self.d.advance(self.h.now)
        self.h.audio.listening.clear()
        self.d.schedule(self.h.now)
        self.assertFalse(self.d.stop.is_set())
        self.h.client.transcribe.return_value = "笔记本在哪里"
        self.h.resolve()
        self.assertEqual(self.d.mode, "parse")
        self.d.schedule(self.h.now)
        self.assertFalse(self.d.stop.is_set())
        self.h.resolve()
        self.assertNotIn("battery", self.d.active)
        self.d.schedule(self.h.now)
        self.assertFalse(self.d.stop.is_set())
        self.h.resolve()
        self.d.schedule(self.h.now)
        self.assertIn("battery", self.d.active)

    def test_no_interruption_during_follow_up(self):
        self.low()
        self.d.dialog.pending = dict(field="time", actor="lin", expires=self.h.now + 30)
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "listen")
        self.assertFalse(self.d.stop.is_set())

    def test_private_message_is_played_and_completed_first(self):
        self.h.leave_message()
        self.h.frames("min")
        self.low()
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.active["recipient"], "min")
        self.assertNotIn("battery", self.d.active)
        self.h.resolve()
        self.assertIsNone(self.h.core.next_delivery(self.h.now))
        self.d.schedule(self.h.now)
        self.assertIn("battery", self.d.active)
        self.assertNotIn("鞋柜", str(self.d.active))
        self.h.resolve()
        self.assertEqual(self.h.count_saved(), 1)

    def timer(self, delay):
        self.d.audio.prepare_timer = Mock(return_value=b"wave")
        self.d.audio.play_wav = Mock(return_value=True)
        self.h.core.execute(
            "timer",
            "lin",
            dict(action="remind", when=self.h.now + delay, text="喝水"),
            self.h.now,
        )
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "prepare_timer")
        self.h.resolve()

    def test_due_and_imminent_timer_before_alert(self):
        self.low()
        self.timer(5)
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "idle")
        self.h.now += 5
        self.d.schedule(self.h.now)
        self.assertIn("timer_id", self.d.active)
        self.h.resolve()
        self.d.schedule(self.h.now)
        self.assertIn("battery", self.d.active)

    def test_slow_local_voice_yields_to_timer(self):
        self.low()
        self.timer(20)
        self.d.schedule(self.h.now)
        self.assertIn("battery", self.d.active)
        self.h.now += 17
        self.d.advance(self.h.now)
        self.assertTrue(self.d.stop.is_set())
        self.h.resolve()
        self.assertEqual(self.b.announced, 0)
        self.h.now += 3
        self.d.schedule(self.h.now)
        self.assertIn("timer_id", self.d.active)

    def test_charging_cancels_active_voice_and_clears_screen(self):
        self.low()
        self.d.schedule(self.h.now)
        self.b.reader.return_value = Reading(9, "Charging", True)
        self.h.now += 1
        self.b.poll(self.h.now, playing=True)
        self.d.advance(self.h.now)
        self.assertTrue(self.d.stop.is_set())
        self.h.resolve()
        self.assertEqual(self.b.announced, 0)
        self.d.show(self.h.now, 1)
        self.assertNotIn("充电", str(self.h.vision.render.call_args))

    def test_audio_failure_does_not_delay_private_messages_or_timers(self):
        self.low()
        self.d.schedule(self.h.now)
        self.h.audio.speak.side_effect = AudioError("mock")
        with self.assertLogs("xiaosong", level="WARNING"):
            self.h.resolve()
        self.assertEqual(self.b.announced, 0)
        self.assertFalse(self.b.ready(self.h.now))
        self.assertEqual(self.d.retry_play, 0)
