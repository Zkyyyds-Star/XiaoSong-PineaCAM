"""自然语言时间、模型误答和触摸唤醒的回归。"""

import base64
import json
import unittest
import wave
from datetime import datetime
from io import BytesIO
from threading import Event
from unittest.mock import Mock, patch

from xiaosong.cloud import GENERIC, CloudError, MapClient
from xiaosong.intent import Interpreter, Unclear, from_model
from xiaosong.runtime import Device
from xiaosong.settings import load


from tests.voice_assets import requires_voice_assets


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.i = Interpreter(load())
        self.start = datetime(2026, 12, 22, 12, 0, tzinfo=self.i.zone)
        self.now = self.start.timestamp()

    def parse(self, text):
        return self.i.parse(text, self.now)

    def test_period(self):
        for phrase, day, h, m in [
            ("明天下午三点半", 23, 15, 30),
            ("今晚七点", 22, 19, 0),
            ("后天上午十点一刻", 24, 10, 15),
            ("下午3:30", 22, 15, 30),
        ]:
            with self.subTest(phrase=phrase):
                item = self.parse(phrase + "提醒大家开会")
                self.assertEqual(
                    item["when"], self.start.replace(day=day, hour=h, minute=m).timestamp()
                )
                self.assertTrue(item["public"])

    def test_delay(self):
        for raw, seconds in [
            ("三十秒后", 30),
            ("半小时后", 1800),
            ("两个小时后", 7200),
            ("15分钟后", 900),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(
                    self.parse("提醒我" + raw + "关窗")["when"], self.now + seconds
                )

    def test_exit(self):
        self.assertEqual(
            self.parse("小松，下次出门时提醒我带钥匙。"),
            dict(action="remind", public=False, when="return", text="带钥匙"),
        )

    def test_location(self):
        self.assertEqual(self.parse("笔记本放桌子上了")["item"], "笔记本")
        self.assertEqual(self.parse("我的笔记本放在哪儿")["item"], "笔记本")
        self.assertEqual(self.parse("会议用的笔记本我放回柜子里了")["text"], "在柜子里")

    def test_message(self):
        for text in [
            "给姐姐留言，今晚别等我了",
            "转告姐姐今晚别等我了",
            "告诉姐姐，今晚别等我了",
        ]:
            self.assertEqual(
                self.parse(text),
                {"action": "message", "recipient": "姐姐", "text": "今晚别等我了"},
            )

    def test_queries(self):
        for text, action in [
            ("有人给我留言吗", "inbox"),
            ("我要出门了", "reminders"),
            ("我今天有什么安排", "reminders"),
            ("需要带伞吗", "weather"),
        ]:
            self.assertEqual(self.parse(text)["action"], action)

    def test_ambiguous(self):
        self.assertIsNone(self.parse("25点提醒我拿东西")["when"])
        for text in ["不用提醒我去买东西", "提醒我下午三点买东西，晚上七点提醒我还书"]:
            with self.assertRaises(Unclear):
                self.parse(text)

    def test_model_is_untrusted(self):
        for cmd in [
            {"action": "rain"},
            {"action": "message", "recipient": "小王", "text": "吃饭"},
            {"action": "message", "recipient": "姐姐", "text": "别吃饭"},
        ]:
            with self.assertRaises(Unclear):
                from_model(cmd, "给姐姐捎话，吃饭", self.now, self.i.zone)
        result = from_model(
            {"action": "message", "recipient": "姐姐", "text": "吃饭", "actor": "someone"},
            "给姐姐捎话，吃饭",
            self.now,
            self.i.zone,
        )
        self.assertNotIn("actor", result)

    def test_tap_once(self):
        d = Mock()
        d.touch.read.return_value = (240, 240, True)
        d.touched = False
        d.audio.listening = Event()
        d.cue = Event()
        d.mode = "listen"
        d.pending = d.turn = None
        d.stop = Mock()
        for _ in range(2):
            Device.check_touch(d)
        self.assertTrue(d.manual)
        d.stop.set.assert_called_once()

    def test_tap_during_wake_prompt_does_not_cancel_the_turn(self):
        d = Mock()
        d.touch.read.return_value = (240, 240, True)
        d.touched = d.manual = False
        d.audio.listening = Event()
        d.cue = Event()
        d.cue.set()
        d.mode = "listen"
        d.pending = d.turn = None
        Device.check_touch(d)
        self.assertFalse(d.manual)
        d.stop.set.assert_not_called()


class CloudBoundaryTests(unittest.TestCase):
    def test_generic_only(self):
        client = MapClient(load())
        with patch.object(client, "_post") as post:
            with self.assertRaises(ValueError):
                client.generic_wav("钥匙放鞋柜里")
            post.assert_not_called()

    @requires_voice_assets
    def test_stream_wav_header(self):
        client = MapClient(load())
        result = BytesIO()
        with wave.open(result, "wb") as file:
            file.setparams((1, 2, 48000, 0, "NONE", "NONE"))
            file.writeframes(bytes(100))
        data = bytearray(result.getvalue())
        data[4:8] = data[40:44] = b"\xff" * 4
        event = {"type": "speech.audio.delta", "audio": base64.b64encode(data).decode()}
        body = b"event: audio\ndata: " + json.dumps(event).encode() + b"\n"
        with patch.object(client, "_post", return_value=body):
            with self.assertRaises(CloudError):
                client.generic_wav(GENERIC[0])
        body += b'data: {"type":"speech.audio.done"}\n'
        with patch.object(client, "_post", return_value=body):
            sound = client.generic_wav(GENERIC[0])
        with wave.open(BytesIO(sound)) as f:
            self.assertEqual(f.getnframes(), 50)

    def test_disabled(self):
        client = MapClient({"cloud": {"enabled": False}})
        with self.assertRaises(CloudError):
            client.transcribe(bytes(100))
        with self.assertRaises(CloudError):
            client.extract("请记得")
