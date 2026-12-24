"""接口全部在 HTTP 边界替换为样例，测试不读真实凭据、也不联网。"""

import gzip
import io
import json
import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from xiaosong.weather import WeatherError, forecast, precipitation


class WeatherTests(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026, 4, 8, 0, tzinfo=timezone.utc).timestamp()
        self.now = self.start + 20 * 60
        self.options = dict(enabled=True, provider="qweather", latitude=39.92, longitude=116.41)
        env = patch.dict(
            os.environ,
            {
                "QWEATHER_HOST": "sample.xy.qweatherapi.com",
                "QWEATHER_JWT": "test-jwt",
                "QWEATHER_API_KEY": "",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        opener = patch("xiaosong.weather.urllib.request.build_opener")
        self.open = opener.start().return_value.open
        self.addCleanup(opener.stop)

    def qweather(self, probs=(0.01, 0.35, 0.6)):
        return dict(
            metadata={"attributions": ["Test provider"]},
            hours=[
                dict(
                    forecastTime=f"2026-04-08T0{i}:00Z",
                    precipitation={"probability": p},
                    condition={"code": "100"},
                    temperature={"value": 18, "unit": "°C"},
                )
                for i, p in enumerate(probs, 1)
            ],
        )

    def meteo(self):
        return {
            "hourly": {
                "time": [self.start + k * 3600 for k in range(4)],
                "precipitation_probability": [98, 25, 30, 40],
                "weather_code": [95, 3, 3, 0],
            }
        }

    def meteo_full(self):
        self.options.update(provider="open-meteo", latitude=34.26, longitude=108.93)
        data = self.meteo()
        data["utc_offset_seconds"] = 28800
        data["current"] = dict(
            time=self.start + 900,
            temperature_2m=0,
            apparent_temperature=-3.5,
            weather_code=0,
            wind_speed_10m=8.4,
        )
        data["daily"] = dict(
            time=[self.start - 28800, self.start + 57600],
            temperature_2m_min=[-2, -4],
            temperature_2m_max=[10, 5],
            weather_code=[0, 73],
            precipitation_probability_max=[40, 82],
        )
        data["hourly"]["temperature_2m"] = [-1, 2, 3, 4]
        return data

    def serve(self, data, compress=True):
        content = json.dumps(data).encode()
        reply = io.BytesIO(gzip.compress(content) if compress else content)
        reply.headers = {"Content-Encoding": "gzip"} if compress else {}
        self.open.return_value = reply

    def test_qweather_hourly_and_header(self):
        self.serve(self.qweather())
        result = forecast({"weather": self.options, "members": ["private"]}, self.now)
        request = self.open.call_args.args[0]
        self.assertIn("/weather/v1/hourly/39.92/116.41?", request.full_url)
        self.assertNotIn("test-jwt", request.full_url)
        self.assertNotIn("private", request.full_url)
        self.assertEqual(request.headers["Authorization"], "Bearer test-jwt")
        self.assertTrue(result["rain"])
        self.assertIn("带伞", result["text"])
        self.assertIn("60%", result["summary"])
        self.assertEqual(result["attributions"], ["和风天气", "Test provider"])
        self.assertGreater(result["expires_at"], self.now)
        self.assertEqual(result["current"], {})
        self.assertEqual(result["days"], [])
        self.assertIsNone(result["hours"][0]["code"])
        self.assertEqual(result["precipitation"], "precipitation")
        self.assertNotIn("下雨", result["text"])

    def test_api_key_and_precipitation_condition(self):
        os.environ.update(QWEATHER_JWT="", QWEATHER_API_KEY="example")
        payload = self.qweather([0.1] * 3)
        payload["hours"][1]["condition"]["code"] = "305"
        self.serve(payload)
        result = forecast(self.options, self.now)
        self.assertTrue(result["rain"])
        self.assertEqual(self.open.call_args.args[0].headers["X-qw-api-key"], "example")

    def test_meteo_excludes_past_and_converts_percentage(self):
        self.options["provider"] = "open-meteo"
        payload = self.meteo()
        self.serve(payload, False)
        first = forecast(self.options, self.now)
        self.assertFalse(first["rain"])
        self.assertIn("40%", first["summary"])
        self.assertNotIn("Authorization", self.open.call_args.args[0].headers)
        self.assertEqual(self.open.call_args.args[0].host, "api.open-meteo.com")
        payload["hourly"]["weather_code"][3] = 61
        self.serve(payload)
        second = forecast(self.options, self.now + 20)
        self.assertTrue(second["rain"])
        self.assertEqual(second["slot"], first["slot"])

    def test_one_request_for_xian_current_three_hours_today_and_tomorrow(self):
        self.serve(self.meteo_full())
        result = forecast(
            dict(city="西安市", weather=self.options, members=["private"]), self.now
        )
        self.open.assert_called_once()
        url = self.open.call_args.args[0].full_url
        params = parse_qs(urlsplit(url).query)
        self.assertNotIn("private", url)
        self.assertEqual(params["timezone"], ["Asia/Shanghai"])
        self.assertEqual(params["forecast_days"], ["2"])
        self.assertEqual(params["forecast_hours"], ["4"])
        self.assertIn("apparent_temperature", params["current"][0].split(","))
        self.assertIn("precipitation_probability_max", params["daily"][0].split(","))
        self.assertEqual(result["city"], "西安市")
        self.assertEqual(result["threshold"], 0.6)
        self.assertEqual(result["attributions"][0], "Open-Meteo")
        self.assertEqual(
            result["current"], dict(at=self.start + 900, temp=0, feels=-3.5, wind=8.4, code=0)
        )
        self.assertEqual(
            result["days"],
            [
                dict(date="2026-04-08", low=-2, high=10, code=0, pop=0.4),
                dict(date="2026-04-09", low=-4, high=5, code=73, pop=0.82),
            ],
        )
        self.assertEqual([h["temp"] for h in result["hours"]], [2, 3, 4])
        self.assertEqual([h["pop"] for h in result["hours"]], [0.25, 0.3, 0.4])
        self.assertIn("2到4摄氏度", result["summary"])
        self.assertFalse(result["rain"])  # 明天有雪不应干扰未来三个整点的队列。
        self.assertEqual(result["expires_at"], self.start + 3600)

    def test_local_midnight_and_stale_daily_rows(self):
        payload = self.meteo_full()
        midnight = self.start + 57600
        for offset, dates in [(-1, ["2026-04-08", "2026-04-09"]), (1, ["2026-04-09"])]:
            now = midnight + offset
            first = int(now) // 3600 * 3600
            payload["hourly"]["time"] = [first + i * 3600 for i in range(4)]
            self.serve(payload)
            result = forecast(self.options, now)
            self.assertEqual([d["date"] for d in result["days"]], dates)
            self.assertEqual(result["expires_at"], first + 3600)
            self.assertEqual(result["hours"][0]["at"], first + 3600)
            self.assertEqual(result["current"], {})

    def test_missing_and_stale_extra_sections_preserve_three_hour_forecast(self):
        for stamp in (self.now - 1801, self.now + 3600, float("nan"), None):
            payload = self.meteo_full()
            payload["current"]["time"] = stamp
            payload["daily"] = None
            self.serve(payload)
            result = forecast(self.options, self.now)
            self.assertEqual(result["current"], {})
            self.assertEqual(result["days"], [])
            self.assertIn("40%", result["summary"])

    def test_optional_fields_ignore_wrong_units_invalid_values_and_inverted_ranges(self):
        payload = self.meteo_full()
        payload["current_units"] = {"temperature_2m": "°F", "wind_speed_10m": "mph"}
        payload["current"]["weather_code"] = 3.7
        payload["daily"]["temperature_2m_min"] = [11, False]
        payload["daily"]["precipitation_probability_max"] = [101, -1]
        payload["daily"]["weather_code"] = [71, 555]
        payload["hourly"]["temperature_2m"][2] = float("inf")
        self.serve(payload)
        result = forecast(self.options, self.now)
        self.assertEqual(
            result["current"],
            dict(at=self.start + 900, temp=None, feels=-3.5, wind=None, code=None),
        )
        self.assertEqual(
            result["days"],
            [
                dict(date="2026-04-08", low=None, high=None, code=71, pop=None),
                dict(date="2026-04-09", low=None, high=5, code=None, pop=None),
            ],
        )
        self.assertNotIn("气温", result["summary"])

    def test_snow_rain_and_mixed_advice_only_uses_future_codes(self):
        for codes, expected, phrase in [
            ([0, 85, 0], "snow", "下雪"),
            ([0, 66, 0], "rain", "下雨"),
            ([95, 75, 3], "mixed", "雨雪"),
            ([0, None, 3], "precipitation", "降水"),
        ]:
            payload = self.meteo_full()
            payload["hourly"]["weather_code"][1:] = codes
            payload["hourly"]["precipitation_probability"][2] = 95
            self.serve(payload)
            result = forecast(self.options, self.now)
            self.assertEqual(result["precipitation"], expected)
            self.assertIn(phrase, result["text"])
            self.assertTrue(result["rain"])
            if expected != "rain":
                self.assertNotIn("下雨", result["summary"])
        self.assertEqual(precipitation([{"pop": 0.61}], 0.7), "")
        self.assertEqual(precipitation([{"code": 73, "pop": 0.95}]), "snow")

    def test_qweather_snow_and_mixed_do_not_require_wmo_codes(self):
        for code, expected in [
            ("400", "snow"),
            ("404", "mixed"),
            ("407", "snow"),
            ("305", "rain"),
        ]:
            data = self.qweather([0.1, None, 0.3])
            data["hours"][1]["condition"]["code"] = code
            self.serve(data)
            result = forecast(self.options, self.now)
            self.assertEqual(result["precipitation"], expected)
            self.assertNotIn("%", result["summary"])

    def test_reject_bad_hour_keys_or_invalid_pop_units(self):
        for error in ["duplicate", "units", "pop", "hour"]:
            data = self.meteo_full()
            if error == "duplicate":
                data["hourly"]["time"][0] = self.start + 3600
            elif error == "units":
                data["hourly_units"] = {"precipitation_probability": "fraction"}
            elif error == "pop":
                data["hourly"]["precipitation_probability"][2] = 150
            else:
                data["hourly"]["time"][1] += 0.25
            self.serve(data)
            with self.subTest(error=error), self.assertRaises(WeatherError):
                forecast(self.options, self.now)

    def test_bad_inputs_never_make_requests(self):
        for override in [
            {"enabled": False},
            {"latitude": None},
            {"longitude": 201},
            {"latitude": float("nan")},
            {"threshold": True},
            {"threshold": 60},
            {"provider": "unknown"},
        ]:
            with self.subTest(settings=override), self.assertRaises(WeatherError):
                forecast({**self.options, **override}, self.now)
        os.environ["QWEATHER_HOST"] = "example.com/?other=xyz.qweatherapi.com"
        with self.assertRaises(WeatherError):
            forecast(self.options, self.now)
        self.open.assert_not_called()

    def test_expired_and_corrupt_inputs_fail_closed(self):
        for sample in [
            {},
            self.qweather([0.2]),
            self.qweather([75, 0.5, 0.5]),
            self.qweather([None, 0.5, 0.2]),
            {"hours": [{"forecastTime": "bad"}]},
        ]:
            self.serve(sample)
            with self.assertRaises(WeatherError):
                forecast(self.options, self.now)
        self.serve(self.qweather())
        with self.assertRaises(WeatherError):
            forecast(self.options, self.now + 4 * 3600)

    def test_http_errors_never_echo_headers_or_url(self):
        self.open.side_effect = HTTPError("private.url", 401, "test-jwt", {}, None)
        with self.assertRaises(WeatherError) as error:
            forecast(self.options, self.now)
        text = str(error.exception)
        self.assertIn("401", text)
        self.assertNotIn("private.url", text)
        self.assertNotIn("test-jwt", text)
        self.open.side_effect = TimeoutError("credential")
        with self.assertRaises(WeatherError) as error:
            forecast(self.options, self.now)
        self.assertNotIn("credential", str(error.exception))


if __name__ == "__main__":
    unittest.main()
