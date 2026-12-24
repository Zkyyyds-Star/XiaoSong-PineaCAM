"""定时播报独立于主动问答，使用逻辑时钟验证边界。"""

from concurrent.futures import Future
from unittest import TestCase
from unittest.mock import Mock

from tests import test_runtime as fakes


class DeadlineTests(TestCase):
    def setUp(self):
        self.h = fakes.RuntimeTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.d = self.h.device
        self.d.warmed = True
        self.d.audio.prepare_timer = Mock(return_value=b"wave")
        self.d.audio.play_wav = Mock(return_value=True)
        self.d.core.execute(
            "123", "lin", dict(action="remind", when=self.h.now + 60, text="喝水"), self.h.now
        )
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "prepare_timer")
        self.h.resolve()
        self.assertEqual(self.d.timer_wav, b"wave")

    def test_precise_timer_during_new_turn(self):
        self.h.frames(n=5)
        self.d.mode = "parse"
        self.d.job = Future()
        self.d.deadline = self.h.now + 90
        self.d.turn = self.d.dialog.begin(None, self.h.now)
        due = self.d.timer[1]
        self.h.now = due - 0.01
        self.d.advance(self.h.now)
        self.assertIsNone(self.d.ringing)
        self.h.now = due
        self.d.advance(self.h.now)
        self.assertEqual(self.d.ringing["text"], "小林主人，喝口水，歇一歇吧。")
        self.assertFalse(self.d.job.done())
        self.d.timer_job.resolve()
        self.d.advance(self.h.now)
        self.d.audio.play_wav.assert_called_once()
        self.assertIsNone(self.d.core.next_timer())
        self.assertIsNone(self.d.ringing)
        self.assertEqual(self.d.mode, "parse")

    def test_no_microphone_reopen_just_before_timer(self):
        self.h.now = self.d.timer[1] - 3
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "idle")
        self.h.now += 3
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "play")
        self.h.resolve()
        self.d.audio.play_wav.assert_called_once()
        self.assertIsNone(self.d.core.next_timer())

    def test_early_list_cannot_consume_future_timer(self):
        timer = self.d.core.next_timer()
        self.assertIsNone(self.d.core.next_delivery(self.h.now, timers_only=True))
        self.assertIsNone(self.d.core.next_delivery(timer[1] - 0.1, timers_only=True))
        self.assertEqual(timer, self.d.core.next_timer())
        self.assertIsNotNone(self.d.core.next_delivery(timer[1], timers_only=True))
