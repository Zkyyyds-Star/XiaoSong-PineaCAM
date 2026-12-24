"""一句口语贯通分类、核验、分库和回答。使用临时库，绝不调用真实身份服务。"""

from unittest import TestCase
from unittest.mock import Mock

from tests import test_runtime as fakes
from xiaosong.intent import Unclear


class MemoryTests(TestCase):
    def setUp(self):
        self.h = fakes.RuntimeTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.h.frames(count=0)
        self.device = self.h.device
        self.device.client.replies = True
        self.session = self.device.dialog
        self.session.primary_intent = True
        self.core = self.device.core

    def ask(self, text, person=None, model=None, *, finish=True):
        self.turn = self.session.begin(self.core.actor, self.h.now)
        extract = Mock(return_value=model) if model is not None else None
        self.intent = self.session.interpret(self.turn, text, extract)
        if extract:
            self.assertEqual(extract.call_count, 1)
            extract.assert_called_once_with(text)
        answer = self.session.submit_verified(
            self.turn, self.intent, self.h.now, person, self.device.count
        )
        if finish and answer.get("delivery_id"):
            self.core.finish(answer["delivery_id"], True, self.h.now)
        return answer

    def count(self, table):
        return self.core.db.execute("select count(*) from " + table).fetchone()[0]

    def test_simple_inbox_needs_identity_but_no_second_classification(self):
        extract = Mock(side_effect=AssertionError("不应再次联网分类"))
        for text in (
            "我有留言吗",
            "小松，帮我看看有没有人给我留言？",
            "帮我看看谁给我留言了",
            "我有新的留言吗",
        ):
            turn = self.session.begin(None, self.h.now)
            intent = self.session.interpret(turn, text, extract)
            self.assertEqual(intent, {"action": "inbox"})
            res = self.session.submit_verified(turn, intent, self.h.now, speaker=None, count=0)
            self.assertFalse(res["ok"])
            self.assertNotIn("delivery_id", res)
        extract.assert_not_called()
        write = self.session.interpret(
            self.session.begin(None, self.h.now), "给姐姐留言，我有留言吗"
        )
        self.assertEqual(write["action"], "message")

    def test_unseen_family_topic_from_model_keeps_speech_and_queries_by_meaning(self):
        script = "那个空气净化器的滤芯，咱家固定三个月换一次"
        model = dict(
            action="publish",
            kind="fact",
            item="空气净化器滤芯更换周期",
            text="每年换一次",
            author="min",
        )
        self.assertTrue(self.ask(script, "lin", model)["ok"])
        self.assertEqual(self.count("public.public_knowledge"), 1)
        self.assertEqual(self.count("items.memos"), 0)
        self.assertEqual(self.count("main.personal_notes"), 0)
        result = self.ask(
            "我们家多久要换一次滤芯",
            model=dict(action="lookup", kind="fact", item="滤芯更换周期"),
        )
        self.assertIn("三个月", result["text"])
        self.assertNotIn("每年", result["text"])
        self.assertEqual(
            self.core.db.execute("select author from public.public_knowledge").fetchone()[0],
            "lin",
        )
        self.assertFalse(self.ask("咱家滤芯每月换一次", model=model)["ok"])

    def test_ordinary_facts_queried_in_different_words(self):
        for said, query, value in [
            ("咱们家一般晚上七点开饭，记住了啊", "我们家几点吃饭", "七点"),
            ("我们家的垃圾每周三晚上八点来收", "家里垃圾什么时候收呀", "每周三"),
            ("客人停车的话，前两个小时免费，之后每小时五元", "停车怎么收费", "前两个小时免费"),
            ("我们店每天早上九点开门晚上六点打烊", "你们几点开门", "早上九点"),
            ("我们家物业电话是86660000", "怎么联系物业", "86660000"),
            ("以后的快递都放门口的柜子里就好", "家里快递一般都放哪", "门口"),
        ]:
            with self.subTest(said=said):
                self.assertTrue(self.ask(said, "lin")["ok"])
                self.assertEqual(self.intent["kind"], "fact")
                self.assertIn(value, self.ask(query)["text"])
        self.assertEqual(self.count("public.public_knowledge"), 6)
        self.ask("咱们家以后晚上八点吃饭", "lin")
        a = self.ask("我们家几点吃饭")
        self.assertNotIn("七点", a["text"])
        self.assertIn("八点", a["text"])
        self.assertEqual(self.count("public.public_knowledge"), 6)

    def test_location_and_private_note_with_identical_subjects(self):
        self.ask(
            "车钥匙我顺手搁玄关抽屉了",
            "lin",
            dict(action="remember", item="车钥匙", text="玄关抽屉"),
        )
        self.assertIn("玄关", self.ask("车钥匙在哪儿")["text"])
        self.ask("车钥匙我又挪到鞋柜上了", "min")
        self.ask("给自己记一条，车钥匙放在蓝色盒子里", "lin")
        a = self.ask("车钥匙在哪")
        self.assertIn("鞋柜", a["text"])
        self.assertNotIn("蓝色", a["text"])
        self.assertNotIn("玄关", a["text"])
        self.assertEqual(self.count("items.memos"), 2)
        self.assertEqual(self.count("main.personal_notes"), 1)
        self.assertIn("蓝色", self.ask("我的备忘", "lin")["text"])
        self.assertNotIn("蓝色", self.ask("我的备忘", "min")["text"])

    def test_asr_notes_and_spoken_relocation_with_fillers(self):
        self.ask("我刚把钥匙放在玄关的抽屉里了。", "lin")
        self.ask(
            "我刚刚又把钥匙挪到鞋柜上了",
            "lin",
            dict(action="remember", item="钥匙", text="鞋柜上"),
        )
        self.assertEqual(self.intent["item"], "钥匙")
        self.assertIn("鞋柜", self.ask("钥匙搁哪了")["text"])
        self.ask("给我自己寄一条，周末去修车。", "lin")
        self.assertEqual(self.intent["action"], "note")
        self.assertIn("周末去修车", self.ask("我有什么个人备忘？", "lin")["text"])

    def test_new_question_during_clarification_cannot_confirm_previous_draft(self):
        self.ask("大杯拿铁一杯二十元", "lin")
        self.ask("小杯拿铁一杯十五元", "lin")
        self.assertEqual(self.ask("拿铁多少钱")["clarify"], "item")
        self.assertFalse(self.ask("给自己记一条，明天去修车")["ok"])
        self.assertIsNone(self.session.pending)
        self.assertEqual(self.count("events"), 2)
        self.assertEqual(self.ask("更新一下拿铁价格", "lin")["clarify"], "price_value")
        self.assertIn("十五元", self.ask("小杯拿铁多少钱")["text"])
        self.assertEqual(self.count("events"), 2)

    def test_private_ack_contains_no_details_and_authorization_rechecked(self):
        a = self.ask("明天得去接猫，给我自己记一下", "lin")
        self.assertTrue(a["ok"])
        self.assertNotIn("接猫", self.device.request_for(a, self.intent, self.turn).facts())
        self.assertFalse(self.ask("我的个人备忘")["ok"])
        self.assertFalse(self.ask("给我自己记一条，周末去修车")["ok"])
        self.assertNotIn("明天得去接猫", self.ask("查一下备忘，接猫")["text"])
        self.assertNotIn("接猫", self.ask("公开资料有哪些")["text"])
        self.assertNotIn("接猫", self.ask("我的个人备忘", "min")["text"])
        res = self.ask("我最近有什么备忘", "lin", finish=False)
        self.assertIn("接猫", res["text"])
        self.assertTrue(self.device.allowed(res))
        self.h.frames(count=2)
        self.assertFalse(self.device.allowed(res))
        self.h.frames(count=0)
        self.assertFalse(self.device.allowed(res))
        self.h.frames("lin")
        self.assertIn("接猫", self.ask("我的个人备忘")["text"])
        self.assertFalse(self.ask("我的个人备忘", "min")["ok"])

    def test_original_amount_not_model_amount_and_never_personal_expense(self):
        model = dict(action="publish", kind="price", item="拿铁", text="三十块", unit="瓶")
        self.ask("店里那款拿铁，咱们现在一杯就卖十八块啊，给我记着", "lin", model)
        self.assertIn("36元", self.ask("那两杯呢")["text"])
        for word in (
            "我今天买拿铁花了十八块",
            "拿铁应该一杯二十八块",
            "拿铁先别记，一杯二十块",
            "如果拿铁一杯二十八块",
            "听说拿铁每杯五块",
            "拿铁一杯二十块，美式一杯十块",
        ):
            with self.subTest(word=word):
                with self.assertRaises(Unclear):
                    self.ask(word, "lin", model)
        self.assertEqual(self.count("events"), 1)
        self.assertIn("36元", self.ask("两杯拿铁多少钱", model=model)["text"])

    def test_directed_body_does_not_become_a_public_record(self):
        model = dict(action="publish", kind="price", item="拿铁", text="十五元")
        self.ask("给姐姐留言，拿铁一杯十五元", "lin", model)
        self.ask("下次出门提醒我拿车钥匙", "lin", model)
        self.ask("给我自己记一条，拿铁一杯十八元", "lin")
        self.assertEqual(self.count("messages"), 1)
        self.assertEqual(self.count("reminders"), 1)
        self.assertEqual(self.count("personal_notes"), 1)
        self.assertEqual(self.count("memos") + self.count("public_knowledge"), 0)
        self.assertFalse(self.ask("拿铁多少钱")["ok"])

    def test_incomplete_price_only_needs_new_value_but_new_member_cannot_fill(self):
        self.assertFalse(self.ask("更新一下拿铁的价格")["ok"])
        self.assertIsNone(self.session.pending)
        self.assertEqual(self.ask("更新一下拿铁的价格", "lin")["clarify"], "price_value")
        self.assertFalse(self.ask("十八块一杯", "min")["ok"])
        self.assertEqual(self.count("events"), 0)
        self.ask("更新一下拿铁的价格", "lin")
        self.assertTrue(self.ask("十八块一杯", "lin")["ok"])
        self.assertIn("36元", self.ask("两杯拿铁多少钱")["text"])
        self.assertEqual(self.count("events"), 1)

    def test_own_plan_does_not_require_a_command(self):
        self.ask("我明天有个会，下午两点出发", "lin")
        self.assertEqual(self.intent["action"], "note")
        self.assertIn("两点", self.ask("我最近记了什么", "lin")["text"])
        self.assertEqual(self.count("memos") + self.count("public_knowledge"), 0)
        with self.assertRaises(Unclear):
            self.ask(
                "我的电话是86660000", "lin", dict(action="publish", kind="fact", item="电话")
            )

    def test_natural_public_answer_and_no_fake_order(self):
        self.ask("我们家每天晚上七点吃饭", "lin")
        a = self.ask("家里一般几点开饭")
        req = self.device.request_for(a, self.intent, self.turn)
        self.assertTrue(req.accepts("家里晚上七点开饭哦。"))
        self.assertFalse(req.accepts("家里晚上八点开饭哦。"))
        self.ask("拿铁一杯十八块", "lin")
        a = self.ask("两杯拿铁多少钱")
        req = self.device.request_for(a, self.intent, self.turn)
        self.assertTrue(req.accepts("拿铁一杯十八块，2杯一共36元。"))
        self.assertFalse(req.accepts("拿铁一杯十八块，您要了2杯，一共36元。"))

    def test_ai_never_has_authority_to_select_user_or_password(self):
        for answer in (
            dict(action="publish", kind="wifi", item="访客WiFi密码", text="x"),
            dict(action="publish", kind="fact", item="虚构规则", text="网上查到的东西"),
            dict(action="notes", actor="lin"),
            dict(action="publish", kind="price", item="咖啡", text="一杯十五元"),
        ):
            with self.assertRaises(Unclear):
                self.ask("你好小松", "lin", answer)
        self.assertEqual(self.count("events"), 0)
