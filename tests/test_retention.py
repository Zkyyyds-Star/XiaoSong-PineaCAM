"""只在临时三库中模拟时钟和投递结果。"""

from contextlib import closing
from datetime import datetime
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase

from xiaosong import retention
from xiaosong.core import Core
from xiaosong.note_dates import planned_day


def stamp(text):
    return datetime.fromisoformat(text + "+08:00").timestamp()


DAY = 86400
WEEK = DAY * 7
EMPTY = dict(reminders=0, messages=0, personal_notes=0)


class RetentionTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "xiaosong.sqlite3"
        self.settings = dict(
            scene="home", data_dir=directory.name, stable_seconds=0, timezone="Asia/Shanghai",
            members=[dict(id="a", name="甲"), dict(id="b", name="乙"), dict(id="c", name="丙")],
        )
        self.core = Core(self.settings)
        self.addCleanup(lambda: self.core.close())
        self.start = stamp("2026-12-31T23:59:30")

    @property
    def db(self):
        return self.core.db

    def rows(self, query):
        return list(map(tuple, self.db.execute(query)))

    def save(self, request, action, text, **kwargs):
        self.core.observe(["a"], 1, self.start)
        answer = self.core.execute(
            request, "a", dict(action=action, text=text, **kwargs), self.start
        )
        self.assertTrue(answer["ok"], answer)
        return answer["text"]

    def sweep(self, now, **kwargs):
        return retention.cleanup(self.db, "home", now, self.core.tz, **kwargs)

    def test_only_full_playback_counts_and_clocks_start_at_completion(self):
        t = self.start
        self.save("timer", "remind", "拿药", when=t + 60)
        self.save("private", "message", "取车", recipient="乙")
        self.core.observe(["b", "c"], 2, t + 1)
        notice = self.core.next_delivery(t + 1)
        self.assertTrue(notice["notice"])
        self.core.finish(notice["id"], True, t + 1)
        self.core.observe(["b"], 1, t + 2)
        self.core.finish(self.core.next_delivery(t + 2)["id"], False, t + 2)
        self.core.finish(self.core.next_delivery(t + 60)["id"], False, t + 60)
        self.assertEqual(self.sweep(t + 8 * DAY), EMPTY)
        self.assertEqual(self.rows("SELECT notified,completed FROM messages"), [(1, None)])
        # 失败后仍能补报。计时从真正播放完毕算起。
        done = t + 9 * DAY
        self.core.observe(["b"], 1, done)
        for expected in ("拿药", "取车"):
            record = self.core.next_delivery(done)
            self.assertIn(expected, record["text"])
            self.core.finish(record["id"], True, done)
        self.assertEqual(self.sweep(done + WEEK - 0.001), EMPTY)
        self.assertEqual(self.sweep(done + WEEK), dict(EMPTY, reminders=1, messages=1))
        self.assertEqual(self.sweep(done + WEEK), EMPTY)

    def test_read_receipts_are_independent_of_siblings_and_expiry(self):
        t = self.start
        end = t + 20 * DAY
        self.save("family", "family", "记得带伞", expiry=end)
        self.core.observe(["b"], 1, t + 1)
        self.core.finish(self.core.next_delivery(t + 1)["id"], True, t + 1)
        self.assertEqual(self.sweep(t + WEEK + 1), dict(EMPTY, messages=1))
        self.assertEqual(self.rows("SELECT recipient FROM messages"), [("c",)])
        self.assertEqual(len(self.rows("SELECT * FROM family_delivery")), 1)
        self.assertEqual(self.core.wake_inbox(end - 1), {"c": (1, end)})
        self.assertFalse(self.core.wake_inbox(end))
        self.assertEqual(self.sweep(end + WEEK - 1), EMPTY)
        self.assertEqual(self.sweep(end + WEEK), dict(EMPTY, messages=1))
        self.assertFalse(self.rows("SELECT * FROM family_delivery"))
        self.assertFalse(self.rows("PRAGMA foreign_key_check"))

    def test_offline_midnight_expires_only_broadcast_even_before_poll(self):
        t = self.start
        self.save("all", "family", "关窗", due=t + 10)
        self.save("ordinary", "remind", "拿药", when=t + 10)
        self.save("next", "remind", "带钥匙", when="return")
        self.core.close()
        self.core = Core(self.settings)
        # 错过午夜，普通计时仍应补播，逐人留言也仍未读。
        self.assertEqual(self.sweep(t + 29 + WEEK), EMPTY)
        self.assertEqual(self.sweep(t + 30 + WEEK), dict(EMPTY, reminders=1))
        self.assertFalse(self.rows("SELECT * FROM family_broadcast"))
        self.assertEqual(self.rows("SELECT state FROM reminders ORDER BY id"), [("timer",), ("leave",)])
        self.assertEqual(set(self.core.wake_inbox(t + 30 + WEEK)), {"b", "c"})
        self.assertIn("拿药", self.core.next_delivery(t + 30 + WEEK)["text"])

    def test_expired_broadcast_is_removed_after_tick_not_cancelled_or_rain(self):
        t = self.start
        self.save("cancel", "remind", "不再提醒", when=t + 10)
        self.assertTrue(self.core.cancel_own_timer("a", 1, t))
        self.core.execute(
            "rain", None, dict(action="rain", text="有雨", slot="slot", expires_at=t + 30), t
        )
        self.save("f", "family", "关窗", due=t + 10, expiry=t + 20)
        self.assertIsNone(self.core.next_delivery(t + 60))
        self.assertEqual(self.sweep(t + WEEK + 60), dict(EMPTY, messages=2, reminders=1))
        self.assertEqual(self.rows("SELECT body FROM reminders ORDER BY id"), [("不再提醒",), ("有雨",)])

    def test_simple_date_parser_is_conservative(self):
        t, tz = self.start, self.core.tz
        for expected, notes in [
            ("2026-12-31", ["今晚去复诊", "我今天取票", "今天，记得交作业"]),
            ("2027-01-01", ["我明天要去修车", "明天去修车", "明天上午九点去取药",
                            "明早去复诊。", "2027年1月1日开会", "2027/1/1去取车", "2027-01-01出发"]),
            ("2027-01-04", ["下周一去体检", "下个星期一下午3点要去办卡"]),
            ("2028-02-29", ["2028年2月29号买花"]),
        ]:
            for body in notes:
                with self.subTest(body=body):
                    self.assertEqual(str(planned_day(body, t, tz)), expected)
        for body in (
            "每周二买菜", "我明天开始每天跑步", "明天去上课以后每周一次", "明天去修车并长期保存",
            "《明天》", "我喜欢“明天去修车”这句话", "“明天去修车”", "明天去买《明天》",
            "我明天要去修车是例句", "明日之星", "明天去修车，后天取车", "我明天去修车或后天去",
            "周二看牙", "下周末去复诊", "1月2日看牙", "2027-02-29开会", "2026-12-01去取车",
            "明天去考试可能有变化", "明天是生日", "昨天去了书店", "明天去体检？", "今天的感想",
            "今天去体检了", "明天去修车是个例子", "明天开会下个月复盘", "明天去看牙不要删除",
            "我明天", "明天要去", "明天带", "手册在柜子里", "", None, b"bad",
        ):
            with self.subTest(body=body):
                self.assertIsNone(planned_day(body, t, tz))

    def test_notes_use_end_of_local_plan_day_and_leave_other_notes_unchanged(self):
        self.save("fix", "note", "我明天要去修车")
        self.save("later", "note", "下周一体检")
        self.save("book", "note", "我喜欢《明天》")
        self.save("repeat", "note", "我明天开始每天跑步")
        self.save("keep", "note", "维修店电话在手册里")
        cutoff = stamp("2027-02-01T00:00:00")
        self.assertEqual(self.sweep(cutoff - 1), EMPTY)
        self.assertEqual(self.sweep(cutoff), dict(EMPTY, personal_notes=1))
        self.assertEqual(self.sweep(cutoff + 3 * DAY), dict(EMPTY, personal_notes=1))
        self.assertEqual(self.sweep(cutoff + 120 * DAY), EMPTY)
        self.assertEqual(self.rows("SELECT body FROM personal_notes ORDER BY id"), [
            ("我喜欢《明天》",), ("我明天开始每天跑步",), ("维修店电话在手册里",)
        ])

    def test_read_only_preview_batch_limits_and_no_repeated_requests(self):
        t = self.start
        self.save("old", "family", "关窗", expiry=t + 100, due=t + 1)
        self.save("plan", "note", "明天去取车")
        now = t + 100 * DAY
        before = self.path.read_bytes()
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as ro:
            self.assertEqual(retention.preview(ro, "home", now, self.core.tz),
                             dict(reminders=1, messages=2, personal_notes=1))
            self.assertFalse(ro.in_transaction)
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(self.sweep(now, limit=2), dict(EMPTY, messages=1, reminders=1))
        self.assertEqual(self.sweep(now, limit=2), dict(EMPTY, messages=1, personal_notes=1))
        self.assertEqual(self.sweep(now, limit=2), EMPTY)
        self.assertEqual(self.rows("SELECT item_id FROM events"), [(0,), (0,)])
        self.start = now + 1
        self.assertIn("处理过", self.save("old", "family", "关窗"))
        self.assertIn("处理过", self.save("plan", "note", "明天去取车"))
        self.assertFalse(self.rows("SELECT * FROM messages"))
        self.assertFalse(self.rows("SELECT * FROM personal_notes"))
        self.save("new", "family", "锁门")
        self.assertEqual(self.rows("SELECT item_id FROM events WHERE request_id='old'"), [(0,)])
        self.assertFalse(self.rows("PRAGMA foreign_key_check"))

    def test_scene_other_stores_and_identity_untouched_even_on_same_ids(self):
        self.save("plan", "note", "明天去看牙")
        self.save("item", "remember", "在书柜", item="书")
        self.save("price", "publish", "每杯十八元", kind="price", item="拿铁")
        self.save("wifi", "publish", "Demo-Wifi8", kind="wifi", item="访客WiFi密码")
        self.core.set_template("a", "test-ref", "test-version")
        with closing(Core(dict(self.settings, scene="office"))) as other:
            other.observe(["a"], 1, self.start)
            self.assertTrue(other.execute("plan", "a", dict(action="note", text="明天开会"), self.start)["ok"])
        queries = [f"SELECT * FROM {table}" for table in (
            "public.public_knowledge", "items.memos", "face_templates", "aliases", "members", "scenes"
        )] + ["SELECT * FROM events WHERE request_id!='plan' OR scene!='home'"]
        before = [self.rows(query) for query in queries]
        self.assertEqual(self.sweep(self.start + 400 * DAY), dict(EMPTY, personal_notes=1))
        self.assertEqual([self.rows(query) for query in queries], before)
        self.assertEqual(self.rows("SELECT scene FROM personal_notes"), [("office",)])

    def test_failure_rolls_back_whole_batch_and_keeps_callers_transaction(self):
        self.save("family", "family", "关窗", due=self.start + 10, expiry=self.start + 60)
        late = self.start + 10 * DAY
        self.db.execute("""CREATE TEMP TRIGGER fail BEFORE DELETE ON messages
                         BEGIN SELECT RAISE(ABORT,'simulated'); END""")
        timeout = self.rows("PRAGMA busy_timeout")
        with self.assertRaises(sqlite3.IntegrityError):
            self.sweep(late)
        self.assertEqual(self.rows("PRAGMA busy_timeout"), timeout)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.rows("SELECT item_id FROM events"), [(2,)])
        self.assertEqual(len(self.rows("SELECT * FROM family_broadcast")), 1)
        self.assertEqual(len(self.rows("SELECT * FROM family_delivery")), 2)
        self.db.execute("DROP TRIGGER fail")
        self.db.execute("BEGIN")
        with self.assertRaises(sqlite3.OperationalError):
            self.sweep(late)
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()
        self.assertEqual(self.sweep(late), dict(EMPTY, messages=2, reminders=1))

    def test_busy_writer_defers_the_batch_and_releases_the_read_lock(self):
        self.save("plan", "note", "明天去看牙")
        now = self.start + 40 * DAY
        timeout = self.rows("PRAGMA busy_timeout")
        with closing(sqlite3.connect(self.path)) as other:
            other.execute("BEGIN IMMEDIATE")
            with self.assertRaises(sqlite3.OperationalError):
                self.sweep(now)
            self.assertEqual(self.rows("PRAGMA busy_timeout"), timeout)
            self.assertFalse(self.db.in_transaction)
            other.commit()
        self.assertEqual(self.sweep(now), dict(EMPTY, personal_notes=1))

    def test_damaged_dates_invalid_clock_or_unsafe_connection_are_not_deleted(self):
        self.save("plan", "note", "明天开会")
        with self.db:
            self.db.execute("UPDATE personal_notes SET created='invalid'")
        for bad in [float("inf"), float("nan"), -1, False, None]:
            with self.assertRaises(ValueError):
                self.sweep(bad)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.sweep(self.start + 365 * DAY), EMPTY)
        self.db.execute("PRAGMA foreign_keys=OFF")
        with self.assertRaises(sqlite3.IntegrityError):
            self.sweep(self.start + 365 * DAY)
        self.assertEqual(self.rows("SELECT body FROM personal_notes"), [("明天开会",)])
