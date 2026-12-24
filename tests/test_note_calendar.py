"""通过真实的个人备忘读写接口模拟跨日查询，不改系统时间。"""

from datetime import datetime
from itertools import count
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock

from xiaosong.core import Core
from xiaosong.personal import parse
from xiaosong.replies import Request, render


def local_time(value):
    return datetime.fromisoformat(value + "+08:00").timestamp()


class NoteCalendarTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.core = Core(
            {
                "data_dir": temp.name,
                "scene": "test",
                "timezone": "Asia/Shanghai",
                "stable_seconds": 0,
                "members": [{"id": "a", "name": "小禾"}, {"id": "b", "name": "小宁"}],
            }
        )
        self.addCleanup(self.core.close)
        self.ids = count()

    def execute(self, when, intent, actor="a"):
        now = local_time(when)
        self.core.observe([actor], 1, now)
        result = self.core.execute(str(next(self.ids)), actor, intent, now)
        self.assertTrue(result["ok"], result["text"])
        return result["text"]

    def save(self, when, body, actor="a"):
        self.execute(when, {"action": "note", "text": body}, actor)

    def read(self, when, item="", actor="a"):
        return self.execute(when, {"action": "notes", "item": item}, actor)

    def test_one_record_keeps_its_original_date_across_new_year(self):
        created = "2026-12-31T23:59:58"
        body = "我明天要去修车"
        self.save(created, body)
        self.assertIn("明天要去修车", self.read("2026-12-31T23:59:59"))
        today = self.read("2027-01-01T00:00:00")
        self.assertIn("今天", today)
        self.assertIn("修车", today)
        self.assertNotIn("明天", today)
        yesterday = self.read("2027-01-02T10:00:00")
        self.assertIn("昨天", yesterday)
        self.assertIn("修车", yesterday)
        self.assertNotIn("明天", yesterday)
        later = self.read("2027-01-10T11:00:00")
        self.assertRegex(later, r"0?1月0?1[日号]")
        self.assertIn("修车", later)
        self.assertNotIn("明天", later)
        rows = self.core.db.execute("SELECT body, created FROM personal_notes").fetchall()
        self.assertEqual([tuple(row) for row in rows], [(body, local_time(created))])

    def test_leap_day_is_one_calendar_day(self):
        self.save("2028-02-28T23:59:59", "明天上午九点去取药")
        self.assertIn("今天上午九点", self.read("2028-02-29T00:00:00"))
        self.assertIn("昨天上午九点", self.read("2028-03-01T00:00:00"))

    def test_short_morning_and_evening_forms_keep_their_time_of_day(self):
        self.save("2026-04-30T10:00:00", "明早去复诊")
        self.save("2026-04-30T11:00:00", "明晚去取车")
        reply = self.read("2026-05-01T08:00:00")
        self.assertRegex(reply, r"今(?:天)?早[上晨]?去复诊")
        self.assertRegex(reply, r"今(?:天)?晚[上]?去取车")
        self.assertNotRegex(reply, "明[早晚]")

    def test_today_search_uses_each_rows_own_date_and_author(self):
        self.save("2026-03-31T21:00:00", "明天去修车")
        self.save("2026-03-31T22:00:00", "明天去看牙", "b")
        self.save("2026-04-01T07:00:00", "明天去买花")
        today = self.read("2026-04-01T08:00:00", "今天")
        self.assertIn("修车", today)
        self.assertNotIn("买花", today)
        self.assertNotIn("看牙", today)
        tomorrow = self.read("2026-04-01T08:00:01", "明天")
        self.assertIn("买花", tomorrow)
        self.assertNotIn("修车", tomorrow)
        self.assertNotIn("看牙", tomorrow)
        other = self.read("2026-04-01T08:00:02", "今天", "b")
        self.assertIn("看牙", other)
        self.assertNotIn("修车", other)
        self.assertNotIn("买花", other)

    def test_natural_private_date_questions(self):
        for text in ("我今天有什么备忘", "今天我有哪些个人备忘", "查一下今天的个人备忘",
                     "请读我的今天的备忘", "我今天有备忘吗"):
            with self.subTest(text=text):
                self.assertEqual(parse(text), {"action": "notes", "item": "今天"})

    def test_date_filter_includes_short_forms_without_matching_wrong_days(self):
        self.save("2026-04-30T11:00:00", "明晚去取车")
        self.save("2026-04-30T11:10:00", "大后天去看球")
        self.assertNotIn("看球", self.read("2026-04-30T12:00:00", "后天"))
        self.assertIn("今晚去取车", self.read("2026-05-01T08:00:00", "今天"))
        self.assertIn("后天去看球", self.read("2026-05-01T08:00:01", "后天"))

    def test_explicit_weekday_and_literal_titles(self):
        self.save("2026-12-27T21:00:00", "下周一去借《明天》，下周三还书")
        self.assertIn("今天去借《明天》，后天还书", self.read("2026-12-28T09:00:00"))
        self.assertNotIn("还书", self.read("2026-12-28T09:00:01", "明天"))

    def test_cloud_receives_only_resolved_facts_and_cannot_move_the_date(self):
        self.save("2026-12-24T17:00:00", "我明天要去修车")
        source = self.read("2026-12-25T09:00:00")
        client = Mock()
        client.compose.return_value = "明天要去修车哦。"
        client.faithful.return_value = True
        client.speech.return_value = b"mock"
        request = Request("notes", source)
        self.assertTrue(request.accepts("今天要去修车哦。"))
        self.assertEqual(render(client, request, Event()), (source, b"mock"))
        client.compose.assert_called_once_with("notes", source)
        client.speech.assert_called_once_with(source)
        client.faithful.assert_not_called()

    def test_no_invented_completion_or_changed_time(self):
        for facts, changed in [
            ("昨晚去取车", "明晚去取车"),
            ("明早去取车", "明晚去取车"),
            ("原计划是昨天去修车", "昨天已经去了修车店"),
            ("大后天出发", "后天出发"),
            ("明天上午九点去体检", "明天下午九点去体检"),
        ]:
            self.assertFalse(Request("notes", facts).accepts(changed))
