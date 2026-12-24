from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from xiaosong.core import Core
from xiaosong.items import ItemMatcher, sounds
from xiaosong.settings import load


class MatchTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        cfg = load()
        cfg["data_dir"] = folder.name
        self.core = Core(cfg)
        self.addCleanup(self.core.close)
        self.counter = 0

    def put(self, item, where, **kwargs):
        self.counter += 1
        return self.core.execute(
            str(self.counter),
            "lin",
            dict(action="remember", item=item, text=where, **kwargs),
            1800000000,
            verified_speaker="lin",
        )

    def find(self, item, **kwargs):
        return self.core.execute(
            "ask", None, dict(action="recall", item=item, **kwargs), 1800000000
        )

    def test_alias_round_trip_same_second(self):
        self.put("笔记本", "在书桌")
        self.put("手提电脑", "在沙发")
        for query in ["那台笔电", "笔记本电脑", "电脑", "Ｌａｐｔｏｐ", "本子", "笔计本"]:
            with self.subTest(query):
                result = self.find(query)
                self.assertIn("沙发", result["text"])
                self.assertNotIn("书桌", str(result))
        self.assertEqual(
            self.core.db.execute("SELECT count(distinct item_key) FROM memos").fetchone()[0], 1
        )

    def test_model_hint_cannot_overwrite(self):
        self.put("保温壶", "在前台")
        self.assertIn("前台", self.find("暖水瓶", synonyms=["保温壶"])["text"])
        demand = self.put("暖水瓶", "在办公室", synonyms=["保温壶"])
        self.assertEqual(demand["choices"], ["保温壶"])
        self.assertIn("前台", self.find("保温壶")["text"])
        self.assertEqual(self.core.db.execute("SELECT count(*) FROM events").fetchone()[0], 1)

    def test_visitor_cannot_update_with_alias_hint_or_new_item_override(self):
        self.assertTrue(self.put("笔记本", "在书桌")["ok"])
        before = self.core.db.total_changes
        for extra in ({}, {"synonyms": ["笔记本"]}, {"new_item": True}):
            with self.subTest(extra=extra):
                intent = dict(action="remember", item="手提电脑", text="在门口", **extra)
                result = self.core.execute("visitor", None, intent, 1800000000)
                self.assertFalse(result["ok"])
                self.assertNotIn("choices", result)
                self.assertEqual(self.core.db.total_changes, before)
                self.assertIn("书桌", self.find("笔电")["text"])

    def test_wrong_kind_and_accessory(self):
        self.put("手机壳", "在袋里")
        self.put("雨伞", "在后门")
        for ask in ("手机", "笔记本"):
            self.assertIn("没记", self.find(ask, synonyms=["手机壳", "雨伞"])["text"])
        self.put("手机", "在床头")
        self.assertIn("床头", self.find("手机")["text"])
        self.assertIn("袋里", self.find("手机壳")["text"])

    def test_descriptors_and_codes(self):
        self.put("红色的笔记本电脑", "在二楼")
        self.put("蓝色笔电", "在三楼")
        self.assertIn("二楼", self.find("红笔记本")["text"])
        self.assertIn("三楼", self.find("蓝色笔记本")["text"])
        self.assertEqual(len(self.find("电脑")["choices"]), 2)
        self.put("A12文件夹", "在抽屉")
        self.put("A13文件夹", "在背包")
        self.assertIn("抽屉", self.find("a12文件夹")["text"])
        self.assertIn("背包", self.find("A13文件夹")["text"])

    def test_old_keys_still_match_and_original_is_unchanged(self):
        self.put("会议用的笔记本", "在桌边")
        with self.core.db:
            self.core.db.execute("UPDATE memos SET item_key='会议用的笔记本'")
        self.assertIn("桌边", self.find("会议电脑")["text"])
        self.put("会议笔电", "在包里")
        self.assertIn("包里", self.find("会议电脑")["text"])
        self.assertEqual(
            self.core.db.execute("SELECT item_key FROM memos WHERE id=1").fetchone()[0],
            "会议用的笔记本",
        )

    def test_pinyin_fallback(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "sounds"
            path.write_text("架 j ia 4 4\n价 j ia 4 4\n", encoding="utf8")
            with patch("xiaosong.items.sounds", return_value=sounds(path)):
                matcher = ItemMatcher({})
                self.assertEqual(matcher.find("三脚价", ["三脚架"]), (["三脚架"], False))
            self.assertEqual(sounds(path.with_name("absent")), {})
