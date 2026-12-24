"""用虚构姓名、隔离收件箱和模拟文本检查收件人边界。"""

from contextlib import closing
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from xiaosong.core import Core
from xiaosong.intent import Interpreter, Unclear
from xiaosong.session import Session


class RecipientBoundaryTests(TestCase):
    def setUp(self):
        self.now = 1_800_000_000.0
        self.cfg = {
            "scene": "boundary",
            "members": [
                {"id": "sender", "name": "小安"},
                {"id": "a", "name": "王"},
                {"id": "b", "name": "小宁", "aliases": ["宁"]},
            ],
            "relations": [dict(speaker="sender", target="b", alias="姐姐")],
        }
        self.parser = Interpreter(self.cfg)

    def check_recipient(self, text, name, body):
        expected = dict(action="message", recipient=name, text=body)
        # 模拟云端错误地把完整姓名截成第一个字。
        model = Mock(return_value=dict(action="message", recipient=name[0], text=body))
        self.assertEqual(self.parser.parse(text, self.now), expected)
        self.assertEqual(self.parser.parse(text, self.now, model), expected)
        self.assertEqual(self.parser.parse_primary(text, self.now, model), expected)

    def test_unknown_full_name_retained_for_local_clarification(self):
        for prefix in ("告诉", "转告", "转达给"):
            for separator in ("，", "。", "：", "、", "；", " ", "说"):
                with self.subTest(prefix=prefix, separator=separator):
                    self.check_recipient(prefix + "王明" + separator + "记得带伞", "王明", "记得带伞")
        self.check_recipient("请告诉宁宁，快递到了", "宁宁", "快递到了")

    def test_single_character_requires_a_pause_or_explicit_message_verb(self):
        for text in ("告诉王，下午来", "转告王说下午来", "转达给王：下午来", "给王留言，下午来"):
            with self.subTest(text=text):
                self.check_recipient(text, "王", "下午来")
        self.check_recipient("告诉宁，快递到了", "宁", "快递到了")

    def test_single_character_without_separator_cannot_be_guessed_by_model(self):
        for text in ("告诉王明天来", "转告王明天来", "转达给王明天来", "我想请你转告王明天来"):
            model = Mock(return_value=dict(action="message", recipient="王", text="明天来"))
            with self.subTest(text=text):
                with self.assertRaises(Unclear):
                    self.parser.parse(text, self.now)
                with self.assertRaises(Unclear):
                    self.parser.parse(text, self.now, model)
                with self.assertRaises(Unclear):
                    self.parser.parse_primary(text, self.now, model)

    def test_longest_label_wins_and_must_be_followed_by_a_body(self):
        self.cfg["members"].extend(
            [dict(id="c", name="王明"), dict(id="d", name="王明宇"), dict(id="e", name="王说")]
        )
        self.parser = Interpreter(self.cfg)
        self.check_recipient("告诉王明宇下午来", "王明宇", "下午来")
        self.check_recipient("转告王明宇，下午来", "王明宇", "下午来")
        self.check_recipient("告诉王明，下午来", "王明", "下午来")
        self.check_recipient("告诉王说，下午来", "王说", "下午来")
        with self.assertRaises(Unclear):
            self.parser.parse("转告王明宇", self.now)

    def test_pause_inside_message_does_not_swallow_the_first_clause(self):
        self.check_recipient("告诉姐姐明天回来，带把伞", "姐姐", "明天回来,带把伞")
        self.check_recipient("告诉姐姐明天，早点回家", "姐姐", "明天,早点回家")
        self.check_recipient("请转告小宁带伞", "小宁", "带伞")

    def test_unresolved_name_never_writes_the_short_name_inbox(self):
        with TemporaryDirectory() as folder, closing(
            Core(dict(self.cfg, data_dir=folder), enrolled={"sender", "a", "b"})
        ) as core:
            dialog = Session(self.cfg, core)
            core.observe(["sender"], 1, self.now)
            now = self.now + 1
            core.observe(["sender"], 1, now)
            turn = dialog.begin("sender", now)
            intent = dialog.interpret(turn, "告诉王明，记得带伞")
            answer = dialog.submit_verified(turn, intent, now, speaker=None, count=1)
            self.assertFalse(answer["ok"])
            self.assertEqual(answer["clarify"], "recipient")
            self.assertEqual(core.db.execute("SELECT count(*) FROM messages").fetchone()[0], 0)
