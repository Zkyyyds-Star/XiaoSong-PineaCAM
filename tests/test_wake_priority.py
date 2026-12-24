"""真实设备调度与临时留言库。只模拟相机、触控、音频及云端接口。"""

from unittest import TestCase
from unittest.mock import Mock

from tests import test_runtime as fakes


class WakePriorityTests(TestCase):
    def setUp(self):
        self.h = fakes.RuntimeTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.d = self.h.device
        self.h.leave_message()  # 小林给姐姐留言，钥匙在鞋柜里。
        self.spoken = []

        def play(text, stop):
            if stop.is_set():
                return False
            self.spoken.append(text)
            return True

        self.h.audio.speak.side_effect = play
        self.h.client.transcribe.reset_mock()

    def ask_inbox(self):
        """完成收音、转写与播报，检查听到的是此次主动查询的结果。"""
        self.h.begin_audio("我有新留言吗")
        self.h.resolve()
        self.h.resolve()
        self.h.client.transcribe.assert_called_once()
        self.assertEqual(len(self.spoken), 1)
        self.assertIn("鞋柜", self.spoken[0])

    def test_wake_before_recorder_opens(self):
        h = self.h
        h.frames("lin")
        self.d.schedule(h.now)
        h.frames("min")
        # 唤醒已命中，提示音结束。录音器还在等扬声器尾音消退。
        self.d.awake.set()
        self.d.schedule(h.now)
        self.ask_inbox()

    def test_touch_after_keyword_listener_exits(self):
        h = self.h
        h.audio.capture = Mock(return_value=b"touch-command")
        self.d.touch = Mock()
        self.d.touch.read.return_value = (260, 220, True)
        h.frames("lin")
        self.d.schedule(h.now)
        h.frames("min")
        self.d.check_touch()
        h.resolve()  # 先回收旧的关键词监听任务，再调度刚刚按下的触屏请求。
        self.ask_inbox()
        h.audio.capture.assert_called_once()
        h.client.transcribe.assert_called_once_with(b"touch-command")

    def two_interruptions(self):
        h = self.h
        h.audio.speak.reset_mock()
        for _ in range(2):
            h.frames("min")
            self.d.schedule(h.now)
            h.frames("min", count=2, n=1)  # 已排队，但扬声器尚未播放时有旁人入镜。
            h.resolve()
        # 取消已排队的播放后，连语音接口都不该再接到正文。
        h.audio.speak.assert_not_called()
        self.assertIsNone(h.core.db.execute("SELECT completed FROM messages").fetchone()[0])
        self.assertEqual(self.spoken, [])

    def test_repeated_interruptions_leave_time_to_ask(self):
        self.two_interruptions()
        h = self.h
        h.frames("min", n=4)
        self.d.schedule(h.now)
        # 人脸一直稳定，自动重试仍须留出足够时间让本人开口。
        h.frames("min")
        self.d.schedule(h.now)
        self.ask_inbox()

    def test_timer_still_rings_during_retry_pause(self):
        self.two_interruptions()
        h = self.h
        alarm = dict(action="remind", when=h.now + 3, public=True, text="休息")
        self.assertTrue(h.core.execute("alarm", None, alarm, h.now)["ok"])
        h.frames("min", n=4)
        self.d.schedule(h.now)
        h.frames("min", n=2)
        self.d.schedule(h.now)
        h.resolve()  # 到点停止监听。
        self.d.schedule(h.now)
        h.resolve()  # 播放公共提醒。
        self.assertEqual(len(self.spoken), 1)
        self.assertIn("休息", self.spoken[0])
        self.assertNotIn("鞋柜", self.spoken[0])
