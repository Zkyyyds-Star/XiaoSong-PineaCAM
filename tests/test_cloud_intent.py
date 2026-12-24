"""模拟模型的完整答复、错答、超时和本地追问。不访问网络或设备。"""

import unittest
from datetime import datetime
from unittest.mock import Mock

from xiaosong.cloud import CloudError
from xiaosong.intent import Unclear
from xiaosong.session import Session


class PrimaryIntentTests(unittest.TestCase):
    def setUp(self):
        self.members = [{"name": "王敏", "aliases": ["姐姐"]}, {"name": "小安"}]
        self.session = Session(
            {"members": self.members, "cloud": {"primary_intent": True}}, None
        )
        self.start = datetime(2026, 12, 22, 9, tzinfo=self.session.parser.zone)
        self.now = self.start.timestamp()
        self.turn = self.session.begin("lin", self.now)

    def parse(self, text, reply):
        extract = Mock(return_value=reply)
        try:
            return self.session.interpret(self.turn, text, extract)
        finally:
            extract.assert_called_once_with(text)

    def test_model_receives_only_this_utterance_and_original_text_wins(self):
        text = "小松，给姐姐留言，今晚别等我，早点睡。"
        expected = dict(action="message", recipient="姐姐", text="今晚别等我，早点睡")
        self.assertEqual(self.parse(text, dict(expected, actor="小安", public=True)), expected)

    def test_colloquial_requests_use_model_with_local_time_and_scope(self):
        for text, command, expected in [
            (
                "麻烦给姐姐捎个话，今晚别等我",
                dict(action="message", recipient="姐姐", text="今晚别等我"),
                dict(action="message", recipient="姐姐", text="今晚别等我"),
            ),
            (
                "过十分钟后喊我一声，给大家发邮件",
                dict(action="remind", time="十分钟后", text="给大家发邮件", public=True),
                dict(action="remind", when=self.now + 600, text="给大家发邮件", public=False),
            ),
            (
                "等到下午三点给大家提个醒，关窗",
                dict(action="remind", time="下午三点", text="关窗", public=False),
                dict(
                    action="remind",
                    when=self.start.replace(hour=15).timestamp(),
                    text="关窗",
                    public=True,
                ),
            ),
            (
                "十分钟后要去拿快递，到时候喊我一声",
                dict(action="remind", time="十分钟后", text="拿快递"),
                dict(action="remind", when=self.now + 600, text="拿快递", public=False),
            ),
            (
                "钥匙收在鞋柜里了，记好哦",
                dict(action="remember", item="钥匙", text="鞋柜里"),
                dict(action="remember", item="钥匙", text="鞋柜里"),
            ),
            ("今天还有啥待办", dict(action="reminders"), dict(action="reminders")),
            ("明天会不会下雪", dict(action="weather"), dict(action="weather")),
        ]:
            with self.subTest(text=text):
                self.assertEqual(self.parse(text, command), expected)

    def test_reminder_content_does_not_trigger_weather_or_shared_note(self):
        for task in ("带伞", "把书放回去"):
            text = "十分钟后喊我" + task
            reply = dict(action="remind", time="十分钟后", text=task)
            self.assertEqual(
                self.parse(text, reply),
                dict(action="remind", when=self.now + 600, public=False, text=task),
            )
            with self.assertRaises(Unclear):
                self.parse(text, {})

    def test_private_message_content_cannot_become_a_shared_note(self):
        text = "给姐姐捎个话，钥匙放在抽屉里"
        reply = dict(action="message", recipient="姐姐", text="钥匙放在抽屉里")
        self.assertEqual(self.parse(text, reply), reply)
        for invalid in [{}, dict(action="remember", item="钥匙", text="抽屉里")]:
            with self.assertRaises(Unclear):
                self.parse(text, invalid)

    def test_bad_model_never_overrides_unambiguous_fields(self):
        text = "明天下午三点提醒我给姐姐发大家的会议资料"
        expected = dict(
            action="remind",
            when=self.start.replace(day=23, hour=15).timestamp(),
            public=False,
            text="给姐姐发大家的会议资料",
        )
        for reply in [
            dict(action="message", recipient="姐姐", text="会议资料"),
            dict(action="remind", time="三点", text=expected["text"]),
            dict(action="remind", time="明天下午三点", text="会议资料"),
            dict(action="remind", time="明天下午三点", text=expected["text"], public=True),
            dict(action="remind", time="明天下午三点", text="假消息"),
            dict(action="remind", time=12, text=expected["text"]),
            dict(action="rain"),
            {"action": []},
            None,
        ]:
            with self.subTest(reply=reply):
                self.assertEqual(self.parse(text, reply), expected)
        self.assertEqual(
            self.parse(
                "告诉姐姐小安明天回来",
                dict(action="message", recipient="小安", text="明天回来"),
            ),
            dict(action="message", recipient="姐姐", text="小安明天回来"),
        )

    def test_unsubstantiated_operation_or_fields_rejected(self):
        for text, reply in [
            ("你好", dict(action="inbox")),
            ("姐姐在吃饭", dict(action="message", recipient="姐姐", text="吃饭")),
            ("捎个话给姐姐", dict(action="message", recipient="小安", text="捎个话")),
            ("给姐姐捎个话，别回来", dict(action="message", recipient="姐姐", text="回来")),
            ("明天下午三点喊我喝水", dict(action="remind", time="三点", text="喝水")),
            ("明天下午三点喊我别出门", dict(action="remind", time="明天下午三点", text="出门")),
            ("明天下午三点喊我喝水", dict(action="remind", time="四点", text="喝水")),
            ("笔记本真好看", dict(action="remember", item="笔记本", text="真好看")),
        ]:
            with self.subTest(text=text), self.assertRaises(Unclear):
                self.parse(text, reply)

    def test_negation_and_multiple_operations_blocked_before_extraction(self):
        extract = Mock()
        for text in [
            "取消",
            "今天不要提醒我买书",
            "麻烦别给姐姐留言",
            "三点提醒我开会，算了",
            "提醒我下午三点买东西，晚上七点提醒我还书",
            "五点提醒我取快递，顺便给姐姐留言，明天回来",
        ]:
            with self.subTest(text=text), self.assertRaises(Unclear):
                self.session.interpret(self.turn, text, extract)
        extract.assert_not_called()

    def test_failure_falls_back_once_or_requests_rephrasing(self):
        for failure in [TimeoutError(), CloudError("未获得可核对的指令"), ValueError()]:
            with self.subTest(failure=type(failure).__name__):
                extract = Mock(side_effect=failure)
                text = "十秒后提醒我取件"
                answer = self.session.interpret(self.turn, text, extract)
                self.assertEqual(answer["when"], self.now + 10)
                extract.assert_called_once_with(text)
                with self.assertRaises(Unclear):
                    self.session.interpret(self.turn, "给姐姐捎个话，十点回来", extract)
                self.assertEqual(extract.call_count, 2)

    def test_follow_up_keeps_previous_turn_off_cloud(self):
        self.turn["pending"] = {
            "field": "time",
            "intent": dict(action="remind", text="取件", when=None, public=False),
        }
        extract = Mock()
        answer = self.session.interpret(self.turn, "十五分钟后", extract)
        self.assertEqual(answer["when"], self.now + 900)
        self.assertEqual(
            self.session.interpret(self.turn, "取消", extract), {"action": "cancel"}
        )
        extract.assert_not_called()

    def test_no_cloud_or_switch_off_preserves_local_first(self):
        text = "下次出门时提醒我拿包"
        self.assertEqual(self.session.interpret(self.turn, text)["when"], "return")
        for config in [{}, {"cloud": {"primary_intent": False}}]:
            session = Session(dict(config, members=self.members), None)
            extract = Mock()
            self.assertEqual(session.interpret(self.turn, text, extract)["when"], "return")
            extract.assert_not_called()
