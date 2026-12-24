"""称呼只参与播报。公共与多人提示不得沿用个人称呼。"""

from threading import Event
from unittest import TestCase
from unittest.mock import Mock

from tests import test_runtime as fakes
from xiaosong.runtime import play
from xiaosong.wording import address, departure, timed


class WordingTests(TestCase):
    def setUp(self):
        self.h = fakes.RuntimeTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.d = self.h.device

    def test_title_is_separate_from_sender_name(self):
        self.assertEqual(address({"name": "小林", "address": " "}), "小林")
        self.assertEqual(self.d.core.names["lin"], "小林")
        self.assertEqual(self.d.core.addresses["lin"], "小林主人")
        self.h.leave_message()
        self.h.frames("min")
        text = self.h.core.next_delivery(self.h.now)["text"]
        self.assertTrue(text.startswith(self.d.core.addresses["min"] + "，小林"))
        self.assertNotIn("主人", text)

    def test_wake_requires_a_fresh_unique_face_for_address(self):
        stop = Event()
        self.d.say = Mock()
        self.d.on_wake(stop)
        self.d.say.assert_called_once_with(4, stop, "小林主人")
        self.h.now += self.d.frame_limit + 0.1
        self.d.on_wake(stop)
        self.d.say.assert_called_with(4, stop, None)
        self.h.frames("lin", count=2)
        self.d.on_wake(stop)
        self.d.say.assert_called_with(4, stop, None)

    def test_voice_only_timer_uses_personal_audio_and_group_does_not(self):
        self.h.frames(count=0)
        self.d.lines = {(23, "小林主人"): b"personal", (23, None): b"general"}
        self.d.audio.play_wav = Mock(return_value=True)
        intent = dict(action="remind", when=self.h.now + 60)
        turn = {"speaker": "lin"}
        item = {}
        self.d.acknowledgement(item, intent, turn)
        self.assertEqual(item["text"], "小林主人，记好啦，到点我会提醒你。")
        play(item, self.d.audio, self.d.stop, self.d.cache)
        self.d.audio.play_wav.assert_called_once_with(b"personal", self.d.stop)
        self.h.frames("lin", count=2)
        self.d.acknowledgement(item, intent, turn)
        self.assertNotIn("小林", item["text"])
        self.assertEqual(item["line_wav"], b"general")

    def test_tasks_and_addresses(self):
        self.assertEqual(timed("小林主人", "喝水。"), "小林主人，喝口水，歇一歇吧。")
        self.assertEqual(timed("小林主人", "开会", public=True), "大家，到开会的时间啦。")
        self.assertEqual(
            timed("小林主人", "不要忘了拿两份材料"), "小林主人，时间到啦。不要忘了拿两份材料。"
        )
        self.assertEqual(
            departure("小林主人", "带充电器"), "小林主人，出门记得带充电器。路上小心。"
        )
