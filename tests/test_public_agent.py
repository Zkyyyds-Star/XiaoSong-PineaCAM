"""用虚构资料和模拟输入验证公开问答与受保护的写入，测试不接入麦克风和真实网络。"""

from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from tests import test_runtime as fakes
from xiaosong import runtime
from xiaosong.audio import _phrases
from xiaosong.intent import Unclear
from xiaosong.public_info import spell_password
from xiaosong.replies import render


class PublicAgentTests(TestCase):
    def setUp(self):
        self.h = fakes.RuntimeTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.device = self.h.device
        self.device.client.replies = True
        self.device.voices = True
        self.dialog = self.device.dialog
        self.h.frames(count=0)
        self.core = self.device.core
        self.dialog.primary_intent = True

    def ask(self, text, speaker=None, extract=None):
        self.turn = self.dialog.begin(self.core.actor, self.h.now)
        self.cmd = self.dialog.interpret(self.turn, text, extract)
        return self.dialog.submit_verified(
            self.turn, self.cmd, self.h.now, speaker, self.device.count
        )

    def test_registered_write_and_unidentified_multi_turn_math(self):
        self.assertTrue(self.ask("拿铁每杯18元", "lin")["ok"])
        self.assertTrue(self.ask("美式咖啡每杯十二元", "lin")["ok"])
        self.assertIn("每杯18元", self.ask("拿铁多少钱")["text"])
        self.assertIn("36元", self.ask("那两杯呢")["text"])
        self.assertIn("十二元", self.ask("那美式呢")["text"])
        self.assertIn("36元", self.ask("三杯多少钱")["text"])
        self.assertIn("换算", self.ask("两瓶多少钱")["text"])
        self.assertFalse(self.ask("把拿铁改成20元一杯")["ok"])
        self.assertIn("18元", self.ask("拿铁多少钱")["text"])
        self.assertTrue(self.ask("把拿铁改成20元一杯", "lin")["ok"])
        self.assertIn("40元", self.ask("两杯拿铁多少钱")["text"])
        self.assertEqual(self.h.count_saved(), 3)
        self.h.now += 91
        with self.assertRaises(Unclear):
            self.ask("两杯多少钱")

    def test_exact_decimal_and_different_unit(self):
        self.ask("一瓶矿泉水2.5元", "lin")
        val = self.ask("三瓶矿泉水多少钱")
        self.assertEqual(val["facts"]["合计"], "7.5元")
        self.assertIn("七点五元", "".join(_phrases(val["text"])))
        self.assertNotIn("合计", self.ask("三杯多少钱")["facts"])

    def test_ambiguity_and_catalog_do_not_publish(self):
        self.ask("大杯拿铁每杯20元", "lin")
        self.ask("小杯拿铁每杯15元", "lin")
        self.assertIn("大杯拿铁", self.ask("有哪些商品")["text"])
        answer = self.ask("拿铁多少钱")
        self.assertEqual(set(answer["choices"]), {"大杯拿铁", "小杯拿铁"})
        self.assertIn("15元", self.ask("小杯")["text"])
        self.assertEqual(self.h.count_saved(), 2)

    def test_list_and_public_title_use_only_an_authorized_result(self):
        self.h.frames("lin")
        self.assertTrue(self.ask("添加公开信息，营业时间是早九点到晚六点")["ok"])
        self.h.frames(count=2)
        self.assertIn("营业时间", self.ask("公开资料有哪些")["text"])
        answer = self.ask("你们几点开门")
        self.assertIn("早九点到晚六点", answer["text"])
        self.assertNotIn("小林", str(answer))
        self.assertFalse(self.ask("添加公开信息，营业时间是晚上八点")["ok"])
        self.assertNotIn("八点", self.ask("查询营业时间")["text"])

    def test_cloud_cannot_publish_select_password_or_invent_a_price(self):
        for kind in ("wifi", "fact"):
            with self.assertRaises(Unclear):
                self.ask(
                    "能和我聊聊吗",
                    "lin",
                    lambda _: dict(action="publish", kind=kind, item="地点", text="大厅"),
                )
        with self.assertRaises(Unclear):
            self.ask(
                "接待台怎么走",
                extract=lambda _: dict(action="lookup", kind="wifi", item="接待台"),
            )
        self.ask("拿铁每杯18元", "lin")
        result = self.ask("拿铁多少钱")
        req = self.device.request_for(result, self.cmd, self.turn)
        client = self.device.client
        client.compose.return_value = "拿铁每杯19元。"
        client.speech.return_value = b"wave"
        self.assertEqual(render(client, req, Event())[0], result["text"])
        self.assertNotIn("19元", client.speech.call_args.args[0])
        self.assertFalse(self.ask("乌龙茶多少钱")["ok"])
        self.assertEqual(self.h.count_saved(), 1)

    def test_only_verified_person_can_propose_and_confirm(self):
        self.assertFalse(self.ask("设置访客WiFi密码")["ok"])
        self.assertIsNone(self.dialog.pending)
        self.ask("设置访客WiFi密码", "lin")
        self.assertEqual(self.ask("一二三四五六七八", "lin")["clarify"], "wifi_confirm")
        self.assertFalse(self.ask("确认公开", "min")["ok"])
        self.assertFalse(self.ask("无线网密码是多少")["ok"])
        self.ask("访客WiFi密码是demo1234", "lin")
        self.assertFalse(self.ask("确认公开")["ok"])
        self.ask("访客WiFi密码是demo1234", "lin")
        self.assertFalse(self.ask("取消", "lin")["ok"])
        self.assertEqual(self.h.count_saved(), 0)

    def test_wifi_local_only_while_recording_and_answering(self):
        fake = "Demo@024"
        h, d = self.h, self.device
        h.frames("lin")
        self.assertEqual(self.ask("设置访客WiFi密码")["clarify"], "wifi_value")
        with patch.object(runtime, "identify", return_value="lin"):
            for word in (fake, "确认公开"):
                self.turn = self.dialog.begin("lin", h.now)
                self.assertTrue(self.turn["local_input"])
                h.audio.transcribe.return_value = word
                cmd = d.parse_pcm(self.turn, b"isolated-test-audio")
                answer = self.dialog.submit_verified(
                    self.turn, cmd, h.now, self.turn["speaker"], 1
                )
                self.assertIsNone(d.request_for(answer, cmd, self.turn))
                if word == fake:
                    self.assertEqual(answer["display"][1], fake)
                    self.assertNotIn(fake, answer["text"])
                else:
                    self.assertTrue(answer["ok"])
        h.frames(count=0)
        result = self.ask("访客WiFi密码是多少", extract=d.client.extract)
        self.assertEqual(result["display"][0], fake)
        self.assertIn("大写", result["speech"])
        self.assertIn("艾特", result["speech"])
        self.assertIn("零二四", result["speech"])
        self.assertNotIn("facts", result)
        self.assertIsNone(d.request_for(result, self.cmd, self.turn))
        d.start_voice(result, h.now)
        d.show(h.now, 0)
        self.assertIn(fake, str(h.vision.render.call_args))
        h.resolve()
        h.audio.speak.assert_called_once_with(result["speech"], d.stop)
        self.assertFalse(d.client.mock_calls)
        self.assertNotIn(fake, self.ask("公开资料有哪些")["text"])

    def test_local_wifi_expiry_and_legacy_memo(self):
        self.ask("设置访客WiFi密码", "lin")
        self.h.now += 181
        self.turn = self.dialog.begin(None, self.h.now)
        self.assertTrue(self.turn["local_input"])
        with self.assertRaises(Unclear):
            self.dialog.interpret(self.turn, "Demo@024", self.device.client.extract)
        self.device.client.extract.assert_not_called()
        self.assertFalse(
            self.core.execute(
                "fake",
                "lin",
                dict(action="remember", item="账号密码", text="demo"),
                self.h.now,
                verified_speaker="lin",
            )["ok"]
        )
        self.assertFalse(self.ask("WiFi密码是多少")["ok"])
        for ch in map(chr, range(32, 127)):
            self.assertTrue(spell_password(ch))

    def test_only_retrieved_public_facts_reach_cloud(self):
        self.ask("添加公开信息，退货规则是三天内带凭证", "lin")
        self.ask("添加公开信息，营业时间是上午九点", "lin")
        extract = Mock(return_value=dict(action="lookup", kind="fact", item="退货规则"))
        answer = self.ask("想了解退货规则可以吗", extract=extract)
        req = self.device.request_for(answer, self.cmd, self.turn)
        self.assertIn("三天内带凭证", req.facts())
        self.assertNotIn("上午九点", req.facts())
        self.assertNotIn("lin", req.facts())
