"""本地口语解析。测试口令为虚构字串，不访问麦克风或网络。"""

import unittest

from xiaosong.info_intent import (
    WIFI_ITEM,
    is_wifi_request,
    normalize_password,
    parse_info,
    price_quantity,
    valid_price,
)


class InfoIntentTests(unittest.TestCase):
    def assert_lookup(self, text, kind, item, last=None):
        self.assertEqual(parse_info(text, last), dict(action="lookup", kind=kind, item=item))

    def assert_publish(self, text, kind, item, value):
        self.assertEqual(
            parse_info(text), dict(action="publish", kind=kind, item=item, text=value)
        )

    def assert_no_write(self, text, last=None):
        try:
            result = parse_info(text, last)
        except ValueError:
            return
        self.assertTrue(result is None or result["action"] == "lookup")

    def test_wifi_queries_and_transcriptions(self):
        self.assertEqual(WIFI_ITEM, "访客WiFi密码")
        for text in (
            "小松，请问这里的 Wi-Fi 密码是多少？",
            "无线网的密码是什么",
            "歪发密码",
            "WiFi怎么连",
            "W I F I 密码",
            "访客 WiFi 口令",
            "上网密码是多少",
            "无线密码",
            "你们的无线网络密码是什么",
            "查询公开资料，访客WiFi密码",
            "WiFi密码改成什么了",
        ):
            with self.subTest(text=text):
                self.assertTrue(is_wifi_request(text))
                self.assert_lookup(text, "wifi", WIFI_ITEM)
        self.assertFalse(is_wifi_request("无线耳机在哪"))

    def test_wifi_setup_and_password_preservation(self):
        self.assert_publish("设置访客WiFi密码", "wifi", WIFI_ITEM, "")
        self.assert_publish("小松，帮我更新一下访客无线网密码。", "wifi", WIFI_ITEM, "")
        self.assert_publish("无线网密码是幺二三四五六七八。", "wifi", WIFI_ITEM, "12345678")
        self.assert_publish("把访客WiFi密码改成Az.3@!*+!", "wifi", WIFI_ITEM, "Az.3@!*+!")
        self.assert_publish("设置WiFi密码为aB!@.?#;:", "wifi", WIFI_ITEM, "aB!@.?#;:")
        for value in ("aZ_3/+?@!", "00987123", "Aa B!?a.", "q-WiFi!#、", "a1Bb#字"):
            with self.subTest(value=value):
                self.assertEqual(normalize_password(value), value)
        self.assertEqual(normalize_password("零幺二，三 四五六七八九。"), "0123456789")
        self.assertEqual(normalize_password("“1234。 ”"), "1234。 ")
        for value in (None, "", "  ", "取消", "a\nb"):
            self.assertEqual(normalize_password(value), "")

    def test_unclear_wireless_request_never_echoes_a_value_in_errors(self):
        for text in (
            "不要修改访客WiFi密码为",
            "别发布无线网密码",
            "删除WiFi密码",
            "Wifi密码不是",
        ):
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as error:
                    parse_info(text + "Fake-Value!")
                self.assertNotIn("Fake-Value!", str(error.exception))
        for text in (
            "WiFi密码是Demo-Value吗",
            "请问WiFi密码是Demo-Value？",
            "wifi密码是不是123",
        ):
            self.assert_no_write(text)

    def test_price_utterances_preserve_units_and_currency(self):
        for text, item, price in (
            ("记住拿铁每杯18元", "拿铁", "每杯18元"),
            ("一瓶矿泉水三块", "矿泉水", "一瓶三块"),
            ("帮我把拿铁的价格改为每杯19元", "拿铁", "每杯19元"),
            ("矿泉水改成2元一瓶", "矿泉水", "2元一瓶"),
            ("矿泉水一瓶一块", "矿泉水", "一瓶一块"),
            ("拿铁18元/杯", "拿铁", "18元/杯"),
            ("午餐套餐每份28.50元", "午餐套餐", "每份28.50元"),
            ("一杯美式十一块五毛", "美式", "一杯十一块五毛"),
            ("设置大杯拿铁的价格为25元", "大杯拿铁", "25元"),
            ("小瓶汽水每瓶三块钱", "小瓶汽水", "每瓶三块钱"),
            ("500毫升矿泉水每瓶2元", "500毫升矿泉水", "每瓶2元"),
            ("添加一条公开信息，浓缩咖啡每杯3美元", "浓缩咖啡", "每杯3美元"),
        ):
            with self.subTest(text=text):
                self.assert_publish(text, "price", item, price)
                self.assertTrue(valid_price(price))
        for bad in (
            None,
            "",
            "18",
            "每杯",
            "元",
            "三元到四元",
            "3元，另送一杯",
            "每瓶2元一杯",
            "-9元",
            "18.123元",
            "每瓶-1元",
            "一杯2元\n",
        ):
            with self.subTest(value=bad):
                self.assertFalse(valid_price(bad))

    def test_offline_spoken_prices(self):
        for text, item, price in (
            ("拿铁，每杯十八元", "拿铁", "每杯十八元"),
            ("咱们家的拿铁，一杯就卖十八块钱", "拿铁", "一杯十八块钱"),
            ("拿铁，十八一杯", "拿铁", "十八元一杯"),
            ("矿泉水，一瓶三块", "矿泉水", "一瓶三块"),
            ("添加商品价格，拿铁每杯十八元", "拿铁", "每杯十八元"),
            ("小松，添加商品价格：冰美式，每杯，16.5元。", "冰美式", "每杯16.5元"),
            ("我们店里的拿铁，呃，一杯，只要，十八块钱。", "拿铁", "一杯十八块钱"),
            ("矿泉水，那个，每瓶就卖，三块", "矿泉水", "每瓶三块"),
            ("咱们店的冰拿铁呀，每杯是19.5元", "冰拿铁", "每杯19.5元"),
            ("小杯美式，18.5一杯", "小杯美式", "18.5元一杯"),
            ("大杯拿铁，二十，一杯", "大杯拿铁", "二十元一杯"),
            ("记住，矿泉水，三块钱，一瓶", "矿泉水", "三块钱一瓶"),
            ("拿铁，就，卖，18块钱", "拿铁", "18块钱"),
        ):
            with self.subTest(text=text):
                self.assert_publish(text, "price", item, price)
                self.assertTrue(valid_price(price))

    def test_pauses_and_shorthand_do_not_turn_questions_into_writes(self):
        for text in (
            "咱们家的拿铁，一杯多少钱？",
            "拿铁，十八一杯吗",
            "拿铁，每杯十八元，对吗",
            "拿铁，十八一杯？",
            "请问，拿铁，每杯十八元",
            "拿铁，十一杯多少钱",
        ):
            with self.subTest(text=text):
                self.assert_lookup(text, "price", "拿铁")
        self.assertEqual(price_quantity("拿铁，十一杯多少钱"), (11, "杯"))
        self.assertIsNone(price_quantity("拿铁，十八一杯吗"))
        for text in (
            "拿铁十一杯",
            "拿铁二十一杯",
            "拿铁不卖十八一杯",
            "拿铁别卖十八块钱",
            "拿铁，每杯不是十八元",
            "拿铁每杯，十八元还是二十元",
            "拿铁十八一杯，美式十五一杯",
            "添加商品价格，拿铁每杯十八元，矿泉水一瓶三块",
            "拿铁，一杯18或20元",
            "拿铁，十八，二十元",
            "拿铁，每杯十八元，改成二十元",
            "我记得拿铁每杯18元",
            "听说拿铁每杯18元",
            "拿铁大概是18元",
            "给姐姐留言，咱们家的拿铁，一杯就卖十八块钱",
        ):
            with self.subTest(text=text):
                self.assert_no_write(text, "美式")

    def test_price_questions_and_quantities(self):
        self.assertIsNone(price_quantity("拿铁十八块吗"))
        self.assertEqual(price_quantity("三块蛋糕多少钱"), (3, "块"))
        for text, item, quantity in (
            ("矿泉水一瓶多少钱", "矿泉水", (1, "瓶")),
            ("请问矿泉水多少钱一瓶", "矿泉水", (1, "瓶")),
            ("咖啡价格", "咖啡", None),
            ("拿铁多少钱", "拿铁", None),
            ("一杯美式价格是多少", "美式", (1, "杯")),
            ("两个面包一共多少钱", "面包", (2, "个")),
            ("两杯拿铁多少钱", "拿铁", (2, "杯")),
            ("我要三杯大杯拿铁多少钱", "大杯拿铁", (3, "杯")),
            ("矿泉水12瓶合计多少钱", "矿泉水", (12, "瓶")),
            ("三瓶500毫升矿泉水要多少钱", "500毫升矿泉水", (3, "瓶")),
            ("二十三杯美式一共多少钱", "美式", (23, "杯")),
            ("小杯咖啡怎么卖", "小杯咖啡", None),
            ("一杯美式几块钱", "美式", (1, "杯")),
        ):
            with self.subTest(text=text):
                self.assert_lookup(text, "price", item)
                self.assertEqual(price_quantity(text), quantity)
        for text in ("一百杯拿铁多少钱", "两杯美式三杯拿铁多少钱", "0瓶水多少钱"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                price_quantity(text)

    def test_followups_allow_short_queries_but_not_implicit_price_changes(self):
        self.assertIsNone(parse_info("那美式呢"))
        self.assert_lookup("那美式呢", "price", "美式", "拿铁")
        self.assert_lookup("那价格呢", "price", "拿铁", "拿铁")
        self.assert_lookup("那两杯呢", "price", "拿铁", "拿铁")
        self.assert_lookup("那前台电话呢", "fact", "前台电话", "拿铁")
        for text in (
            "那就改成18元",
            "改成十八块",
            "就18元",
            "改成18元一杯",
            "把它改成21元",
            "拿铁的价格改成多少",
            "更新一下，20元",
        ):
            with self.subTest(text=text):
                self.assert_no_write(text, "拿铁")

    def test_fact_query_and_update(self):
        self.assert_publish(
            "添加一条公开信息，营业时间是早九点到晚六点", "fact", "营业时间", "早九点到晚六点"
        )
        self.assert_publish(
            "新增公开资料，取件规则是凭取件码到前台领取",
            "fact",
            "取件规则",
            "凭取件码到前台领取",
        )
        self.assert_publish(
            "把营业时间改成上午8:30到下午6:00", "fact", "营业时间", "上午8:30到下午6:00"
        )
        self.assert_publish("设置前台电话为029-55550000", "fact", "前台电话", "029-55550000")
        for text in (
            "营业时间是什么",
            "营业时间是几点到几点",
            "几点开门",
            "你们什么时候打烊",
            "营业到几点",
            "关门时间",
        ):
            with self.subTest(text=text):
                self.assert_lookup(text, "fact", "营业时间")
        self.assert_lookup("查询公开资料，取件规则", "fact", "取件规则")
        self.assert_lookup("查询取件规则", "fact", "取件规则")
        self.assert_lookup("前台电话是多少", "fact", "前台电话")

    def test_catalog(self):
        for text in ("有什么商品", "价目表", "有哪些商品", "可以查什么价格", "查询商品列表"):
            self.assert_lookup(text, "price", "")
        for text in (
            "你有什么公开资料",
            "查询公开信息",
            "有哪些公开资料",
            "公开资料有哪些",
            "公开资料都有什么呢",
        ):
            self.assert_lookup(text, "fact", "")

    def test_questions_negations_and_multi_step_writes(self):
        for text in (
            "不要把矿泉水改成4元",
            "拿铁不是十八块钱",
            "拿铁18元吗",
            "请问拿铁18元",
            "记住两杯拿铁18元",
            "拿铁-5元",
            "拿铁1.235元",
            "营业时间是上午9点吗",
            "前台电话是不是123",
            "不要设置营业时间为早上八点",
            "拿铁18元，美式20元",
            "先把拿铁改为19元，再把美式改成12元",
            "拿铁每杯18元一瓶",
            "添加公开信息，营业时间是什么",
        ):
            with self.subTest(text=text):
                self.assert_no_write(text)

    def test_unrelated_intents_stay_with_the_existing_interpreter(self):
        for text in (
            "提醒我明天买水",
            "五分钟后喊我喝水",
            "我要出门了",
            "给姐姐留言，拿铁一杯18元",
            "跟小林说拿铁18元",
            "记住我的笔记本放在桌子上了",
            "查询我的留言",
            "查询今天提醒",
            "查询明天的天气",
            "查询室外温度",
            "查询风速",
            "查询今天穿什么",
            "现在几度",
            "查询笔记本的位置",
            "矿泉水在哪",
            "笔记本呢",
            "查询充电宝在哪儿",
            "记住我买了一杯咖啡18元",
            "记住，演示资料打印好了",
            "我有留言吗",
        ):
            with self.subTest(text=text):
                self.assertIsNone(parse_info(text, "拿铁"))
