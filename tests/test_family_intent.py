"""全家一句话的三种意图。只用临时时钟和模拟模型，不需要板子或网络。"""

import unittest
from datetime import datetime
from unittest.mock import Mock

from xiaosong import family
from xiaosong.intent import Interpreter, Unclear, local
from xiaosong.session import Session


class FamilyIntentTests(unittest.TestCase):
    def setUp(self):
        cfg = {
            "members": [{"name": "王敏", "aliases": ["姐姐"]}, {"name": "小安"}],
            "cloud": {"primary_intent": True},
        }
        self.session = Session(cfg, None)
        self.parser = Interpreter(cfg)
        self.zone = self.parser.zone
        self.morning = datetime(2026, 12, 22, 9, tzinfo=self.zone)
        self.now = self.morning.timestamp()

    def at(self, day, hour=0, minute=0):
        return self.morning.replace(day=day, hour=hour, minute=minute).timestamp()

    def parse(self, text, model=None):
        return self.session.interpret(self.session.begin("lin", self.now), text, model)

    def test_interpreter_and_session_agree_on_group(self):
        text = "小松，告诉大家今晚七点吃饭。"
        expected = dict(
            action="family", text="今晚七点吃饭", available=None, due=None, expiry=self.at(23)
        )
        self.assertEqual(local(text, self.now, self.zone), expected)
        self.assertEqual(self.parser.parse(text, self.now), expected)
        self.assertEqual(self.parser.parse_primary(text, self.now, lambda _: {}), expected)
        self.assertEqual(self.parse(text), expected)

    def test_no_extraction_without_group_instruction(self):
        model = Mock()
        for text in (
            "给姐姐留言，请提醒大家关窗",
            "大家吃饭了吗",
            "提醒我带好全家福",
            "明天下午五点提醒大家吃饭",
            "给家人买的东西放在书柜了",
            "给我自己记一条，提醒大家开会",
            "提醒大家一分钟后关窗",
        ):
            with self.subTest(text=text):
                self.assertIsNone(family.parse(text, self.now, self.zone, model))
        model.assert_not_called()

    def test_names_and_colloquial_headings(self):
        for opening in (
            "提醒所有人",
            "提醒大家",
            "通知家人",
            "给全家留言，提醒大家",
            "给家人们留一句话",
            "先告诉家里人",
            "帮忙通知一下家里的所有人",
            "请跟全家人说一声",
            "跟家人都说一下",
            "替我给大家留个言",
            "我想给每个人留个话",
            "给大家提个醒",
            "告诉所有人",
            "给全体成员捎句话",
            "给家里人都留个口信",
            "转告全体",
            "跟家人说",
            "给大家发一条消息",
            "告诉一家人",
        ):
            with self.subTest(opening=opening):
                self.assertEqual(
                    self.parse(opening + "，离开时记得关窗。"),
                    dict(
                        action="family",
                        text="离开时记得关窗",
                        available=None,
                        due=None,
                        expiry=None,
                    ),
                )

    def test_timer_and_relay_differ_even_with_same_time_and_audience(self):
        for text in (
            "晚上七点提醒大家吃饭",
            "提醒大家晚上七点吃饭",
            "今晚七点通知全家人吃饭",
            "晚上七点喊大家一声，吃饭",
            "今晚七点提醒家里的所有人吃饭",
        ):
            with self.subTest(text=text):
                cmd = self.parse(text, lambda _: {"action": "family", "text": "吃饭"})
                self.assertEqual(
                    cmd, dict(action="remind", text="吃饭", public=True, when=self.at(22, 19))
                )
        for text in (
            "告诉大家晚上七点吃饭",
            "通知所有人晚上七点吃饭",
            "给全家留个话，晚上七点吃饭",
        ):
            with self.subTest(text=text):
                cmd = self.parse(
                    text, lambda _: {"action": "remind", "time": "晚上七点", "text": "吃饭"}
                )
                self.assertEqual(cmd["action"], "family")
                self.assertIsNone(cmd["due"])

    def test_original_text_not_misclassified_as_a_note_or_weather(self):
        for body in (
            "我明天得去修车",
            "出门不要开窗",
            "今晚别等我吃饭",
            "下雨记得带伞",
            "我们店拿铁每杯十八元",
            "笔记本在书架上",
            "今天的会取消",
        ):
            with self.subTest(body=body):
                result = self.parse(
                    "告诉大家" + body, lambda _: {"action": "publish", "kind": "fact"}
                )
                self.assertEqual((result["action"], result["text"]), ("family", body))

    def test_personal_request_to_relay_is_never_group_delivery(self):
        for text in (
            "给姐姐留言，请提醒大家关窗",
            "给姐姐留言，今天下雨，请提醒大家带伞",
            "告诉姐姐，提醒大家带伞",
            "转告姐姐提醒所有人带伞",
        ):
            with self.subTest(text=text):
                cmd = self.parse(text, lambda _: {"action": "family", "text": "带伞"})
                self.assertEqual((cmd["action"], cmd["recipient"]), ("message", "姐姐"))
                self.assertIn("提醒", cmd["text"])
                self.assertNotIn("due", cmd)

    def test_timer_invoked_explicitly(self):
        for text, body, due in (
            (
                "告诉大家，今晚六点吃饭，下午五点半再提醒大家一次",
                "今晚六点吃饭",
                self.at(22, 17, 30),
            ),
            ("告诉大家今晚七点吃饭六点半再提醒大家一次", "今晚七点吃饭", self.at(22, 18, 30)),
            ("先告诉大家今晚七点吃饭，到点再喊一声", "今晚七点吃饭", self.at(22, 19)),
            (
                "通知大家明天晚上六点开会，下午五点半再提醒大家一次",
                "明天晚上六点开会",
                self.at(23, 17, 30),
            ),
            (
                "告诉家人们，明晚七点回家，今天下午四点再广播一遍",
                "明晚七点回家",
                self.at(22, 16),
            ),
            (
                "小松，给全家留个言，晚上7:30开会，到时候再提醒大家一次",
                "晚上7:30开会",
                self.at(22, 19, 30),
            ),
            (
                "告诉大家明天下午三点集合，提前十分钟再提醒一下大家",
                "明天下午三点集合",
                self.at(23, 14, 50),
            ),
            ("告诉大家把窗户关好，半个小时后再通知一遍", "把窗户关好", self.at(22, 9, 30)),
            ("告诉大家明天开会，下午两点再播报一遍", "明天开会", self.at(23, 14)),
            ("告诉大家，五分钟后出发，到时候再提醒一下", "五分钟后出发", self.now + 300),
        ):
            with self.subTest(text=text):
                cmd = self.parse(text)
                self.assertEqual(cmd["text"], body)
                self.assertEqual(cmd["action"], "family")
                self.assertEqual(cmd["due"], due)

    def test_still_available_after_dinner_then_expires_at_midnight(self):
        self.now = self.at(22, 19, 10)
        event = self.parse("告诉大家，今晚七点吃饭")
        self.assertEqual(event["expiry"], self.at(23))
        self.assertIsNone(event["due"])

    def test_explicit_start_and_cutoff(self):
        for text, available, expiry in (
            ("明天下午五点告诉大家，晚上六点吃饭", self.at(23, 17), self.at(24)),
            ("明天再转告大家，带上水壶", self.at(23), None),
            ("今天告诉大家，明天去看电影", None, self.at(24)),
            ("十分钟后再给家人留言，今天活动取消", self.now + 600, self.at(23)),
            ("告诉大家，下午三点前交报告", None, self.at(22, 15)),
            ("告诉大家，明天带伞，这条留言有效到明天上午八点", None, self.at(23, 8)),
            ("通知大家，记得拿快递，到后天上午八点失效", None, self.at(24, 8)),
            ("告诉全家，今天换门卡，截止到今天下午六点", None, self.at(22, 18)),
        ):
            with self.subTest(text=text):
                cmd = self.parse(text)
                self.assertEqual((cmd["available"], cmd["expiry"]), (available, expiry))

    def test_expiries_per_local_calendar(self):
        for body, expiry in (
            ("明天出门别忘了雨伞", self.at(24)),
            ("后天带伞", self.at(25)),
            ("周五回家吃饭", self.at(26)),
            ("下周二回来", self.at(30)),
            ("十二月二十五号要体检", self.at(26)),
            ("今天可以拿快递", self.at(23)),
            ("家里的钥匙在抽屉", None),
            ("每天晚上七点开饭", None),
            ("从明天开始要带门禁卡", None),
        ):
            with self.subTest(body=body):
                self.assertEqual(self.parse("告诉大家，" + body)["expiry"], expiry)

    def test_only_grounded_date_may_help_resolve_a_background_date(self):
        text = "告诉大家，明天准备的材料今天就要交"
        model = Mock(
            return_value=dict(action="family", date="今天", due=self.now, text="明天才交")
        )
        cmd = self.parse(text, model)
        self.assertEqual(cmd["expiry"], self.at(23))
        self.assertEqual(cmd["text"], "明天准备的材料今天就要交")
        self.assertIsNone(cmd["due"])
        model.assert_called_once_with(text)
        model.reset_mock()
        model.return_value = dict(action="family", date="后天", expiry=9, broadcast="晚上九点")
        other = self.parse(text, model)
        self.assertEqual(other["expiry"], self.at(24))
        self.assertIsNone(other["due"])
        model.assert_called_once_with(text)

    def test_cloud_timeout_or_bad_response_falls_back_locally(self):
        text = "给全家人留个言，明天记得带伞"
        expected = self.parse(text)
        for model in [
            Mock(side_effect=TimeoutError()),
            Mock(return_value=None),
            Mock(return_value={"action": "family", "date": []}),
        ]:
            self.assertEqual(self.parse(text, model), expected)
            model.assert_called_once_with(text)

    def test_rejects_unsupported_and_unrelated_writes(self):
        extract = Mock()
        for text in (
            "告诉大家",
            "给全家留言，算了吧",
            "别告诉大家今晚吃饭",
            "给全家人留言，今晚吃饭，算了",
            "告诉大家今晚六点吃饭，顺便记一下拿铁一杯十八元",
            "通知大家关窗，顺便给我自己记一条周末修车",
            "告诉大家集合，给姐姐留言，我在车库等你",
            "通知大家收衣服，十五分钟后提醒我关门",
            "告诉大家晚上吃饭，六点再提醒大家去取快递",
            "告诉大家晚上七点吃饭，别在下午六点再提醒大家",
            "告诉大家，除了姐姐以外今晚回来吃饭",
            "给姐姐留言，今天下雨，同时请提醒大家带伞",
            "告诉大家今天七点开会，下午三点提醒大家一次，下午四点再提醒一次",
            "给全家留言，密码是测试密码",
            "给大家留言，提醒大家",
        ):
            with self.subTest(text=text), self.assertRaises(Unclear):
                self.parse(text, extract)
        extract.assert_not_called()

    def test_ambiguous_or_past_broadcast_never_partially_creates_family_message(self):
        for text in (
            "告诉大家关窗，到点提醒大家一次",
            "告诉大家三点出发四点集合，到时再提醒大家一次",
            "告诉大家今晚七点吃饭，今天上午八点再提醒大家一次",
            "通知大家今晚七点吃饭，晚点再提醒大家一次",
            "告诉大家今晚七点吃饭，明天早上八点再提醒大家一次",
            "告诉大家今晚二十五点吃饭",
            "下午五点告诉大家，今晚六点吃饭，下午四点再提醒大家一次",
            "告诉大家，开会，提前十分钟提醒大家一次",
            "告诉家人，今晚吃饭，已截止到上午八点",
        ):
            with self.subTest(text=text), self.assertRaises(Unclear):
                self.parse(text)
