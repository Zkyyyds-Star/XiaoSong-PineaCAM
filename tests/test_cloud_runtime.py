"""云端延迟、身份切换与到点播放。测试不打开网络、麦克风或相机。"""

from threading import Event
from unittest import TestCase
from unittest.mock import Mock

from tests import test_runtime as fakes
from xiaosong.cloud import CloudError
from xiaosong.replies import Request, render


from tests.voice_assets import requires_voice_assets


class CloudRuntimeTests(TestCase):
    def setUp(self):
        self.h = fakes.RuntimeTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.d = self.h.device
        self.d.dialog.primary_intent = True
        self.c = self.h.client
        self.c.replies = True
        self.c.compose.side_effect = lambda kind, text, **kwargs: text
        self.c.speech.return_value = b"cloud"
        self.d.audio.play_wav = Mock(return_value=True)
        self.d.audio.prepare_timer = Mock(return_value=b"local")

    def save_timer(self):
        self.c.extract.return_value = dict(action="remind", time="一分钟后", text="喝水")
        self.h.begin_audio("一分钟后提醒我喝水")
        self.c.compose.assert_not_called()
        self.h.resolve()
        self.assertEqual(self.h.count_saved(), 1)
        self.assertEqual(self.d.mode, "reply")
        self.c.extract.assert_called_once()
        self.c.compose.assert_not_called()

    def test_cloud_ack_never_writes_directly(self):
        self.save_timer()
        self.h.resolve()
        self.assertEqual(self.c.compose.call_args.args[0], "ack_timer")
        self.assertNotIn("小林", self.c.compose.call_args.args[1])
        self.assertIn("1分钟后提醒你喝水", self.d.active["text"])
        self.assertEqual(self.c.speech.call_args.args[0], self.d.active["text"])
        self.assertTrue(self.d.active["text"].startswith("小林主人，"))
        self.h.resolve()
        self.assertEqual(self.h.count_saved(), 1)
        self.h.audio.play_wav.assert_called_once_with(b"cloud", self.d.stop)

    def test_misheard_confirmation_retranscribed_locally(self):
        self.h.audio.transcribe.return_value = "一分钟后提醒我喝水"
        self.c.extract.return_value = {}
        self.h.begin_audio("好的，两分钟后我会提醒你喝水。")
        self.h.resolve()
        self.h.audio.transcribe.assert_called_once()
        self.c.extract.assert_called_once_with("一分钟后提醒我喝水")
        self.assertEqual(self.d.core.next_timer()[1], self.h.now + 60)

    def test_failed_authorization_never_composes(self):
        self.c.extract.return_value = dict(action="message", recipient="姐姐", text="快递到了")
        self.h.begin_audio("给姐姐留言，快递到了")
        self.h.frames("min")
        self.h.resolve()
        self.assertFalse(self.d.active["ok"])
        self.c.compose.assert_not_called()
        self.c.speech.assert_not_called()
        self.assertEqual(self.h.count_saved(), 0)
        self.assertNotIn("快递", str(self.d.active))

    def test_late_network_is_discarded_after_timeout(self):
        self.save_timer()
        pending = self.d.job
        self.h.now += 9
        self.d.advance(self.h.now)
        self.assertEqual(self.d.mode, "play")
        pending.resolve()
        self.c.speech.assert_not_called()
        self.h.resolve()
        self.assertEqual(self.h.count_saved(), 1)

    @requires_voice_assets
    def test_synthesis_failure_keeps_valid_text(self):
        self.save_timer()
        self.c.speech.side_effect = CloudError()
        self.h.resolve()
        self.assertIn("喝水", self.d.active["text"])
        self.assertEqual(self.d.active["_local_clip"], "saved")
        self.h.resolve()
        from xiaosong.local_voice import word
        self.h.audio.speak.assert_not_called()
        self.h.audio.play_wav.assert_called_once_with(word("saved"), self.d.stop)

    def test_no_private_delivery_if_company_arrives_while_composing(self):
        self.h.core.execute(
            "1", "lin", dict(action="message", recipient="姐姐", text="钥匙在鞋柜"), self.h.now
        )
        self.h.frames("min")
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "reply")
        pending = self.d.job
        self.h.frames("min", count=2)
        self.d.advance(self.h.now)
        pending.resolve()
        self.c.speech.assert_not_called()
        self.h.frames("min")
        self.assertIn("钥匙在鞋柜", self.h.core.next_delivery(self.h.now)["text"])

    def test_departure_from_command_prepares_before_departure_and_verifies_on_return(self):
        self.c.extract.return_value = {}
        self.h.begin_audio("下次出门提醒我带充电器")
        self.h.resolve()
        self.assertEqual(self.h.count_saved(), 1)
        self.assertEqual(len(self.d.departures), 1)
        cached = next(iter(self.d.departures.values()))
        self.assertEqual(cached.request.kind, "leave")
        self.assertEqual(self.d.mode, "reply")
        self.h.resolve()
        self.h.resolve()
        self.c.speech.reset_mock()
        self.h.audio.play_wav.reset_mock()
        cached.job.resolve()
        self.c.speech.assert_called_once()
        self.h.audio.play_wav.assert_not_called()
        self.assertIsNone(self.h.core.next_delivery(self.h.now))
        self.h.frames(n=12)
        self.h.frames("min")
        self.assertIsNone(self.h.core.next_delivery(self.h.now))
        self.d.schedule(self.h.now)
        self.h.frames("lin")
        self.d.schedule(self.h.now)
        self.assertTrue(self.d.stop.is_set())
        self.h.resolve()
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "play")
        self.assertIsNone(self.d.preview)
        self.h.resolve()
        self.assertFalse(self.d.departures)
        self.h.audio.play_wav.assert_called_once()
        self.c.speech.assert_called_once()
        self.assertIsNone(self.h.core.next_delivery(self.h.now))

    def test_departure_prepare_requires_current_authorised_creation_and_expires(self):
        self.h.core.execute("test", "lin", dict(action="remind", when="return", text="带钥匙"), self.h.now)
        for key, actor, delta in (("old", "lin", 0), ("test", "min", 0), ("test", "lin", 1)):
            self.d.prepare_departure({"id": key}, actor, self.h.now + delta)
            self.assertFalse(self.d.departures)
        self.d.prepare_departure({"id": "test"}, "lin", self.h.now)
        cached = next(iter(self.d.departures.values()))
        self.h.now = cached.expiry
        self.h.frames(n=1)
        self.assertFalse(self.d.departures)
        self.assertTrue(cached.job.cancelled())

    def test_timed_out_departure_does_not_start_a_second_request(self):
        self.d.schedule(self.h.now)
        self.h.core.execute("slow", "lin", dict(action="remind", when="return", text="拿钥匙"), self.h.now)
        self.d.prepare_departure({"id": "slow"}, "lin", self.h.now)
        cached = next(iter(self.d.departures.values()))
        self.h.frames(n=33)
        self.h.frames("lin")
        self.d.schedule(self.h.now)
        self.assertTrue(cached.cancel.is_set())
        self.assertTrue(cached.job.cancelled())
        self.assertFalse(self.d.departures)
        self.assertIsNone(self.d.preview)
        self.assertNotIn("reply", self.d.pending)
        self.assertIn("拿钥匙", self.d.pending["text"])

    def start_departure(self):
        self.h.core.execute("exit", "lin", dict(action="remind", when="return", text="带钥匙"), self.h.now)
        self.h.frames(n=10)
        self.h.frames("lin")
        item = self.h.core.next_delivery(self.h.now)
        item.pop("reply")
        item["line_wav"] = b"cached"
        self.d.start_voice(item, self.h.now)
        self.assertEqual(self.d.mode, "play")
        return item

    def test_turning_away_before_first_frame_does_not_authorize_playback(self):
        item = self.start_departure()
        self.h.frames(n=1)
        self.d.advance(self.h.now)
        self.assertTrue(self.d.stop.is_set())
        self.assertFalse(self.d.allowed(item))
        self.h.resolve()
        self.assertEqual(self.h.core.db.execute("SELECT state FROM reminders").fetchone()[0], "ready")

    def test_automatic_departure_can_finish_while_walking_away_but_hides_screen(self):
        item = self.start_departure()
        self.d.stop.started.set()
        self.h.frames(n=1)
        self.h.frames("min")
        self.d.advance(self.h.now)
        self.d.show(self.h.now, 1)
        self.assertNotIn("钥匙", str(self.h.vision.render.call_args))
        self.assertFalse(self.d.stop.is_set())
        self.assertTrue(self.d.allowed(item))
        self.h.resolve()
        self.assertFalse(self.d.allowed(item))
        self.assertEqual(self.h.core.db.execute("SELECT state FROM reminders").fetchone()[0], "done")
        self.h.frames("lin")
        self.assertIsNone(self.h.core.next_delivery(self.h.now))

    def test_hardware_failure_after_departure_start_is_not_delivery(self):
        self.start_departure()
        self.d.stop.started.set()
        self.h.audio.play_wav.return_value = False
        self.h.frames(n=1)
        self.h.resolve()
        self.assertEqual(self.h.core.db.execute("SELECT state FROM reminders").fetchone()[0], "ready")

    def test_regular_message_has_no_departure_signal(self):
        self.h.core.execute("message", "lin", dict(action="message", recipient="姐姐", text="带钥匙"), self.h.now)
        self.h.frames("min")
        item = self.h.core.next_delivery(self.h.now)
        self.assertIsNone(self.h.core.departure_signal(item["id"], self.h.now))
        self.h.frames(n=1)
        self.assertFalse(self.d.allowed(item))

    def test_departure_is_prepared_once_and_played_only_after_reverification(self):
        self.d.guided = self.d.warmed = True
        self.d.schedule(self.h.now)
        result = self.h.core.execute(
            "away", "lin", dict(action="remind", when="return", text="带充电器"), self.h.now
        )
        self.assertTrue(result["ok"])
        self.h.frames(n=12)
        self.h.frames("lin")
        self.d.schedule(self.h.now)
        self.assertIsNone(self.d.pending)
        self.assertEqual(self.d.preview.request.kind, "leave")
        self.assertIsNone(self.d.arrival_prompt(self.h.now))
        self.assertFalse(self.d.stop.is_set())
        self.h.frames(n=1)
        self.assertIsNone(self.h.core.actor)
        self.d.schedule(self.h.now)
        self.assertIsNone(self.d.pending)
        self.h.frames(count=1, n=1)
        self.d.preview.job.resolve()
        self.d.schedule(self.h.now)
        self.h.audio.play_wav.assert_not_called()
        self.assertFalse(self.d.stop.is_set())
        self.h.frames("lin")
        self.d.schedule(self.h.now)
        self.h.resolve()
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "play")
        self.h.resolve()
        self.c.speech.assert_called_once()
        self.h.audio.play_wav.assert_called_once()
        self.assertIsNone(self.d.preview)
        self.assertEqual(self.h.core.db.execute("SELECT state FROM reminders").fetchone()[0], "done")

    def test_departure_preview_never_survives_other_people_timeout_or_camera_error(self):
        self.d.schedule(self.h.now)
        self.h.core.execute(
            "away", "lin", dict(action="remind", when="return", text="拿钥匙"), self.h.now
        )
        self.h.frames(n=12)
        for ids, count in [(("min",), 1), (("lin",), 2), ((), -1), ((), 0)]:
            self.h.frames("lin")
            self.d.schedule(self.h.now)
            job = self.d.preview.job
            self.h.frames(*ids, count=count, n=61 if count == 0 else 1)
            self.assertIsNone(self.d.preview)
            self.assertTrue(job.cancelled())
            self.assertIsNone(self.h.core._playing)
            self.h.audio.play_wav.assert_not_called()

    def pending_preview(self):
        self.d.schedule(self.h.now)
        self.h.core.execute(
            "pending",
            "lin",
            dict(action="message", recipient="姐姐", text="钥匙在鞋柜"),
            self.h.now,
        )
        self.h.frames("min")
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "listen")
        self.assertFalse(self.d.stop.is_set())
        self.assertIsNone(self.d.pending)
        self.assertIsNone(self.h.core._playing)
        return self.d.preview.job

    def test_arrival_prompt_has_no_content_and_cannot_mark_read(self):
        self.d.guided = self.d.warmed = True
        self.d.schedule(self.h.now)
        self.h.core.execute(
            "arrive",
            "lin",
            dict(action="message", recipient="姐姐", text="钥匙在鞋柜"),
            self.h.now,
        )
        self.h.frames("min")
        self.d.schedule(self.h.now)
        pending = self.d.pending
        self.assertEqual(pending["text"], "你有一条新留言。")
        self.assertNotIn("鞋柜", str(pending))
        self.assertNotIn("id", pending)
        self.assertTrue(self.d.allowed(pending))
        self.assertIsNone(self.d.arrival_prompt(self.h.now))
        self.h.resolve()
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "play")
        self.h.resolve()
        self.assertIsNone(
            self.h.core.db.execute("SELECT completed FROM messages").fetchone()[0]
        )
        self.h.frames("lin", n=1)
        self.assertFalse(self.d.allowed(pending))

    def test_arrival_prompt_does_not_displace_timer_or_wake(self):
        self.pending_preview()
        self.d.warmed = self.d.guided = True
        self.d.timer = ("timer", self.h.now + 3)
        self.assertIsNone(self.d.arrival_prompt(self.h.now))
        self.d.timer = None
        self.d.awake.set()
        self.assertIsNone(self.d.arrival_prompt(self.h.now))

    def test_prepare_keeps_mic_until_reverified(self):
        ready = self.pending_preview()
        self.h.frames(count=1, n=1)
        ready.resolve()
        self.d.schedule(self.h.now)
        self.d.show(self.h.now, 1)
        self.assertNotIn("鞋柜", str(self.h.vision.render.call_args))
        self.assertFalse(self.d.stop.is_set())
        self.h.frames("min")
        self.d.schedule(self.h.now)
        self.assertTrue(self.d.stop.is_set())
        self.h.resolve()
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "play")
        self.h.resolve()
        self.h.audio.play_wav.assert_called_once_with(b"cloud", self.d.stop)
        self.assertIsNotNone(
            self.h.core.db.execute("SELECT completed FROM messages").fetchone()[0]
        )
        self.assertIsNone(self.d.preview)

    def test_preview_dropped_on_company_or_swap(self):
        for person, count in (("min", 2), ("lin", 1), (None, 0), (None, -1)):
            self.h.frames("lin")
            if not self.d.preview and self.d.mode == "idle":
                pending = self.pending_preview()
            else:
                self.h.frames("min")
                self.d.schedule(self.h.now)
                pending = self.d.preview.job
            self.h.frames(*([person] if person else []), count=count, n=1)
            pending.resolve()
            self.assertIsNone(self.d.preview)
            self.assertFalse(self.d.stop.is_set())
            self.h.audio.play_wav.assert_not_called()
            self.c.speech.assert_not_called()

    def test_preview_timeout_still_uses_authorized_original(self):
        job = self.pending_preview()
        self.h.frames("min", n=17)
        self.d.schedule(self.h.now)
        job.resolve()
        self.h.resolve()
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "play")
        self.assertIn("钥匙在鞋柜", self.d.active["text"])
        self.c.speech.assert_not_called()

    def test_voice_keeps_current_turn_when_face_flickers(self):
        self.h.core.execute(
            "1", "lin", dict(action="message", recipient="姐姐", text="钥匙在鞋柜"), self.h.now
        )
        self.h.frames("min")
        turn = self.d.dialog.begin("min", self.h.now)
        turn["solo_continuous"] = True
        item = self.d.dialog.submit_verified(
            turn, dict(action="inbox"), self.h.now, speaker="min", count=1
        )
        self.assertTrue(item["voice_only"])
        self.h.frames(count=1, n=1)
        self.assertTrue(self.d.allowed(item))
        self.h.frames("lin", n=1)
        self.assertFalse(self.d.allowed(item))
        self.h.frames("min")
        self.assertFalse(self.d.allowed(item))

    def make_timer(self):
        self.d.warmed = True
        self.h.core.execute(
            "1", "lin", dict(action="remind", text="喝水", when=self.h.now + 60), self.h.now
        )
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "prepare_timer")
        self.c.compose.side_effect = lambda kind, body: "该喝水啦，放松一下吧。"
        return self.d.timer_cloud

    def test_timer_cloud_can_finish_before_local(self):
        net = self.make_timer()
        net.resolve()
        self.h.resolve()
        self.c.compose.assert_called_once_with("timer", "喝水")
        self.assertEqual(self.d.timer_wav, b"cloud")
        self.h.now += 60
        self.h.frames(count=0, n=1)
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.active["text"], "小林主人，该喝水啦，放松一下吧。")
        self.h.resolve()
        self.h.audio.play_wav.assert_called_once_with(b"cloud", self.d.stop)
        self.assertIsNone(self.h.core.next_timer())

    def test_unavailable_timer_network_never_delays_audio(self):
        net = self.make_timer()
        self.h.resolve()
        self.h.now += 60
        self.d.schedule(self.h.now)
        net.resolve()
        self.h.resolve()
        self.h.audio.play_wav.assert_called_once_with(b"local", self.d.stop)
        self.c.speech.assert_not_called()
        self.assertIsNone(self.h.core.next_timer())

    def test_invalid_cloud_facts_fall_back_before_tts(self):
        request = Request(
            "timer", "小林主人，时间到啦，带两份文件。", "小林主人", ("带两份文件",)
        )
        for new in ("不要带两份文件。", "带一份文件。", "明天带两份文件。"):
            self.c.compose.side_effect = None
            self.c.compose.return_value = new
            self.assertEqual(render(self.c, request, Event()), (request.source, b"cloud"))
            self.c.speech.assert_called_with(request.source)

    def test_only_one_matching_memo_is_disclosed(self):
        for i, (item, body) in enumerate([("钥匙", "在鞋柜"), ("笔记本", "在书桌")]):
            self.h.core.execute(
                str(i), "lin", dict(action="remember", item=item, text=body), self.h.now
            )
        self.c.extract.return_value = dict(action="recall", item="笔记本")
        self.h.begin_audio("笔记本在哪")
        self.h.resolve()
        self.h.resolve()
        self.assertIn("在书桌", self.c.compose.call_args.args[1])
        self.assertNotIn("鞋柜", str(self.c.mock_calls))
