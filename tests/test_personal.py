"""个人备忘的本地解析和成员隔离。测试只使用内存中的虚构数据。"""

import sqlite3
import unittest

from xiaosong import knowledge, personal


class PersonalParseTests(unittest.TestCase):
    def test_personal_note_takes_precedence_over_price_and_location(self):
        for words, expected in (
            ("给我自己记一条，周末跟客户吃饭", "周末跟客户吃饭"),
            ("我明天得去修车，给我自己记一下", "我明天得去修车"),
            ("我周末跟客户吃饭，给自己记下来吧", "我周末跟客户吃饭"),
            ("拿铁每杯十八元，只给我记一条", "拿铁每杯十八元"),
            ("我的备忘，周三去修车", "周三去修车"),
            ("我的备忘周三去修车", "周三去修车"),
            ("小松，帮我给自己记一下，拿铁每杯十八元。", "拿铁每杯十八元"),
            ("帮我记个私人备忘，蓝色笔记本放在抽屉里了", "蓝色笔记本放在抽屉里了"),
            ("个人备忘录：钥匙放在鞋柜里", "钥匙放在鞋柜里"),
            ("记一条私密备忘，营业时间是早九晚六", "营业时间是早九晚六"),
            (
                "给自己记一条，周四 10:30 去 A区，别忘了带合同",
                "周四 10:30 去 A区，别忘了带合同",
            ),
            ("把备用钥匙放在二楼记到我的备忘录里", "备用钥匙放在二楼"),
            ("往我的备忘里记一下，周二别去客户那儿", "周二别去客户那儿"),
            ("请给自己记下，明天不要买牛奶", "明天不要买牛奶"),
        ):
            with self.subTest(words=words):
                self.assertEqual(personal.parse(words), {"action": "note", "text": expected})

    def test_recent_queries_never_write(self):
        for words in (
            "我最近有什么备忘",
            "我给自己记了什么",
            "我给自己记了些什么？",
            "我的备忘",
            "我自己的备忘录里有什么啊",
            "帮我看看我的私人备忘",
            "小松，查一下我的个人备忘录。",
            "读一下最近的个人备忘",
            "我的备忘录里写了什么",
            "我有哪些个人备忘",
            "我有备忘吗",
            "我自己记过什么备忘",
        ):
            with self.subTest(words=words):
                self.assertEqual(personal.parse(words), {"action": "notes", "item": ""})

    def test_queries_by_topic(self):
        for words, topic in (
            ("查我的备忘，客户", "客户"),
            ("我有关于修车的备忘吗", "修车"),
            ("我的备忘里有没有关于拿铁的内容", "拿铁"),
            ("查一下我关于客户的个人备忘", "客户"),
            ("我的备忘里有周三的记录吗", "周三"),
            ("查一下我的备忘，关于折扣的", "折扣"),
            ("小松，我最近有哪些关于修车的备忘", "修车"),
        ):
            with self.subTest(words=words):
                self.assertEqual(personal.parse(words), {"action": "notes", "item": topic})

    def test_unrelated_shared_commands_are_left_for_existing_interpreter(self):
        for words in (
            "记住笔记本放在桌子上了",
            "记住我的笔记本放在柜子里",
            "记住演示资料，已经打印好了",
            "查一下备忘演示资料",
            "我的笔记本放在哪了",
            "我的笔电呢",
            "给姐姐留言，周末吃饭",
            "我有留言吗",
            "我的待办有哪些",
            "拿铁每杯十八元",
            "今天的天气怎么样",
            "一分钟后提醒我喝水",
        ):
            with self.subTest(words=words):
                self.assertIsNone(personal.parse(words))

    def test_unclear_private_intent_never_falls_through_to_public_parser(self):
        for words in (
            "给自己记一条",
            "帮我记个私人备忘",
            "不要给自己记一条，拿铁十八元",
            "删除我的备忘",
            "我的备忘，周五开会吗？",
            "拿铁每杯十八元，别公开",
            "记住手机放在柜子里，仅自己可见",
            "我的备忘，修改成二十元",
            "给自己记一条，拿铁每杯十八元，然后公开拿铁的价格",
            "查一下小林的个人备忘",
            "查一下王敏的备忘",
            "查询我妈妈的备忘",
            "我的备忘，门禁密码是DEMO",
            "给自己记一条，验证码是123456",
        ):
            with self.subTest(words=words), self.assertRaises(ValueError):
                personal.parse(words)


class PersonalStorageTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript(
            """
            PRAGMA foreign_keys=ON;
            CREATE TABLE members(scene TEXT,member_id TEXT,active INTEGER,
                PRIMARY KEY(scene,member_id));
            INSERT INTO members VALUES ('home','lin',1),('home','an',1),
                ('home','former',0),('office','lin',1),('home','@guest',0);
            """
            + knowledge.SCHEMA
            + personal.SCHEMA
        )
        self.now = 1_800_000_000

    def save(self, body, actor="lin", scene="home"):
        return personal.save(self.db, scene, actor, body, self.now)

    def read(self, item="", actor="lin", scene="home"):
        return personal.read(self.db, scene, actor, item)

    def test_scene_and_author_bound_before_matching_topic(self):
        self.save("客户约在周一")
        self.save("客户约在周二", actor="an")
        self.save("客户约在周三", scene="office")
        self.assertIn("周一", self.read("客户"))
        self.assertNotIn("周二", self.read("客户"))
        self.assertNotIn("周三", self.read())
        self.assertIn("周二", self.read(actor="an"))
        self.assertIn("周三", self.read(scene="office"))
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM public_knowledge").fetchone()[0], 0
        )
        self.assertEqual(knowledge.catalog(self.db, "home", "fact"), [])
        self.assertEqual(knowledge.lookup(self.db, "home", "price", "客户"), {})

    def test_recent_three_and_literal_topic_matching_across_older_entries(self):
        self.assertIn("没有", self.read())
        self.save("Ａ BＣ 部门周末跟客户吃饭")
        for day in ("一", "二", "三", "四"):
            self.save("周" + day + "去修车")
        self.now -= 5
        self.save("周五去修车")
        recent = self.read()
        self.assertLess(recent.index("周四"), recent.index("周三"))
        self.assertLess(recent.index("周三"), recent.index("周二"))
        self.assertNotIn("周一", recent)
        self.assertNotIn("周五", recent)
        self.assertNotIn("客户", recent)
        self.assertIn("客户", self.read("abc"))
        self.assertNotIn("修车", self.read("客户"))
        self.assertNotIn("周一", self.read("修车"))
        self.assertNotIn("修车", self.read("周%"))
        self.assertNotIn("修车", self.read("周_"))
        self.assertNotIn("修车", self.read("' OR 1=1 --"))

    def test_id_and_transaction_are_owned_by_caller(self):
        first = self.save("周末跟客户吃饭")
        self.db.commit()
        self.db.row_factory = sqlite3.Row
        second = self.save("下周去修车")
        self.assertIsInstance(first, int)
        self.assertGreater(second, first)
        self.assertTrue(self.db.in_transaction)
        self.assertIn("修车", self.read())
        self.db.rollback()
        self.assertNotIn("修车", self.read())
        self.assertIn("客户", self.read())
        self.db.executescript(personal.SCHEMA)
        self.assertIn("客户", self.read())

    def test_membership_is_checked_again_even_if_previous_read_succeeded(self):
        self.save("快递在门口")
        self.assertIn("快递", self.read())
        self.db.execute("UPDATE members SET active=0 WHERE scene='home' AND member_id='lin'")
        before = self.db.total_changes
        for actor in ("lin", None, "", "@guest", "visitor", "former", 1, {}, "lin' OR 1=1 --"):
            with self.subTest(actor=actor):
                with self.assertRaises(ValueError):
                    self.save("新记录", actor=actor)
                with self.assertRaises(ValueError):
                    self.read(actor=actor)
        self.assertEqual(self.db.total_changes, before)
        self.assertNotIn("快递", self.read(scene="office"))

    def test_reject_sensitive_or_invalid_values_at_storage_boundary(self):
        before = self.db.total_changes
        for body in (
            "门锁密 码是Demo",
            "验证码是123456",
            "访客WiFi密码是DEMO",
            "令牌是demo",
            "password=example",
            "卡号是1234",
            "",
            "   ",
            "。！？",
            "内容\x00截断",
            "字" * 501,
            1,
            None,
        ):
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.save(body)
        for item in ("  ", "%", "验证码", "字" * 101, None, {}):
            with self.subTest(item=item), self.assertRaises(ValueError):
                self.read(item)
        for bad in (-1, float("nan"), float("inf"), None, False):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                personal.save(self.db, "home", "lin", "内容", bad)
        self.assertEqual(self.db.total_changes, before)
