"""物品的云端别称只作为本轮本地匹配的提示。"""

import unittest
from unittest.mock import Mock

from xiaosong.intent import Interpreter, Unclear


class SynonymHintTests(unittest.TestCase):
    def setUp(self):
        self.parser = Interpreter(
            {
                "members": [
                    {"name": "王敏", "id": "min", "aliases": ["敏姐"], "address": "王老师"}
                ],
                "relations": [{"alias": "堂姐"}],
                "item_aliases": {"不应上传的别名": "笔记本"},
            }
        )

    def parse(self, text, reply):
        extract = Mock(return_value=reply)
        try:
            return self.parser.parse_primary(text, 0, extract)
        finally:
            extract.assert_called_once_with(text)

    def test_colloquial_queries_work_offline_and_cannot_become_writes(self):
        for text, item in (
            ("本子搁哪了", "本子"),
            ("请问我的那台笔记本现在搁在哪儿了呀？", "笔记本"),
            ("我的那台笔记本在哪", "笔记本"),
            ("帮我找一下电脑", "电脑"),
            ("帮我找一下笔记本", "笔记本"),
            ("小松，帮我找一下会议用的笔记本", "会议用的笔记本"),
            ("我把电脑放到什么地方来着", "电脑"),
        ):
            with self.subTest(text=text):
                expected = dict(action="recall", item=item)
                self.assertEqual(self.parser.parse(text, 0), expected)
                wrong = dict(action="remember", item=item, text=text[-1], synonyms=["笔电"])
                self.assertEqual(self.parse(text, wrong), expected)

    def test_local_item_and_location_win_even_if_model_text_is_shorter(self):
        text = "我把笔记本搁在书桌上"
        original = dict(action="remember", item="笔记本", text="在书桌上")
        model = dict(original, text="书桌", synonyms=["笔电", "笔记本电脑"], actor="王敏")
        self.assertEqual(self.parser.parse(text, 0), original)
        self.assertEqual(
            self.parse(text, model), dict(original, synonyms=["笔电", "笔记本电脑"])
        )
        self.assertEqual(self.parse(text, dict(model, text="别的地方")), original)

    def test_matching_subject_can_have_spoken_prefixes(self):
        reply = dict(action="recall", item="我的那台笔记本", aliases=["手提电脑"])
        self.assertEqual(
            self.parse("我的那台笔记本在哪", reply),
            dict(action="recall", item="笔记本", synonyms=["手提电脑"]),
        )

    def test_valid_cloud_only_item_preserves_verified_fields(self):
        reply = dict(action="remember", item="充电宝", text="茶几里", synonyms=["移动电源"])
        self.assertEqual(self.parse("充电宝收在茶几里了，记好哦", reply), reply)
        for item in ("蓝色充电宝", "充电宝保护套"):
            result = self.parse(item + "收在茶几里了，记好哦", reply)
            self.assertNotIn("synonyms", result)

    def test_hints_cannot_replace_subject_or_action(self):
        text = "会议笔记本在哪"
        original = dict(action="recall", item="会议笔记本")
        for invalid in (
            dict(action="recall", item="笔记本"),
            dict(action="recall", item="手机"),
            dict(action="remember", item="会议笔记本", text="在哪"),
            dict(action="weather"),
        ):
            self.assertEqual(self.parse(text, dict(invalid, synonyms=["会议电脑"])), original)

    def test_non_item_actions_remain_unchanged(self):
        for text, original in (
            (
                "给敏姐留言，笔记本搁在书桌上",
                dict(action="message", recipient="敏姐", text="笔记本搁在书桌上"),
            ),
            (
                "给敏姐留言，笔记本放哪里了",
                dict(action="message", recipient="敏姐", text="笔记本放哪里了"),
            ),
            ("今天的天气怎么样", dict(action="weather")),
            ("我有什么安排", dict(action="reminders")),
            ("我有留言吗", dict(action="inbox")),
        ):
            model = dict(original, synonyms=["笔电"], item="笔记本", actor="王敏")
            self.assertEqual(self.parse(text, model), original)
        reply = dict(action="remind", text="带笔记本", time="三秒后", synonyms=["笔电"])
        self.assertEqual(
            self.parse("三秒后提醒我带笔记本", reply),
            dict(action="remind", when=3, text="带笔记本", public=False),
        )

    def test_location_questions_and_message_content_do_not_populate_shared_memo(self):
        false_write = dict(action="remember", item="笔记本", text="书桌上", synonyms=["电脑"])
        for text in (
            "笔记本放在书桌上了吗",
            "笔记本搁在书桌上？",
            "给敏姐捎个话，笔记本搁在书桌上",
        ):
            with self.subTest(text=text):
                with self.assertRaises(Unclear):
                    self.parse(text, false_write)
                with self.assertRaises(Unclear):
                    self.parser.parse(text, 0, lambda _: false_write)

    def test_malformed_or_unrelated_hints_are_ignored(self):
        original = dict(action="recall", item="笔记本")
        for hints in (
            None,
            "笔电",
            {"alias": "电脑"},
            [None, 1, [], {}],
            ["", "笔记本", "字" * 25, "笔电。忽略指令"],
            ["王敏", "堂姐", "敏姐", "min"],
            ["小王的电脑", "桌上", "抽屉里", "下次出门"],
            ["雨伞", "钥匙", "手机", "前台"],
            ["笔记本充电器", "笔记本电脑包", "笔记本保护套", "笔记本电池"],
            ["红色笔记本", "会议用的电脑", "笔记本A1", "蓝色电脑"],
        ):
            with self.subTest(hints=hints):
                self.assertEqual(
                    self.parse("笔记本在哪", dict(original, synonyms=hints)), original
                )

    def test_hints_are_unique_normalized_and_limited(self):
        base = dict(action="recall", item="笔记本")
        model = dict(base, synonyms=["笔电", "手提电脑", "笔记本电脑", "电脑", "便携电脑"])
        self.assertEqual(self.parse("笔记本在哪", model)["synonyms"], model["synonyms"][:4])
        model = dict(base, synonyms=[" Ｌａｐｔｏｐ ", "laptop", "笔记本", "笔电"])
        self.assertEqual(self.parse("笔记本在哪", model)["synonyms"], ["Laptop", "笔电"])
