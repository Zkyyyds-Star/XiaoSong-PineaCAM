"""覆盖真实预录 WAV 和 SQLite，云端、现场摄像头和扬声器全部替换。"""
from concurrent.futures import Future
from io import BytesIO
from pathlib import Path
import shutil
import string
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
import wave

from tests import test_runtime as fakes
from xiaosong import local_voice as local
from xiaosong.cloud import CloudError
from xiaosong.public_info import spell_password
from xiaosong.starlight import fixed_clip, short_reply, tune_wav
from xiaosong.voice_words import EXTRA, PHRASES, SCRIPT, WORDS


from tests.voice_assets import requires_voice_assets


class WordTests(TestCase):
    @requires_voice_assets
    def test_short_answer_keeps_original_rate_and_verbatim_sample_suffix(self):
        try:
            import numpy
        except ImportError:
            self.skipTest("切分需要 NumPy")
        def pcm(clip):
            with wave.open(BytesIO(clip)) as f:
                self.assertEqual(f.getframerate(), 44100)
                return f.readframes(f.getnframes())
        cue = pcm(local.word("大写"))
        tail = pcm(local.word("wifi"))
        out = BytesIO()
        with wave.open(out, "wb") as dst:
            dst.setparams((1, 2, 44100, 0, "NONE", ""))
            dst.writeframes(cue + bytes(44100) + tail)
        trimmed = pcm(short_reply(out.getvalue(), "在沙发上。"))
        self.assertTrue(trimmed.endswith(tail))
        self.assertLess(len(trimmed), len(tail) + 44100)

    @requires_voice_assets
    def test_indistinct_break_keeps_entire_short_reply(self):
        raw = local.word("wifi")
        self.assertEqual(short_reply(raw, "在沙发上。"), raw)

    @requires_voice_assets
    def test_entire_pack_is_one_voice_format(self):
        self.assertEqual(len(local._KEYS), len(SCRIPT))
        self.assertEqual(len(SCRIPT), 87)
        for key, text in zip((*PHRASES, *WORDS, *EXTRA), SCRIPT, strict=True):
            with self.subTest(key=key):
                raw = local.word(key)
                self.assertIsNotNone(raw)
                self.assertEqual(tune_wav(raw, text=text), raw)

    @requires_voice_assets
    def test_all_printable_characters_are_supported_in_memory(self):
        for ch in string.ascii_letters + string.punctuation + string.digits + " ":
            with self.subTest(ch=ch):
                self.assertTrue(local.password_wav(ch))
        for bad in ("", "中文", "x"*64, "xy\t", "xy\n", "x\x00", 123):
            self.assertIsNone(local.password_wav(bad))
        with wave.open(BytesIO(local.password_wav("9"*63))) as f:
            self.assertEqual(f.getframerate(), 44100)
            self.assertEqual(f.getnframes(), len(f.readframes(f.getnframes()))//2)

    def test_spelling_and_case_order(self):
        self.assertEqual(list(filter(bool, local._sequence("A1b@ 0"))),
                         ["大写", "诶", "一", "小写", "毕", "艾特", "空格", "零"])
        self.assertEqual(len([v for v in local._sequence("123456789") if v is None]), 3)

    @requires_voice_assets
    def test_wrong_word_or_manifest_never_plays_partial_secret(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            for n in ("manifest.json", "w07.wav", "w13.wav", "w14.wav"):
                shutil.copyfile(local.ROOT / n, root / n)
            with patch.object(local, "ROOT", root):
                self.assertIsNotNone(local.password_wav("10"))
                (root / "w13.wav").write_bytes((root / "w14.wav").read_bytes())
                self.assertIsNone(local.password_wav("10"))
                (root / "manifest.json").write_bytes(b"{}")
                self.assertIsNone(local.word("wifi"))
                self.assertEqual(local.timer_hint(), fixed_clip(1))

    @requires_voice_assets
    def test_missing_one_word_never_speaks_part_of_password(self):
        item = dict(display=["A0"])
        with patch.object(local, "password_wav", return_value=None):
            self.assertEqual(local.render_local("password", item), local.word("screen"))


class OfflineRuntimeTests(TestCase):
    def setUp(self):
        self.h = h = fakes.RuntimeTests()
        h.setUp()
        self.addCleanup(h.doCleanups)
        self.d = h.device
        self.d.warmed = True
        h.audio.play_wav = Mock(return_value=True)
        h.audio.speak.side_effect = AssertionError("不应请求备用声音")
        self.play = h.audio.play_wav

    @requires_voice_assets
    def test_local_wifi_does_not_send_any_requests(self):
        value = "Ex2! 09"
        item = dict(ok=True, local_only=True, text="访客 WiFi 密码",
                    display=[value], speech=spell_password(value), line_wav=b"not-used")
        self.h.client.replies = True
        self.d.start_voice(item, self.h.now)
        self.d.show(self.h.now, 1)
        self.assertIn(value, str(self.h.vision.render.call_args))
        self.h.resolve()
        self.play.assert_called_once_with(local.password_wav(value), self.d.stop)
        self.assertNotIn(value, self.d.notice)
        self.assertFalse(self.h.client.mock_calls)

    @requires_voice_assets
    def test_local_low_battery_and_usb_alert(self):
        for alert, key in (((1, False), "charge"), ((2, False), "urgent"), ((1, True), "supply")):
            self.d.battery = Mock(alert=alert)
            self.d.start_voice(dict(text="低电量", battery=alert, local_only=True), self.h.now)
            self.h.resolve()
            self.play.assert_called_with(local.word(key), self.d.stop)
            self.d.battery.finish.assert_called_once_with(alert, True, self.h.now)

    def _timer(self):
        h = self.h
        h.audio.prepare_timer = Mock(return_value=None)
        h.core.execute("one", "lin", dict(action="remind", when=h.now+60, text="带水"), h.now)
        self.d.schedule(h.now)
        h.resolve()
        self.assertIsNone(self.d.timer_wav)
        h.now += 60
        h.frames(count=0, n=1)

    @requires_voice_assets
    def test_offline_timer_can_interrupt_asr_and_use_same_voice(self):
        d, h = self.d, self.h
        self._timer()
        d.mode, d.job = "parse", Future()
        d.turn = d.dialog.begin(None, h.now)
        d.deadline = h.now + 42
        d.net.submit = Mock(side_effect=AssertionError("不得等待网络线程"))
        d.advance(h.now)
        d.show(h.now, 0)
        self.assertIn("带水", str(h.vision.render.call_args))
        d.timer_job.resolve()
        d.advance(h.now)
        self.play.assert_called_once_with(local.word("timer"), d.timer_stop)
        self.assertIsNone(h.core.next_timer())
        self.assertEqual(d.mode, "parse")

    @requires_voice_assets
    def test_offline_due_timer_does_not_need_recipient_or_network(self):
        d, h = self.d, self.h
        self._timer()
        d.schedule(h.now)
        d.show(h.now, 0)
        h.resolve()
        self.play.assert_called_once_with(local.word("timer"), d.stop)
        self.assertIn("带水", d.notice)
        self.assertIsNone(h.core.next_timer())
        self.assertFalse(h.client.mock_calls)

    def test_silent_output_cannot_deliver_due_timer(self):
        self._timer()
        self.play.return_value = False
        self.d.schedule(self.h.now)
        self.h.resolve()
        self.assertIsNotNone(self.h.core.next_timer())
        self.assertGreater(self.d.retry_play, self.h.now)

    @requires_voice_assets
    def test_multiple_reminders_have_their_own_local_clip(self):
        d,h = self.d,self.h
        for code in ("一","二"):
            h.core.execute(code, "lin", dict(action="remind", when="return", text="拿钥匙"+code), h.now)
        h.frames(n=12)
        h.frames("lin", "min")
        d.schedule(h.now)
        self.assertEqual(d.active["text"], "你有多条新提醒。")
        h.resolve()
        self.play.assert_called_once_with(local.word("multi_timer"), d.stop)
        self.assertIsNone(d.auto_delivery(h.now))
        self.assertEqual(h.core.db.execute("SELECT COUNT(*) FROM reminders WHERE state='ready'").fetchone()[0], 2)

    def message(self):
        h = self.h
        h.core.execute("msg", "lin", dict(action="message", recipient="姐姐", text="记得关窗"), h.now)
        h.frames("min")

    @requires_voice_assets
    def test_only_private_hint_no_receipt_no_auto_loop_then_online_read(self):
        h,d = self.h,self.d
        self.message()
        d.touch = Mock()
        d.menu = None
        h.client.replies = True
        h.client.compose.side_effect = CloudError("offline")
        d.warmed = False
        d.schedule(h.now)
        h.resolve()
        self.assertEqual(d.active["_local_clip"], "private")
        h.resolve()
        self.play.assert_called_once_with(local.word("private"), d.stop)
        self.assertIsNone(d.receipt)
        self.assertIsNone(h.core.db.execute("SELECT completed FROM messages").fetchone()[0])
        self.assertIsNone(d.auto_delivery(h.now))
        h.now += 62
        h.frames("min")
        h.client.compose.side_effect = lambda kind, text, **kw: text
        h.client.speech.return_value = b"same-voice-body"
        d.schedule(h.now)
        h.resolve()
        h.resolve()
        self.play.assert_called_with(b"same-voice-body", d.stop)
        self.assertIsNotNone(h.core.db.execute("SELECT completed FROM messages").fetchone()[0])

    def test_private_hint_without_face_keeps_screen_hidden(self):
        h, d = self.h, self.d
        self.message()
        h.frames(count=0)
        turn = d.dialog.begin(None, h.now)
        item = d.dialog.submit_verified(turn, dict(action="inbox"), h.now, speaker="min", count=0)
        self.assertTrue(item.get("voice_only"))
        d.start_voice(item, h.now)
        d.show(h.now, 0)
        self.assertNotIn("关窗", str(h.vision.render.call_args))
        h.resolve()
        self.assertNotIn("关窗", d.notice)
        self.assertIsNone(h.core.db.execute("SELECT completed FROM messages").fetchone()[0])

    @requires_voice_assets
    def test_no_fake_departure_completion_or_disclosure(self):
        d,h = self.d,self.h
        h.core.execute("a", "lin", dict(action="remind", text="带门卡", when="return"), h.now)
        h.frames(n=12)
        h.frames("lin")
        d.schedule(h.now)
        self.assertEqual(d.active["_local_clip"], "leave")
        d.stop.started.set()
        h.frames(n=1)
        d.show(h.now, 0)
        self.assertNotIn("门卡", str(h.vision.render.call_args))
        h.resolve()
        self.play.assert_called_once_with(local.word("leave"), d.stop)
        self.assertEqual(h.core.db.execute("SELECT state FROM reminders").fetchone()[0], "ready")

    @requires_voice_assets
    def test_ack_still_has_prepared_clip_after_cloud_rejection(self):
        h,d = self.h,self.d
        h.client.replies = True
        h.client.speech.side_effect = CloudError()
        h.client.compose.side_effect = lambda kind, text: text
        from xiaosong.replies import Request
        item = dict(text="记好啦", reply=Request("ack_timer","记好啦"), ack=23,
                    line_wav=fixed_clip(23))
        d.start_voice(item, h.now)
        h.resolve()
        h.resolve()
        self.play.assert_called_once_with(fixed_clip(23), d.stop)
