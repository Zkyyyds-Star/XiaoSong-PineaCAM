"""公开天气对话、云端核对与失败恢复。无设备和真实网络依赖。"""

from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import patch

from tests import test_runtime as fakes
from xiaosong import runtime
from xiaosong.audio import _phrases
from xiaosong.weather import WeatherError
from xiaosong.weather_reply import CHINA


class WeatherReplyTests(TestCase):
    def setUp(self):
        self.h = fakes.RuntimeTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.d = self.h.device
        self.s = self.d.dialog
        now = self.h.now
        day = datetime.fromtimestamp(now, CHINA).date()
        self.data = dict(
            city="西安市",
            fetched_at=now,
            expires_at=now + 600,
            rain=False,
            current=dict(at=now - 30, code=0, temp=-1.2, feels=-4.7, wind=6),
            hours=[dict(temp=i, pop=0.1) for i in (1, 2, 3)],
            precipitation="",
            days=[
                dict(date=day.isoformat(), low=-6, high=4, code=45, pop=0.1),
                dict(
                    date=(day + timedelta(days=1)).isoformat(),
                    low=14,
                    high=28,
                    code=2,
                    pop=0.25,
                ),
            ],
            attributions=["Open-Meteo", "CC BY 4.0"],
        )
        self.s.update_weather(self.data, now)

    def query(self, text, count=0, who=None):
        turn = self.s.begin(who, self.h.now)
        cmd = self.s.interpret(turn, text)
        self.assertEqual(cmd, dict(action="weather"))
        return self.s.submit_verified(turn, cmd, self.h.now, count=count)

    def test_public_all_counts_and_named_only_for_stable_solo(self):
        for count in (-1, 0, 1, 2):
            answer = self.query("西安现在气温是多少度", count)
            self.assertTrue(answer["ok"])
            self.assertIn("零下1度", answer["text"])
            self.assertIn("体感约零下5度", answer["text"])
            self.assertIn("厚外套", answer["text"])
            self.assertNotIn("小林", str(answer))
            self.assertNotIn("recipient", answer)
        named = self.query("现在几度", 1, "lin")
        self.assertTrue(named["text"].startswith("小林主人，"))
        self.assertNotIn("小林", str(named["facts"]))
        self.assertEqual(self.h.count_saved(), 0)

    def test_today_tomorrow_and_out_of_scope(self):
        today = self.query("今天西安天气如何")["text"]
        self.assertIn("今天", today)
        self.assertIn("有雾", today)
        self.assertIn("零下6度到4度", today)
        tomorrow = self.query("明天出门穿什么")["text"]
        self.assertIn("明天", tomorrow)
        self.assertIn("14度到28度", tomorrow)
        self.assertIn("温差", tomorrow)
        for text in ("北京几度", "后天天气怎么样", "明天几点下雨"):
            self.assertFalse(self.query(text)["ok"])
        self.data["days"].pop()
        self.assertFalse(self.query("明天的气温")["ok"])

    def test_now_and_near_term_precipitation(self):
        dry = self.query("我马上出门，需要带伞吗")["text"]
        self.assertIn("10%", dry)
        self.assertIn("不带伞", dry)
        self.data["current"]["code"] = 61
        wet = self.query("现在要不要带伞")["text"]
        self.assertIn("现在有小雨", wet)
        self.assertIn("记得带伞", wet)
        self.assertNotIn("不带", wet)
        self.data["current"]["code"] = 1
        self.data["precipitation"] = "snow"
        self.data["hours"][0]["pop"] = 0.8
        snow = self.query("马上会下雪吗")["text"]
        self.assertIn("可能有雪", snow)
        self.assertIn("防滑", snow)
        self.assertNotIn("有雨", snow)
        self.data["precipitation"] = "precipitation"
        rain = self.query("需要带伞吗")["text"]
        self.assertIn("可能有降水", rain)
        self.assertNotIn("有雨", rain)

    def test_no_current_or_expired_cache_cannot_invent_a_temperature(self):
        self.data["current"]["at"] -= 1800
        self.assertFalse(self.query("现在多少度")["ok"])
        self.assertIn("未来三小时", self.query("天气怎么样")["text"])
        self.data["expires_at"] = self.h.now
        for q in ("明天的天气如何", "下雨吗", "现在几度"):
            self.assertFalse(self.query(q)["ok"])

    def test_summer_and_wind(self):
        self.data["current"].update(temp=34, feels=37, wind=6)
        self.assertIn("带点水", self.query("出门穿什么")["text"])
        self.data["current"].update(wind=31)
        wind = self.query("现在风大吗")["text"]
        self.assertIn("每小时31公里", wind)
        self.assertIn("风有点大", wind)

    def test_weather_cloud_does_not_accept_changed_sign_place_time_or_unit(self):
        self.d.client.replies = True
        answer = self.query("外面几度")
        req = self.d.request_for(answer, dict(action="weather"), {})
        good = "西安现在晴，气温约零下1度，体感约零下5度。出门穿件厚外套，围上围巾吧。"
        self.assertTrue(req.accepts(good))
        for original, bad in (
            ("西安", "北京"),
            ("零下1度", "1度"),
            ("5度", "5%"),
            ("体感", "气温"),
            ("现在", "明天"),
            ("晴", "有雪"),
        ):
            self.assertFalse(req.accepts(good.replace(original, bad)))
        self.assertNotIn("lin", req.facts())
        self.assertNotIn("明天", req.facts())

    def test_no_voice_identification_on_public_weather(self):
        self.h.frames(count=0)
        self.d.voices = True
        self.h.begin_audio("现在外面气温多少度")
        with patch.object(runtime, "identify") as identify:
            self.h.resolve()
            identify.assert_not_called()
        self.assertTrue(self.d.active["ok"])
        self.d.show(self.h.now, 0)
        self.assertIn("Open-Meteo", str(self.h.vision.render.call_args))

    def test_on_demand_fetch_waits_and_reuses_one_request(self):
        self.d.cfg["weather"]["enabled"] = True
        self.s.forecast = None
        self.h.begin_audio("西安现在几度")
        with patch.object(runtime, "forecast", return_value=self.data) as fetch:
            self.h.resolve()
            self.assertEqual(self.d.mode, "parse")
            self.d.advance(self.h.now + 0.2)
            self.d.weather_job.resolve()
            self.d.update_weather(self.h.now + 0.3)
            self.d.advance(self.h.now + 0.3)
            fetch.assert_called_once()
        self.assertEqual(self.d.mode, "play")
        self.assertIn("零下1度", self.d.active["text"])
        self.assertEqual(self.d.next_weather, self.data["expires_at"])

    def test_failed_fetch_does_not_loop_or_speak_stale_data(self):
        self.d.cfg["weather"]["enabled"] = True
        self.data["expires_at"] = self.h.now
        self.h.begin_audio("今天气温多少度")
        with patch.object(runtime, "forecast", side_effect=WeatherError("offline")) as fetch:
            self.h.resolve()
            self.d.weather_job.resolve()
            with self.assertLogs("xiaosong", "WARNING"):
                self.d.update_weather(self.h.now + 1)
            self.d.advance(self.h.now + 1)
            fetch.assert_called_once()
        self.assertFalse(self.d.active["ok"])
        self.assertNotIn("零下", self.d.active["text"])

    def test_read_numbers_aloud(self):
        phrase = "".join(_phrases("气温零下12度，风速每小时21公里，降水概率30%，0%，100%。"))
        self.assertEqual(
            phrase,
            "气温零下十二度，风速每小时二十一公里，降水概率百分之三十，百分之零，百分之一百。",
        )
