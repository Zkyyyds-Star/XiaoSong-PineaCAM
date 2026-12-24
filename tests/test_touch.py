"""真实业务会话与临时数据库，模拟触屏、信号、身份与时间。"""

import unittest
from threading import Event
from unittest.mock import Mock, patch

from tests import test_runtime as fakes
from xiaosong import runtime
from xiaosong.intent import Unclear
from xiaosong.settings import ROOT, load
from xiaosong.starui import hit
from xiaosong.touch import Capture, Touch, TouchFeed


class Center(unittest.TestCase):
    def setUp(self):
        self.h = h = fakes.RuntimeTests()
        h.setUp()
        self.addCleanup(h.doCleanups)
        self.d, self.core = h.device, h.core
        self.d.touch = Mock()
        self.d.menu = self.ui = Touch(self.d)
        self.d.audio.capture = Mock(return_value=b"menu-pcm")
        h.vision.hit_menu = Mock()
        h.vision.render_menu = Mock()
        self.d.show(h.now, 1)

    def event(self, key, pressed):
        self.d.touch.read.return_value = (30, 30, pressed)
        self.h.vision.hit_menu.return_value = key
        self.d.check_touch()

    def tap(self, *keys):
        for key in keys:
            self.d.show(self.h.now, self.d.count)
            self.assertTrue(self.ui.visible)
            self.assertIn(key, [*dict(self.ui.items), "talk", "back"])
            self.event(key, True)
            self.event(key, False)

    def submit(self):
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "parse")
        self.d.advance(self.h.now)
        self.assertEqual(self.d.mode, "play")
        return self.d.active

    def speak(self, line, expect_play=True):
        self.h.begin_audio(line)
        self.h.resolve()
        if expect_play:
            self.assertEqual(self.d.mode, "play")
        return self.d.active

    def alert(self, seconds=60, owner="lin", public=False):
        return self.core.execute(
            "alarm",
            owner,
            dict(action="remind", when=self.h.now + seconds, text="喝水", public=public),
            self.h.now,
        )

    def test_slight_clock_offset_in_real_run_loop_does_not_reset_subpage(self):
        """帧时间先于读取触屏。用固定时钟逐个调用事件会漏掉这个问题。"""
        maix = Mock()
        h, d = self.h, self.d
        sensor = maix.touchscreen.TouchScreen.return_value
        sensor.read.side_effect = [(383, 352, True), (383, 352, False)]
        h.vision.check_exit.side_effect = [False, False, True]
        h.vision.hit_menu.return_value = "query"
        original = d.frame

        def frame():
            result = original()
            h.now += 0.025
            return result

        with (
            patch.dict("sys.modules", {"maix": maix}),
            patch.object(d, "frame", frame),
            patch.object(runtime, "sleep"),
        ):
            d.run()
        self.assertEqual(self.ui.page, "query")
        self.assertEqual(h.vision.render_menu.call_args.args[0], "query")
        sensor.close.assert_called_once()

    def test_feed_short_tap_between_frames_and_duplicate_ignored(self):
        feed = self.d.touch_feed = TouchFeed(self.d.touch, self.ui)
        epoch = self.ui.epoch
        self.h.vision.hit_menu.return_value = "query"
        for _ in range(2):
            feed.push(epoch, (383, 352, True))
            feed.push(epoch, (383, 352, False))
        self.d.check_touch(self.h.now)
        self.d.show(self.h.now, 1)
        self.assertEqual(self.ui.page, "query")
        self.h.vision.hit_menu.assert_called_once()

        # 驱动正常，推理让主循环取到同屏短按时已过 550 ms。用实际按钮坐标复测。
        h, d = self.h, self.d
        self.ui.reset()
        h.frames(count=0)
        h.cfg["weather"]["enabled"] = True
        h.client.replies = True
        h.vision.hit_menu.side_effect = lambda page, x, y, items: hit(
            640, 480, page, x, y, items
        )
        d.dialog.update_weather(
            dict(
                city="西安",
                rain=False,
                fetched_at=h.now,
                expires_at=h.now + 900,
                current=dict(at=h.now, code=1, temp=15, feels=11),
                attributions=["测试来源"],
            ),
            h.now,
        )
        d.schedule(h.now)
        self.assertEqual(d.mode, "listen")
        d.show(h.now, 0)
        for x, y, age in ((383, 352, 0.62), (420, 145, 1.4)):
            with (
                self.subTest(x=x, y=y, age=age),
                patch("xiaosong.touch.monotonic", side_effect=[1, 1.1]),
                patch.object(runtime, "monotonic", return_value=1 + age),
            ):
                feed.push(self.ui.epoch, (x, y, True))
                feed.push(self.ui.epoch, (0, 0, False))
                d.check_touch(h.now)
                d.show(h.now, 0)
        self.assertTrue(d.direct)
        self.assertIn("查询天气", h.vision.render.call_args.args[0])
        h.resolve()
        d.schedule(h.now)
        d.show(h.now, 0)
        self.assertIn("查询天气", h.vision.render.call_args.args[0])
        d.advance(h.now)
        self.assertEqual(d.mode, "reply")
        d.show(h.now, 0)
        for expected in ("西安", "15", "体感", "测试来源"):
            self.assertIn(expected, str(h.vision.render.call_args))
        self.assertIsNone(self.ui.visible)
        h.client.transcribe.assert_not_called()
        h.audio.capture.assert_not_called()

    def test_feed_stale_press_then_recent_release_does_not_activate(self):
        feed = self.d.touch_feed = TouchFeed(self.d.touch, self.ui)
        with (
            patch("xiaosong.touch.monotonic", side_effect=[1, 2]),
            patch.object(runtime, "monotonic", return_value=2),
        ):
            feed.push(self.ui.epoch, (383, 352, True))
            feed.push(self.ui.epoch, (383, 352, False))
            self.d.check_touch(self.h.now)
        self.assertFalse(self.d.touched)
        self.h.vision.hit_menu.assert_not_called()

        for key, age in (("talk", 0.8), ("query", 1.9)):
            with (
                self.subTest(key=key, age=age),
                patch("xiaosong.touch.monotonic", side_effect=[1, 1.08]),
                patch.object(runtime, "monotonic", return_value=1 + age),
            ):
                self.h.vision.hit_menu.return_value = key
                feed.push(self.ui.epoch, (383, 352, True))
                feed.push(self.ui.epoch, (0, 0, False))
                self.d.check_touch(self.h.now)
                self.assertEqual(self.ui.page, "home")
                self.assertFalse(self.d.manual)

        self.d.touch_feed = None
        self.tap("more")
        self.d.touch_feed = feed
        self.d.show(self.h.now, 1)
        self.h.vision.hit_menu.return_value = "quit"
        with (
            patch("xiaosong.touch.monotonic", side_effect=[1, 1.08]),
            patch.object(runtime, "monotonic", return_value=1.8),
        ):
            feed.push(self.ui.epoch, (383, 352, True))
            feed.push(self.ui.epoch, (0, 0, False))
            self.d.check_touch(self.h.now)
        self.assertEqual(self.ui.page, "more")
        self.assertIsNone(self.ui.owner)

    def test_feed_thread_stops_before_driver_close(self):
        read = Event()

        def sample():
            read.set()
            return (383, 352, True)

        self.d.touch.read.side_effect = sample
        feed = TouchFeed(self.d.touch, self.ui)
        feed.start()
        try:
            self.assertTrue(read.wait(1))
        finally:
            feed.close()
        self.assertFalse(feed.worker.is_alive())
        self.assertEqual(len(feed.drain()), 1)

    def test_feed_interrupted_gesture_does_not_survive_new_screen(self):
        feed = self.d.touch_feed = TouchFeed(self.d.touch, self.ui)
        self.h.vision.hit_menu.return_value = "query"
        feed.push(self.ui.epoch, (383, 352, True))
        self.d.check_touch(self.h.now)
        self.d.screen("等待", [])
        self.d.show(self.h.now, 1)
        feed.push(self.ui.epoch, (383, 352, False))
        self.d.check_touch(self.h.now)
        self.assertEqual(self.ui.page, "home")

    def test_menu_fallback_has_no_unlocked_corner_exit(self):
        self.d.menu = None
        self.d.touch.read.return_value = (600, 35, True)
        self.d.check_touch()
        self.assertFalse(self.d.exit_tap)
        self.assertTrue(self.d.manual)

    def test_voice_gate_cleared_when_new_person_enters(self):
        self.h.frames(count=0)
        self.ui.authorize("members", "min", self.h.now, voice=True)
        self.assertEqual(self.ui.owner, "min")
        self.h.frames(count=1, n=1)
        self.assertIsNone(self.ui.owner)

    def test_home_and_contacts(self):
        self.assertEqual(self.ui.page, "home")
        self.assertEqual(
            [label for _, label in self.ui.items], ["留言", "提醒", "查询", "更多"]
        )
        self.tap("mail", "send")
        self.d.show(self.h.now, 1)
        self.assertTrue(self.h.vision.render_menu.call_args.kwargs["private"])
        self.assertIn("姐姐", self.ui.items[0][1])
        self.tap("0")
        answer = self.speak("今晚出门记得带伞")
        self.assertTrue(answer["ok"])
        self.h.resolve()
        self.assertEqual(self.core._unread("lin"), [])
        self.assertIn("带伞", self.core._unread("min")[0]["body"])

    def test_selected_recipient_cannot_follow_changed_speaker(self):
        self.tap("mail", "send", "0")
        self.h.frames("an")
        self.assertFalse(self.speak("明天去超市")["ok"])
        self.assertFalse(self.core._unread("min"))

    def test_drag_and_unknown_touch_never_activate(self):
        self.event("query", True)
        self.event("more", True)
        self.event("query", False)
        self.assertEqual(self.ui.page, "home")
        self.event("exit", True)
        self.event("exit", False)
        self.assertFalse(self.d.exit_tap)
        self.assertFalse(self.d.manual)

    def test_voice_button_cancels_passive_listening(self):
        self.d.schedule(self.h.now)
        self.tap("talk")
        self.assertTrue(self.d.stop.is_set())
        self.h.resolve()
        self.assertTrue(self.speak("一分钟后提醒我喝水")["ok"])
        self.h.audio.capture.assert_called_once()
        self.assertTrue(self.core.next_timer())

    def test_no_face_no_access_to_member_names(self):
        self.h.frames(count=0)
        self.tap("more", "members")
        self.assertEqual(self.ui.page, "home")
        self.assertNotIn("王敏", str(self.ui.items))
        self.assertIsNone(self.ui.owner)

    def test_no_faces_still_allow_public_query(self):
        self.h.frames(count=0)
        self.tap("query", "facts", "wifi")
        self.assertTrue(self.submit()["local_only"])
        self.h.client.transcribe.assert_not_called()
        self.h.client.extract.assert_not_called()

    def test_guest_with_passive_listener_can_read_a_price(self):
        self.core.execute(
            "a",
            "lin",
            dict(action="publish", kind="price", item="拿铁", text="每杯18元"),
            self.h.now,
        )
        self.h.frames(count=0)
        self.d.schedule(self.h.now)
        self.tap("query", "facts", "price", "1")
        self.h.resolve()
        self.assertIn("18", self.submit()["text"])
        self.h.client.transcribe.assert_not_called()

    def test_group_uses_existing_authorization(self):
        self.tap("mail", "family")
        self.assertTrue(self.speak("出门记得带伞")["ok"])
        self.assertEqual(len(self.core._unread("an")), 1)
        self.assertEqual(len(self.core._unread("min")), 1)

    def test_private_touch_read_checks_again_before_show(self):
        self.h.leave_message()
        self.h.frames("min")
        self.tap("mail", "inbox")
        self.h.frames("lin")
        self.assertNotIn("鞋柜", self.submit()["text"])

    def test_voice_manages_volume_without_cloud_transcription(self):
        self.h.frames(count=0)
        self.d.voices = True
        self.d.command_speaker = Mock(return_value="min")
        self.tap("more", "volume")
        self.speak("ignored", expect_play=False)
        self.h.client.transcribe.assert_not_called()
        self.h.client.extract.assert_not_called()
        self.assertEqual(self.ui.owner, "min")
        self.tap("80")
        self.assertAlmostEqual(self.h.audio.level, 0.8)
        self.assertIsNone(self.ui.owner)
        self.h.audio.level = 0.1
        Touch(self.d)
        self.assertAlmostEqual(self.h.audio.level, 0.8)

    def test_voice_cannot_replace_someone_else_or_last_forever(self):
        self.h.frames(count=0)
        self.d.voices = True
        self.d.command_speaker = Mock(return_value="min")
        self.tap("more", "members")
        self.speak("ignored", expect_play=False)
        self.d.show(self.h.now, 0)
        self.assertFalse(self.h.vision.render_menu.call_args.kwargs["private"])
        self.tap("0")
        self.assertEqual(self.ui.page, "home")
        self.assertIsNone(self.d.control)
        self.ui.authorize("members", "min", self.h.now, voice=True)
        self.h.now += 20
        self.h.frames(count=0)
        self.assertIsNone(self.ui.owner)
        self.assertEqual(self.ui.page, "home")

    def test_new_voice_conflict_denies_management(self):
        self.h.frames(count=0)
        self.d.voices = True
        self.d.command_speaker = Mock(return_value="min")
        self.tap("more", "scenes")
        self.h.begin_audio("ignored")
        self.h.frames("lin")
        self.h.resolve()
        self.assertEqual(self.ui.page, "home")
        self.assertFalse(self.d.exit_tap)

    def test_multiface_cannot_read_or_manage(self):
        self.h.frames("lin", "an")
        self.d.voices = True
        self.tap("more", "members")
        self.assertFalse(self.d.manual)
        self.assertIsNone(self.ui.owner)
        self.h.now += 4
        self.tap("mail", "inbox")
        self.assertFalse(self.d.manual)
        self.assertIsNone(self.d.direct)

    def test_owner_loss_aborts_management(self):
        self.tap("more", "scenes")
        self.d.show(self.h.now, 1)
        self.event("office", True)
        self.h.frames("lin", "an", n=1)
        self.event("office", False)
        self.assertEqual(self.ui.page, "home")
        self.assertIsNone(self.d.control)

    def test_voice_only_inbox_never_draws_private_text(self):
        self.h.leave_message()
        self.h.frames(count=0)
        self.d.voices = True
        self.d.command_speaker = Mock(return_value="min")
        self.tap("mail", "inbox")
        item = self.speak("ignored")
        self.assertTrue(item["voice_only"])
        self.assertIn("鞋柜", item["text"])
        self.d.show(self.h.now, 0)
        self.assertNotIn("鞋柜", str(self.h.vision.render.call_args))
        self.h.frames("lin", "an", n=1)
        self.h.resolve()
        self.assertTrue(self.core._unread("min"))

    def test_manage_member_or_scene(self):
        self.tap("more", "scenes", "office")
        self.assertTrue(self.d.exit_tap)
        self.assertEqual(self.d.control, ("switch", "office"))

    def test_member_can_request_own_enrollment(self):
        self.tap("more", "members", "0", "voice")
        self.assertTrue(self.d.exit_tap)
        self.assertEqual(self.d.control, ("enroll", "voice", "lin", "lin"))

    def test_direct_reminder_after_menu(self):
        self.tap("remind", "new", "60")
        self.assertTrue(self.speak("喝水")["ok"])
        self.assertEqual(self.core.next_timer()[1], self.h.now + 60)

    def test_timers_keep_running_in_menu(self):
        self.assertTrue(self.alert(1)["ok"])
        self.tap("query", "objects")
        self.h.frames(count=0, n=3)
        self.d.schedule(self.h.now)
        self.assertIn("timer_id", self.d.active)
        self.assertRegex(self.d.active["text"], "喝.*水")

    def test_cancel_needs_current_owner_and_does_not_delete(self):
        self.assertTrue(self.alert()["ok"])
        rid = self.core.next_timer()[0]
        self.h.frames("min")
        self.assertFalse(self.core.cancel_own_timer("lin", rid, self.h.now))
        self.assertFalse(self.core.cancel_own_timer("min", rid, self.h.now))
        self.h.frames("lin")
        self.tap("remind", "cancel", "0", "approve")
        self.assertFalse(self.core.next_timer())
        self.assertEqual(
            self.core.db.execute("select state from reminders where id=?", (rid,)).fetchone()[
                0
            ],
            "expired",
        )
        self.assertFalse(self.core.cancel_own_timer("lin", rid, self.h.now))

    def test_cancel_departure_discards_prepared_clip(self):
        self.d.client.replies = True
        self.assertTrue(self.core.execute(
            "exit-test", "lin", dict(action="remind", when="return", text="带钥匙"), self.h.now
        )["ok"])
        self.d.prepare_departure({"id": "exit-test"}, "lin", self.h.now)
        cached = next(iter(self.d.departures.values()))
        self.tap("remind", "cancel", "0", "approve")
        self.assertTrue(cached.cancel.is_set())
        self.assertTrue(cached.job.cancelled())
        self.assertFalse(self.d.departures)

    def test_cancel_discards_presynthesized_audio(self):
        self.assertTrue(self.alert()["ok"])
        self.d.timer = self.core.next_timer()
        self.d.timer_wav = b"stale"
        self.tap("remind", "cancel", "0", "approve")
        self.assertIsNone(self.d.timer)
        self.assertIsNone(self.d.timer_wav)
        self.assertTrue(self.d.timer_cancel.is_set())

    def test_public_timers_not_cancellable(self):
        self.alert(public=True)
        self.assertFalse(self.core.own_timers("lin", self.h.now))
        self.assertFalse(
            self.core.cancel_own_timer("lin", self.core.next_timer()[0], self.h.now)
        )

    def test_confirm_cannot_cancel_after_due(self):
        self.alert(1)
        self.tap("remind", "cancel", "0")
        self.h.frames("lin", n=2)
        self.tap("approve")
        self.assertIsNotNone(self.core.next_timer())

    def test_cancel_or_secrets_never_saved_as_draft(self):
        for text in ("取消", "算了", "银行卡密码是123456"):
            with self.assertRaises(Unclear):
                Capture("message", "姐姐").interpret(self.d.dialog, {}, text, None)

    def test_notes_do_not_become_public(self):
        self.tap("query", "notes_menu", "note")
        self.assertTrue(self.speak("周四约了同学吃饭")["ok"])
        self.assertFalse(
            self.core.db.execute("select count(*) from public_knowledge").fetchone()[0]
        )
        self.assertEqual(
            self.core.db.execute("select count(*) from personal_notes").fetchone()[0], 1
        )

    def test_custom_timer_with_time_and_body(self):
        self.tap("remind", "new", "custom")
        self.assertTrue(self.speak("三分钟后去会议室")["ok"])
        self.assertEqual(self.core.next_timer()[1], self.h.now + 180)

    def test_catalog_never_writes_during_lookup(self):
        self.tap("query", "facts", "fact", "0")
        self.speak("营业时间是八点")
        self.assertFalse(self.h.count_saved())

    def test_query_by_named_item(self):
        self.core.execute(
            "memo", "lin", dict(action="remember", item="笔记本", text="在沙发上"), self.h.now
        )
        self.h.frames(count=0)
        self.tap("query", "objects", "recent", "1")
        self.assertIn("沙发", self.submit()["text"])

    def test_leave_timer_cancellation(self):
        self.core.execute(
            "leave", "lin", dict(action="remind", when="return", text="拿钥匙"), self.h.now
        )
        self.tap("remind", "cancel", "0", "approve")
        self.h.frames(count=0, n=10)
        self.h.frames("lin")
        self.assertIsNone(self.core.next_delivery(self.h.now))

    def test_switch_to_empty_scene_cancel_keeps_previous(self):
        from xiaosong.menu import switch_scene

        cfg = self.h.cfg
        target = dict(load(ROOT / "config" / "office.json"), data_dir=cfg["data_dir"])
        with patch("xiaosong.menu._choose", return_value=(target, "exit")):
            result, _ = switch_scene(cfg, target)
        self.assertIs(result, cfg)

    def test_runtime_disallows_overwriting_another_identity(self):
        with (
            patch.object(
                runtime, "_run_once", side_effect=[("enroll", "face", "min", "lin"), None]
            ),
            patch(
                "xiaosong.menu._registered", return_value={"lin": {"face"}, "min": {"voice"}}
            ),
            patch("xiaosong.menu.enroll") as save,
            patch("xiaosong.runtime.os.umask"),
        ):
            runtime.run(self.h.cfg)
            save.assert_not_called()

    def test_registered_launcher_opens_assistant_without_member_list(self):
        from xiaosong import menu

        maix = Mock()
        maix.app.need_exit.return_value = False
        with (
            patch.dict("sys.modules", {"maix": maix}),
            patch.object(menu, "_registered", return_value={"lin": {"face"}}),
            patch.object(menu, "_choose") as choose,
            patch.object(runtime, "run", return_value=0) as run,
        ):
            self.assertEqual(menu.main(), 0)
            run.assert_called_once()
            choose.assert_not_called()

    def test_exit_requires_new_verification_after_back(self):
        self.tap("more", "quit", "back")
        self.h.frames(count=0)
        self.tap("more", "quit")
        self.assertFalse(self.d.exit_tap)
        self.assertIsNone(self.ui.owner)

    def test_cues_do_not_mask_new_mail(self):
        self.h.leave_message()
        self.h.frames("min")
        self.d.record_plan = Capture("find")
        order = []
        self.d.say = lambda index, stop, *args: order.append(index) or True
        self.h.audio.speak.side_effect = lambda text, stop: order.append(text) or True
        self.d.on_wake(self.d.stop)
        self.assertEqual(order, [0, "请说要查的物品名称。"])
