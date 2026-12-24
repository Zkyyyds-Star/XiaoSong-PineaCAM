"""普通口语中的个人计划不能落进共享库。使用模拟身份和临时三库。"""

from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from xiaosong import personal
from xiaosong.core import Core
from xiaosong.intent import Unclear
from xiaosong.session import Session


class SpokenNoteTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cfg = {
            "data_dir": temp.name,
            "scene": "test",
            "cloud": {"primary_intent": True},
            "members": [{"id": "a", "name": "小禾"}, {"id": "b", "name": "小宁"}],
        }
        self.core = Core(cfg)
        self.addCleanup(self.core.close)
        self.session = Session(cfg, self.core)
        self.now = 1_800_000_000
        self.core.observe([], 0, self.now)

    def ask(self, text, speaker=None, extract=None):
        turn = self.session.begin(self.core.actor, self.now)
        intent = self.session.interpret(turn, text, extract)
        result = self.session.submit_verified(turn, intent, self.now, speaker, 0)
        if result.get("delivery_id"):
            self.core.finish(result["delivery_id"], True, self.now)
        return result

    def test_ordinary_agenda_uses_private_route_before_model(self):
        wrong = Mock(return_value={"action": "remember", "item": "修车", "text": "明天"})
        for spoken, body in (
            ("帮我记一下，明天要去修车", "明天要去修车"),
            ("帮我记住明天要去修车", "明天要去修车"),
            ("记一下，明天要去修车。", "明天要去修车"),
            ("小松，麻烦帮我记下来，我明天得去修车", "我明天得去修车"),
            ("记一下啊，后天上午九点我要去体检", "后天上午九点我要去体检"),
            ("下周三下午两点去取快递，帮我记一下吧", "下周三下午两点去取快递"),
            ("帮我记录一下，周末去看牙", "周末去看牙"),
        ):
            with self.subTest(spoken=spoken):
                expected = {"action": "note", "text": body}
                parser = self.session.parser
                self.assertEqual(parser.parse(spoken, self.now), expected)
                self.assertEqual(parser.parse_primary(spoken, self.now, wrong), expected)
                for extract in (None, wrong):
                    turn = self.session.begin(None, self.now)
                    self.assertEqual(self.session.interpret(turn, spoken, extract), expected)
        wrong.assert_not_called()

    def test_member_write_is_private_and_guests_cannot_write_or_read(self):
        spoken = "帮我记一下，明天要去修车"
        wrong = Mock(return_value={"action": "publish", "kind": "fact", "item": "修车"})
        self.assertFalse(self.ask(spoken, extract=wrong)["ok"])
        result = self.ask(spoken, "a", wrong)
        self.assertTrue(result["ok"])
        self.assertNotIn("修车", result["text"])
        wrong.assert_not_called()
        self.assertFalse(self.ask("我的备忘")["ok"])
        self.assertNotIn("修车", self.ask("我的备忘", "b")["text"])
        self.assertIn("明天要去修车", self.ask("我的备忘", "a")["text"])
        self.assertNotIn("明天要去修车", self.ask("查一下备忘，修车")["text"])
        db = self.core.db
        self.assertEqual(db.execute("SELECT COUNT(*) FROM personal_notes").fetchone()[0], 1)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM items.memos").fetchone()[0], 0)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM public.public_knowledge").fetchone()[0], 0)

    def test_question_and_compound_request_are_not_saved(self):
        for spoken in (
            "记一下，明天去修车吗？",
            "帮我记一下，明天要去修车，顺便提醒我带伞",
            "记住，明天要去修车，算了",
            "记一下，明天去取验证码123456",
        ):
            with self.subTest(spoken=spoken), self.assertRaises(Unclear):
                self.ask(spoken, "a")
        self.assertEqual(self.core.db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)

    def test_existing_public_and_directed_routes_are_preserved(self):
        for spoken, action in (
            ("帮我记一下，笔记本放在沙发上了", "remember"),
            ("记住演示资料，已经打印好了", "remember"),
            ("记一下，拿铁每杯十八元", "publish"),
            ("记住，我们家平时晚上七点吃饭", "publish"),
            ("明天上午九点提醒我去修车", "remind"),
            ("一分钟后提醒我喝水", "remind"),
            ("给小宁留言，明天要去修车", "message"),
            ("告诉大家，今晚六点吃饭", "family"),
        ):
            with self.subTest(spoken=spoken):
                turn = self.session.begin(None, self.now)
                intent = self.session.interpret(turn, spoken)
                self.assertEqual(intent["action"], action)

    def test_incomplete_dictation_never_reaches_extractor_or_databases(self):
        wrong = Mock(return_value={"action": "remember", "item": "我明天", "text": "我明天"})
        for text in (
            "我明天",
            "记一下我明天",
            "帮我记一下，我明天。",
            "记住我明天要",
            "记一下明天要去",
            "小松，帮我记一下，我明天……",
            "你好小松，帮我记一下，明天我要去，嗯。",
            "小松小松，记一下啊，后天早上呢。",
            "给我自己记一条，下周五下午三点我准备去",
            "我明天上午9:30，帮我记一下吧",
            "帮我记个备忘，我明天",
        ):
            with self.subTest(text=text):
                self.assertTrue(personal.incomplete_plan(text))
                with self.assertRaises(Unclear):
                    self.session.parser.parse(text, self.now)
                with self.assertRaises(Unclear):
                    self.session.parser.parse_primary(text, self.now, wrong)
                for extract in (None, wrong):
                    with self.assertRaises(Unclear):
                        self.ask(text, "a", extract)
        wrong.assert_not_called()
        with self.assertRaises(ValueError):
            personal.save(self.core.db, "test", "a", "我明天要去", self.now)
        for table in ("events", "personal_notes", "items.memos", "public.public_knowledge"):
            self.assertEqual(self.core.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)

    def test_complete_commands_and_clock_answers_are_not_fragments(self):
        for text in (
            "明天上午九点半", "明天上午9:30", "明天上午九点提醒我去修车",
            "帮我记一下，明天要去修车", "小松，我明天得开会", "明天下不下雨",
            "笔记本放在书桌上了", "拿铁每杯十八元", "店里明天上午九点开门",
            "给姐姐留言，明天见", "告诉大家明天出门记得带伞", None,
        ):
            with self.subTest(text=text):
                self.assertFalse(personal.incomplete_plan(text))
        self.assertTrue(self.ask("你好小松，帮我记一下，明天要去修车。", "a")["ok"])
        self.assertIn("明天要去修车", self.ask("我的备忘", "a")["text"])
