"""天气查询在板端核对日期和地点，不借用云端猜测的城市和天气。"""

import unittest

from xiaosong.intent import Interpreter, Unclear, weather_query


class WeatherIntentTests(unittest.TestCase):
    def setUp(self):
        self.parser = Interpreter({"members": [{"name": "小林", "aliases": ["弟弟"]}]})

    def test_local_and_online_use_same_scope_and_ignore_model_metadata(self):
        for text, period, focus in (
            ("小松，天气怎么样？", "now", "general"),
            ("你好小松，今天气温多少？", "today", "temp"),
            ("小松，你能不能告诉我现在室外多少度", "now", "temp"),
            ("现在几度？", "now", "temp"),
            ("今天西安现在多少度？", "now", "temp"),
            ("告诉我，西安市的体感温度是多少", "now", "temp"),
            ("室外冷不冷", "now", "temp"),
            ("这会儿外面热吗", "now", "temp"),
            ("西安气温呢", "now", "temp"),
            ("请问今天的天气呢", "today", "general"),
            ("明天最高温和最低温分别是多少", "tomorrow", "temp"),
            ("今天温差大吗", "today", "temp"),
            ("明天早上穿什么好", "tomorrow", "outfit"),
            ("今天的天气适合穿短袖吗", "today", "outfit"),
            ("今天出门有什么穿衣建议吗", "today", "outfit"),
            ("出门需不需要多穿点", "now", "outfit"),
            ("给我一点穿衣建议", "now", "outfit"),
            ("现在要不要带件外套", "now", "outfit"),
            ("出门要不要带一把雨伞", "hours", "rain"),
            ("下雨吗", "hours", "rain"),
            ("现在下雨了吗", "now", "rain"),
            ("今天会不会下雨", "today", "rain"),
            ("明天会不会下雪", "tomorrow", "snow"),
            ("接下来三个小时风大吗", "hours", "wind"),
            ("今天下午刮不刮风", "today", "wind"),
            ("西安现在风速是多少", "now", "wind"),
            ("西安市明天出行需要带伞吗", "tomorrow", "rain"),
            ("西安市今天出门的时候需要带伞吗", "today", "rain"),
            ("我准备出门，需要带伞吗", "hours", "rain"),
            ("你觉得今天怎么穿比较好", "today", "outfit"),
            ("小松，帮我查一下西安明天的天气", "tomorrow", "general"),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.parser.parse(text, 0), {"action": "weather"})
                for model in ({"action": "weather", "city": "贵州", "period": "today"}, {}):
                    self.assertEqual(
                        self.parser.parse_primary(text, 0, lambda _: model),
                        {"action": "weather"},
                    )
                self.assertEqual(
                    weather_query(text, "西安市"), dict(period=period, focus=focus)
                )

    def test_unavailable_dates_and_places_never_substitute_local_current_weather(self):
        for text in (
            "后天会下雨吗",
            "昨天几度",
            "明天下午三点几度",
            "周末冷不冷",
            "下周天气怎么样",
            "明天和今天天气如何",
            "未来7天会不会下雨",
            "未来六个小时温度怎么样",
            "3月10号天气",
        ):
            with self.subTest(text=text):
                self.assertEqual(weather_query(text, "西安市")["period"], "unsupported")
        for text in (
            "北京现在几度",
            "昆明现在天气怎么样",
            "帮我查上海明天的天气",
            "查一下天气，上海的",
            "今天深圳要带伞吗",
            "明天去长沙穿什么",
            "请问西安和咸阳的气温",
            "广东省广州市今天会不会下雨",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.parser.parse(text, 0), {"action": "weather"})
                self.assertEqual(weather_query(text, "西安市")["period"], "other_city")
        self.assertEqual(weather_query("西安几度", "北京市")["period"], "other_city")
        self.assertEqual(weather_query("北京市几度", "北京")["period"], "now")

    def test_weather_is_not_a_side_effect_of_other_commands(self):
        for text, action in (
            ("下次出门提醒我带伞", "remind"),
            ("十分钟后提醒大家看看天气", "remind"),
            ("给小林留言，明天要下雨，出门记得带伞", "message"),
            ("告诉弟弟明天多穿一点", "message"),
            ("温度计放在药箱里了", "remember"),
            ("我把雨伞放在门口了", "remember"),
            ("雨伞在哪儿", "recall"),
            ("穿衣镜放哪儿了", "recall"),
            ("记住，天气预报的截图在桌面", "remember"),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.parser.parse(text, 0)["action"], action)
                result = self.parser.parse_primary(text, 0, lambda _: {"action": "weather"})
                self.assertEqual(result["action"], action)

    def test_unrelated_temperatures_cannot_become_weather_even_with_cloud(self):
        for text in (
            "空调设几度",
            "冰箱温度怎么样",
            "手机多少度",
            "室内温度是多少",
            "我现在体温几度",
            "今天水温多少度",
            "洗澡水现在多少度",
            "近视几度",
            "十分钟后喊我带雨伞",
            "给弟弟捎个话，明天穿厚一点",
        ):
            for parse in (self.parser.parse, self.parser.parse_primary):
                with self.subTest(text=text, mode=parse.__name__), self.assertRaises(Unclear):
                    parse(text, 0, lambda _: {"action": "weather"})


if __name__ == "__main__":
    unittest.main()
