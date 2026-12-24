"""公共天气接口。只使用配置的城市代表点，不读取设备位置或成员记录。"""

from __future__ import annotations

import gzip
import io
import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timedelta, timezone
from http.client import HTTPException

RAIN_CODES = frozenset({51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99})
SNOW_CODES = frozenset({71, 73, 75, 77, 85, 86})
_WMO_CODES = RAIN_CODES | SNOW_CODES | {0, 1, 2, 3, 45, 48}
_CHINA = timezone(timedelta(hours=8))


class WeatherError(RuntimeError):
    """可直接交给界面显示的错误，不包含请求参数和认证信息。"""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # 凭据只能发给已配置的和风天气 API Host。
        return None


def _request(url, headers, timeout):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "XiaosongDemo/1.0",
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            **headers,
        },
    )
    limit = 512 * 1024
    with urllib.request.build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
        raw = response.read(limit + 1)
        if len(raw) <= limit and response.headers.get("Content-Encoding", "").lower() == "gzip":
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise WeatherError("天气服务响应过大。")
        return json.loads(raw)


def _number(value, low, high):
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise ValueError
    number = float(value)
    if not math.isfinite(number) or not low <= number <= high:
        raise ValueError
    return number


def _optional(value, low, high):
    """补充字段异常只舍弃该值，不能影响原来有效的逐小时降水预报。"""
    try:
        return _number(value, low, high)
    except (ValueError, OverflowError):
        return None


def _wmo(value):
    code = _optional(value, 0, 99)
    return int(code) if code in _WMO_CODES else None


def precipitation(hours, threshold=0.6):
    """预报中有明确雨雪时优先按类型提醒。单凭概率无法得知降水类型。"""
    rain = any(h.get("wet") or h.get("code") in RAIN_CODES for h in hours)
    snow = any(h.get("snow") or h.get("code") in SNOW_CODES for h in hours)
    if rain and snow:
        return "mixed"
    if snow:
        return "snow"
    if rain:
        return "rain"
    if any(h.get("pop") is not None and h["pop"] >= threshold for h in hours):
        return "precipitation"
    return ""


