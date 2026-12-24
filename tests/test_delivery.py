"""检查已登记对象、群发原子性、旧库兼容和播报时间边界。"""

import sqlite3
from datetime import datetime
from tempfile import TemporaryDirectory
from unittest import TestCase

from tests import test_runtime as fakes
from xiaosong import delivery
from xiaosong.core import Core
from xiaosong.session import Session
from xiaosong.settings import load


class DeliveryTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = dict(load(), data_dir=tmp.name)
        self.core = Core(self.cfg)
        self.addCleanup(lambda: self.core.close())
        self.now = datetime(2026, 12, 22, 9, tzinfo=self.core.tz).timestamp()
        self.end = self.now + 15 * 3600

    def reopen(self, *ids):
        self.core.close()
        self.core = Core(self.cfg, enrolled=ids)

    def say(self, request="1", **kw):
        data = {"action": "family", "text": "明天带伞", "expiry": self.end + 86400}
        data.update(kw)
        return self.core.execute(request, "min", data, self.now, verified_speaker="min")

    def rows(self, query):
        return [tuple(row) for row in self.core.db.execute(query)]

    def face(self, key, at):
        for dt in (-1, 0):
            self.core.observe([key], 1, at + dt)

    def test_partner_demo_can_only_seed_test_scene(self):
        from tools.partner_test import PracticeSession, practice_config, seed_family

        with self.assertRaises(ValueError):
            seed_family(Session(self.cfg, self.core), self.now)
        with TemporaryDirectory() as tmp:
            cfg = practice_config(self.cfg, tmp)
            test = Core(cfg)
            try:
                seed_family(PracticeSession(cfg, test), self.now)
                self.assertEqual(len(test._unread("lin", self.now)), 1)
                self.assertEqual(len(test._unread("an", self.now)), 1)
            finally:
                test.close()
        self.assertFalse(self.rows("select * from messages"))

    def test_no_other_enrolled_family(self):
        self.reopen("min")
        a = self.say(due=self.now + 120)
        self.assertFalse(a["ok"])
        self.assertIn("登记", a["text"])
        for table in ("messages", "reminders", "events"):
            self.assertEqual(self.rows(f"select * from {table}"), [])

    def test_snapshot_excludes_unenrolled_and_never_takes_cloud_targets(self):
        self.reopen("lin", "min", "not_a_member")
        self.assertTrue(self.say(recipients=["an"], recipient="an", actor="an")["ok"])
        self.reopen("lin", "min", "an")
        self.assertEqual(self.rows("select sender,recipient from messages"), [("min", "lin")])
        self.face("an", self.now + 20)
        self.assertIsNone(self.core.next_delivery(self.now + 20))

    def test_rollback_second_member_and_timer(self):
        for table, condition in [
            ("messages", "NEW.recipient='lin'"),
            ("reminders", "1"),
            ("events", "1"),
        ]:
            self.core.db.execute(f"""CREATE TEMP TRIGGER fail BEFORE INSERT ON {table}
                WHEN {condition} BEGIN SELECT RAISE(ABORT,'模拟写入失败'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                self.say(due=self.now + 60)
            for name in ("family_delivery", "messages", "reminders", "events"):
                self.assertFalse(self.rows("select * from " + name))
            self.core.db.execute("drop trigger fail")
        self.assertTrue(self.say(due=self.now + 60)["ok"])
        self.assertTrue(self.say(due=self.now + 60)["ok"])
        self.reopen("min", "lin", "an")
        self.assertTrue(self.say(due=self.now + 60)["ok"])
        self.assertEqual(
            self.rows("select count(*),count(distinct batch) from family_delivery"), [(2, 1)]
        )
        self.assertEqual(self.rows("select count(*) from reminders"), [(1,)])

    def test_invalid_window_or_sensitive_value_leaves_no_trace(self):
        for kw in (
            dict(expiry=self.now),
            dict(due=self.now),
            dict(due=self.end, expiry=self.end),
            dict(due="明天"),
            dict(expiry=False),
            dict(available=float("inf")),
            dict(available=self.end, expiry=self.end),
            dict(available=self.now + 300, due=self.now + 60),
            dict(text="门禁密码不能忘"),
        ):
            self.assertFalse(self.say(**kw)["ok"], kw)
        self.assertFalse(self.rows("select * from events"))
        self.assertFalse(self.rows("select * from messages"))
        self.assertFalse(self.rows("select * from reminders"))

    def test_sender_requires_verification_and_cannot_impersonate_others(self):
        session = Session(self.cfg, self.core)
        intent = dict(action="family", text="关窗", due=self.now + 60)
        self.face("lin", self.now)
        turn = session.begin("lin", self.now)
        self.assertFalse(session.submit_verified(turn, intent, self.now, speaker="min")["ok"])
        self.core.observe([], 0, self.now)
        turn = session.begin(None, self.now)
        self.assertFalse(session.submit_verified(turn, intent, self.now, count=0)["ok"])
        self.assertFalse(self.rows("select * from reminders"))
        answer = session.submit_verified(
            session.begin(None, self.now), intent, self.now, speaker="min", count=0
        )
        self.assertTrue(answer["ok"])
        self.assertNotIn("关窗", answer["text"])
        self.assertIn("广播", answer["text"])

    def test_one_same_sender_followup_only(self):
        s = Session(self.cfg, self.core)

        def ask(raw, speaker="min", delay=0):
            at = self.now + delay
            self.core.observe([], 0, at)
            turn = s.begin(None, at)
            return s.submit_verified(turn, s.interpret(turn, raw), at, speaker, 0)

        again = "五点半的时候再提醒大家一次"
        self.assertFalse(ask(again)["ok"])
        self.assertTrue(ask("告诉大家今天六点就开饭了")["ok"])
        self.assertTrue(ask(again, delay=12)["ok"])
        self.assertEqual(self.rows("select count(*) from messages"), [(2,)])
        self.assertEqual(self.rows("select due from reminders"), [(self.now + 8.5 * 3600,)])
        self.assertFalse(ask(again, delay=14)["ok"])
        self.assertTrue(ask("告诉大家今晚六点吃饭", delay=16)["ok"])
        self.assertFalse(ask(again, speaker="an", delay=20)["ok"])
        self.assertTrue(ask("告诉大家今晚六点吃饭", delay=25)["ok"])
        self.assertFalse(ask(again, delay=116)["ok"])
        self.assertEqual(self.rows("select count(*) from reminders"), [(1,)])

    def test_no_group_broadcast_of_exclusions_or_cancellations(self):
        from xiaosong.intent import Unclear

        s = Session(self.cfg, self.core)
        for phrase in [
            "告诉大家明天吃饭，别给姐姐发",
            "告诉全家，除了小安今晚七点吃饭",
            "通知大家，今晚六点收衣服，别给小安说",
            "提醒大家吃饭，我不想让爸爸知道",
            "通知大家，开会，取消通知",
        ]:
            with self.subTest(phrase=phrase), self.assertRaises(Unclear):
                s.interpret(s.begin("min", self.now), phrase)
        self.assertFalse(self.rows("select * from messages"))

    def test_delay_date_shift_and_separate_clock(self):
        due = self.end + 3600
        self.assertTrue(self.say(available=self.end, due=due)["ok"])
        self.face("an", self.end - 1)
        self.assertIsNone(self.core.next_delivery(self.end - 1))
        msg = self.core.next_delivery(self.end)
        self.assertIn("妈妈说，今天带伞", msg["text"])
        self.assertEqual(msg["reply"].context, {"留言": [{"来自": "妈妈", "原话": "今天带伞"}]})
        self.core.finish(msg["id"], True, self.end)
        self.assertIn("今天带伞", self.core.next_delivery(due)["text"])
        self.assertEqual(self.rows("select distinct body from messages"), [("明天带伞",)])
        self.assertEqual(
            delivery.for_listener("后天带伞，明早关窗", self.now, self.end, self.core.tz),
            "明天带伞，今早关窗",
        )

    def test_active_token_expires_during_render_and_invalidates_group_notice(self):
        for ids in (["lin"], ["lin", "an"]):
            self.reopen("min", "lin", "an")
            self.assertTrue(self.say(str(len(ids)), expiry=self.end)["ok"])
            for t in (self.end - 2, self.end - 1):
                self.core.observe(ids, len(ids), t)
            entry = self.core.next_delivery(self.end - 1)
            self.assertTrue(self.core.delivery_valid(entry["id"], self.end - 1))
            self.assertFalse(self.core.delivery_valid(entry["id"], self.end))
            self.core.finish(entry["id"], True, self.end)
            self.assertFalse(
                self.rows(
                    "select id from messages where completed is not null or notified != 0"
                )
            )
            self.assertIsNone(self.core.next_delivery(self.end))

    def test_expired_broadcast_does_not_replay_after_restart(self):
        self.assertTrue(self.say(due=self.now + 60, expiry=self.now + 120)["ok"])
        self.reopen("min", "lin", "an")
        self.face("an", self.now + 120)
        self.assertIsNone(self.core.next_delivery(self.now + 120))
        self.assertIsNone(self.core.next_timer())
        self.assertEqual(self.rows("select state from reminders"), [("expired",)])

    def test_inbox_honors_expiry_without_losing_other_letters(self):
        self.say("a", text="今天记得关窗", expiry=self.end)
        self.say("b", text="记得锁门", expiry=None)
        self.core.observe([], 0, self.end - 1)
        args = dict(verified_speaker="lin", voice_only=True)
        a = self.core.execute("read", "lin", dict(action="inbox"), self.end - 1, **args)
        self.assertIn("关窗", a["text"])
        self.assertIn("锁门", a["text"])
        self.core.finish(a["delivery_id"], True, self.end)
        b = self.core.execute("again", "lin", dict(action="inbox"), self.end, **args)
        self.assertNotIn("关窗", b["text"])
        self.assertIn("锁门", b["text"])
        self.core.finish(b["delivery_id"], True, self.end)
        self.assertFalse(self.core._unread("lin", self.end))

    def test_no_notice_consumed_after_departure(self):
        self.say()
        for t in (self.now, self.now + 1):
            self.core.observe(["lin", "an"], 2, t)
        notice = self.core.next_delivery(self.now + 1)
        self.core.observe([], 0, self.now + 1.1)
        self.assertFalse(self.core.delivery_valid(notice["id"], self.now + 1.1))
        self.core.finish(notice["id"], True, self.now + 1.1)
        self.assertFalse(self.rows("select id from messages where notified=1"))

    def test_pending_broadcast_does_not_repeat_yesterday_relative_date(self):
        self.say(due=self.now + 7200)
        self.reopen("lin", "an", "min")
        self.face("an", self.end + 60)
        m = self.core.next_delivery(self.end + 60)
        self.assertNotIn("timer_id", m)
        self.assertIn("今天带伞", m["text"])
        self.assertIsNone(self.core.next_timer())

    def test_office_does_not_send_household_content_to_coworkers(self):
        self.core.close()
        self.core = Core(dict(self.cfg, scene="office"))
        self.assertFalse(self.say()["ok"])
        self.assertFalse(self.rows("select * from messages"))

    def test_pre_upgrade_messages_remain_personal(self):
        self.core.db.execute("DROP TABLE family_delivery")
        self.core.execute(
            "legacy",
            "min",
            dict(action="message", text="取快递", recipient="弟弟"),
            self.now,
            verified_speaker="min",
        )
        self.reopen("lin", "min", "an")
        self.assertTrue(self.say()["ok"])
        self.assertEqual(len(self.core._unread("lin", self.now)), 2)
        self.assertEqual(len(self.core._unread("an", self.now)), 1)
        self.assertEqual(self.rows("pragma foreign_key_check"), [])


class DeliveryRuntimeTests(TestCase):
    def setUp(self):
        self.fx = fakes.RuntimeTests()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)

    def test_delayed_worker_discards_expired_public_audio(self):
        from concurrent.futures import Future
        from unittest.mock import Mock

        h = self.fx
        d = h.device
        d.audio.play_wav = Mock(return_value=True)
        self.assertTrue(
            h.core.execute(
                "announce",
                "lin",
                dict(action="family", text="关窗", due=h.now + 60, expiry=h.now + 61),
                h.now,
            )["ok"]
        )
        d.timer = h.core.next_timer()
        d.timer_wav = b"fake-wave"
        d.mode = "parse"
        d.turn = d.dialog.begin(None, h.now)
        d.job = Future()
        d.deadline = h.now + 180
        h.now += 60
        d.advance(h.now)
        self.assertTrue(d.ringing)
        h.now += 2
        d.timer_job.resolve()
        d.advance(h.now)
        d.audio.play_wav.assert_not_called()
        self.assertIsNone(d.ringing)
        self.assertIsNone(h.core.next_delivery(h.now))

    def test_recheck_before_speaking(self):
        h = self.fx
        h.frames("min")
        cmd = dict(action="family", text="关窗", expiry=h.now + 5)
        turn = h.device.dialog.begin("min", h.now)
        reply = h.device.dialog.submit(turn, cmd, h.now)
        h.device.client.replies = True
        req = h.device.request_for(reply, cmd, turn)
        self.assertNotIn("关窗", req.facts())
        self.assertTrue(req.accepts("王敏，我会分别转告其他家人。"))
        self.assertFalse(req.accepts("王敏，我已经转告其他家人。"))
        h.frames("lin")
        item = h.core.next_delivery(h.now)
        self.assertTrue(h.device.allowed(item))
        h.frames("lin", n=8)
        self.assertFalse(h.device.allowed(item))
        h.device.start_voice(item, h.now)
        self.assertIsNone(h.device.active)
        self.assertIsNone(h.core.next_delivery(h.now))