def _qweather(latitude, longitude, timeout):
    host = (
        os.environ.get("QWEATHER_HOST", "").strip().lower().removeprefix("https://").rstrip("/")
    )
    jwt = os.environ.get("QWEATHER_JWT", "").strip()
    api_key = os.environ.get("QWEATHER_API_KEY", "").strip()
    if not re.fullmatch(r"(?:[a-z0-9-]+\.)+qweatherapi\.com", host):
        raise WeatherError("请设置和风天气的专属 QWEATHER_HOST。")
    if not jwt and not api_key:
        raise WeatherError("请设置 QWEATHER_JWT 或 QWEATHER_API_KEY。")
    headers = {"Authorization": f"Bearer {jwt}"} if jwt else {"X-QW-Api-Key": api_key}
    data = _request(
        f"https://{host}/weather/v1/hourly/{latitude}/{longitude}"
        "?hours=4&localTime=false&lang=zh",
        headers,
        timeout,
    )
    rows = []
    for hour in data["hours"]:
        stamp = datetime.fromisoformat(hour["forecastTime"].replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError
        precip = hour.get("precipitation") or {}
        probability = precip.get("probability")
        code = _optional((hour.get("condition") or {}).get("code"), 0, 999)
        if code is None or not code.is_integer():
            code = -1
        wet = (
            300 <= code <= 318
            or code in (399, 404, 405, 406)
            or precip.get("type") in {"rain", "mixed", "ice"}
        )
        snow = 400 <= code <= 410 or code == 499 or precip.get("type") in {"snow", "mixed"}
        temperature = hour.get("temperature") or {}
        rows.append(
            {
                "at": stamp.timestamp(),
                "pop": probability,
                "wet": wet,
                "snow": snow,
                "temp": temperature.get("value") if temperature.get("unit") == "°C" else None,
                "code": None,  # 和风代码不是 WMO 代码。
            }
        )
    attrs = (data.get("metadata") or {}).get("attributions") or []
    if not isinstance(attrs, list) or not all(isinstance(x, str) for x in attrs):
        raise ValueError
    return rows, ["和风天气", *attrs], {}


def _current(data, now):
    row = data.get("current")
    if not isinstance(row, dict):
        return {}
    stamp = _optional(row.get("time"), now - 1800, now + 60)
    if stamp is None or not stamp.is_integer():
        return {}
    units = data.get("current_units", {})
    if not isinstance(units, dict) or units.get("time", "unixtime") != "unixtime":
        return {}

    def value(field, unit, low, high):
        if units.get(field, unit) == unit:
            return _optional(row.get(field), low, high)
        return None

    fields = {
        "temp": value("temperature_2m", "°C", -100, 100),
        "feels": value("apparent_temperature", "°C", -150, 150),
        "wind": value("wind_speed_10m", "km/h", 0, 500),
        "code": _wmo(row.get("weather_code")),
    }
    return {"at": int(stamp), **fields} if any(v is not None for v in fields.values()) else {}


def _days(data, now):
    daily = data.get("daily")
    units = data.get("daily_units", {})
    if not isinstance(daily, dict) or not isinstance(units, dict):
        return []
    times = daily.get("time")
    if (
        not isinstance(times, list)
        or data.get("utc_offset_seconds", 28800) != 28800
        or units.get("time", "unixtime") != "unixtime"
    ):
        return []
    # 西安当地日期按北京时间零点切分，不依赖开发电脑和开发板的本地时区。
    first = datetime.fromtimestamp(now, _CHINA).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    days = []
    for day in (first, first + timedelta(days=1)):
        stamp = day.timestamp()
        if times.count(stamp) != 1:
            continue
        index = times.index(stamp)

        def field(key, unit):
            values = daily.get(key)
            if (
                isinstance(values, list)
                and len(values) == len(times)
                and units.get(key, unit) == unit
            ):
                return values[index]
            return None

        low = _optional(field("temperature_2m_min", "°C"), -100, 100)
        high = _optional(field("temperature_2m_max", "°C"), -100, 100)
        if low is not None and high is not None and low > high:
            low = high = None
        code = _wmo(field("weather_code", "wmo code"))
        pop = _optional(field("precipitation_probability_max", "%"), 0, 100)
        if any(v is not None for v in (low, high, code, pop)):
            days.append(
                {
                    "date": day.date().isoformat(),
                    "low": low,
                    "high": high,
                    "code": code,
                    "pop": pop / 100 if pop is not None else None,
                }
            )
    return days


def _open_meteo(latitude, longitude, timeout):
    query = urllib.parse.urlencode(
        {
            "latitude": latitude,
            "longitude": longitude,
            "forecast_hours": 4,
            "forecast_days": 2,
            "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
            "hourly": "precipitation_probability,weather_code,temperature_2m",
            "daily": "temperature_2m_min,temperature_2m_max,weather_code,precipitation_probability_max",
            "temperature_unit": "celsius",
            "wind_speed_unit": "kmh",
            "timeformat": "unixtime",
            "timezone": "Asia/Shanghai",
        }
    )
    data = _request(f"https://api.open-meteo.com/v1/forecast?{query}", {}, timeout)
    hourly = data["hourly"]
    rows = []
    units = data.get("hourly_units", {})
    if (
        units.get("time", "unixtime") != "unixtime"
        or units.get("precipitation_probability", "%") != "%"
    ):
        raise ValueError
    count = len(hourly["time"])
    for stamp, probability, code, temp in zip(
        hourly["time"],
        hourly.get("precipitation_probability", [None] * count),
        hourly.get("weather_code", [None] * count),
        hourly.get("temperature_2m", [None] * count),
        strict=True,
    ):
        if probability is not None:
            probability = _number(probability, 0, 100) / 100
        stamp = _number(stamp, 0, 253402300799)
        if not stamp.is_integer():
            raise ValueError
        code = _wmo(code)
        rows.append(
            {
                "at": int(stamp),
                "pop": probability,
                "code": code,
                "wet": code in RAIN_CODES,
                "snow": code in SNOW_CODES,
                "temp": temp if units.get("temperature_2m", "°C") == "°C" else None,
            }
        )
    return rows, ["Open-Meteo", "https://open-meteo.com/", "CC BY 4.0"], data


def forecast(settings: dict, now: float) -> dict:
    """一次查询接下来三个整点及可用的当前、今明两天预报。请在工作线程调用。"""
    options = settings.get("weather", settings)
    if not isinstance(options, dict) or options.get("enabled") is not True:
        raise WeatherError("尚未启用天气预报。")
    try:
        latitude = format(_number(options.get("latitude"), -90, 90), ".2f")
        longitude = format(_number(options.get("longitude"), -180, 180), ".2f")
        threshold = _number(options.get("threshold", 0.6), 0, 1)
        timeout = _number(options.get("timeout", 8), 0.1, 60)
        now = _number(now, 0, 253402214399)
    except (TypeError, ValueError, OverflowError):
        raise WeatherError("请检查天气坐标、阈值、时间及超时设置。") from None

    provider = options.get("provider", "qweather")
    if provider == "qweather":
        fetch = _qweather
    elif provider in ("open-meteo", "open_meteo", "openmeteo"):
        fetch = _open_meteo
    else:
        raise WeatherError("不支持该天气服务。")

    try:
        rows, attrs, data = fetch(latitude, longitude, timeout)
        # 两家服务可能均包含当前整点。只看下一、二、三个整点，
        # 避免把旧数据误认为接下来三小时的预报。
        first = (int(now) // 3600 + 1) * 3600
        hours = {row["at"]: row for row in rows}
        if len(hours) != len(rows):
            raise ValueError
        selected = [hours[first + i * 3600] for i in range(3)]
        for row in selected:
            if row["pop"] is not None:
                row["pop"] = _number(row["pop"], 0, 1)
            row["temp"] = _optional(row["temp"], -100, 100)
        probabilities = [row["pop"] for row in selected if row["pop"] is not None]
        kind = precipitation(selected, threshold)
        if kind in ("", "precipitation") and len(probabilities) != 3:
            raise WeatherError("逐小时降水预报不完整。")
        city = settings.get("city", "")
        if not isinstance(city, str):
            city = ""
        parts = [f"根据{attrs[0]}预报，{city}未来三小时"]
        temps = [row["temp"] for row in selected if row["temp"] is not None]
        if len(temps) == 3:
            lo, hi = round(min(temps)), round(max(temps))
            parts.append(f"气温约{lo}到{hi}摄氏度" if lo != hi else f"气温约{lo}摄氏度")
        if len(probabilities) == 3:
            parts.append(f"逐小时降水概率最高为{round(max(probabilities) * 100)}%")
        advice = {
            "rain": "可能会下雨，出门记得带伞哦",
            "snow": "可能会下雪，出门穿暖些，脚下慢一点",
            "mixed": "可能有雨雪，带好伞，路上当心湿滑",
            "precipitation": "可能有降水，出门带伞更安心",
        }.get(kind)
        if advice:
            parts.append(advice)
        period = int(now) // 10800
        return {
            "city": city,
            "current": _current(data, now),
            "days": _days(data, now),
            "hours": selected,
            "summary": "，".join(parts) + "。",
            "threshold": threshold,
            "precipitation": kind,
            "rain": bool(kind),  # 沿用原降水提醒队列。降水类型见 precipitation。
            "slot": str(period),
            "expires_at": float(first),
            "text": f"根据{attrs[0]}预报，接下来三小时{advice}。" if advice else "",
            "attributions": attrs,
            "fetched_at": now,
        }
    except urllib.error.HTTPError as error:
        raise WeatherError(f"天气服务请求失败，HTTP {error.code}。") from None
    except (OSError, HTTPException, EOFError, zlib.error):
        raise WeatherError("暂时无法连接天气服务。") from None
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        IndexError,
        OverflowError,
        RecursionError,
    ):
        raise WeatherError("未取得有效的未来三小时预报。") from None
