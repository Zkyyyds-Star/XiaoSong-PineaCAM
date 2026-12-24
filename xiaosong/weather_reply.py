"""从已校验的公开天气中只选本次所问的时段。云端转述和本机备用语音共用事实。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .weather import RAIN_CODES, SNOW_CODES

CHINA = timezone(timedelta(hours=8))
# Open-Meteo WMO 代码，避免把晴夜叫成“阳光明媚”。
SKY = {
    0: "晴",
    1: "大致晴朗",
    2: "多云",
    3: "阴天",
    45: "有雾",
    48: "有雾凇",
    51: "有毛毛雨",
    53: "有毛毛雨",
    55: "有毛毛雨",
    56: "有冻毛毛雨",
    57: "有冻毛毛雨",
    61: "有小雨",
    63: "有中雨",
    65: "有大雨",
    66: "有冻雨",
    67: "有冻雨",
    71: "有小雪",
    73: "有中雪",
    75: "有大雪",
    77: "有雪粒",
    80: "有阵雨",
    81: "有阵雨",
    82: "有强阵雨",
    85: "有阵雪",
    86: "有阵雪",
    95: "有雷雨",
    96: "有雷雨和冰雹",
    97: "有强雷雨",
    99: "有雷雨和冰雹",
}
WET = {
    "rain": "可能有雨",
    "snow": "可能有雪",
    "mixed": "可能有雨雪",
    "precipitation": "可能有降水",
}


def _degrees(temp):
    number = round(temp)
    return ("零下" if number < 0 else "") + str(abs(number)) + "度"


def _range(low, high):
    if low is None or high is None:
        return ""
    if round(low) == round(high):
        return "气温约" + _degrees(low)
    return "气温约" + _degrees(low) + "到" + _degrees(high)


def _sky_wet(code):
    if code in SNOW_CODES:
        return "snow"
    if code in RAIN_CODES:
        return "rain"
    return ""


def _outfit(temp, high=None):
    if temp is None:
        return ""
    if high is not None and high - temp >= 10 and temp >= 5:
        return "温差大，带件方便穿脱的外套吧"
    if temp <= 0:
        return "出门穿件厚外套，围好围巾再走吧"
    if temp < 10:
        return "外面挺冷，穿件保暖的外套吧"
    if temp < 18:
        return "出门带件薄外套，凉了就披上吧"
    if temp < 25:
        return "穿件轻便的长袖就挺舒服"
    if temp < 32:
        return "穿件透气的短袖，带点水吧"
    return "天气热，穿轻薄透气的衣服，随身带点水吧"


def _advice(focus, wet, temp=None, *, high=None, wind=None, fog=False, pop=None):
    clothing = _outfit(temp, high)
    if wet:
        hint = {
            "snow": "穿双防滑的鞋，路上慢点走哦",
            "mixed": "带好伞，穿双防滑的鞋再出门吧",
            "rain": "出门记得带伞，路上慢点走哦",
            "precipitation": "随身带把折叠伞更安心",
        }[wet]
        if focus == "outfit" and clothing:
            return clothing + "。" + hint
        return hint
    if focus == "rain" and pop is not None:
        if pop <= 0.2:
            return "短途出门可以先不带伞，出发前再看一眼天色吧"
        return "出门时间长的话，带把折叠伞更安心"
    if wind is not None and wind >= 25 and focus != "outfit":
        return "风有点大，出门记得把外套拉链拉好哦"
    if fog and focus != "outfit":
        return "出门慢一点，留意路上的行人和车哦"
    return clothing or "出门前再留意一下天气变化吧"


def _answer(city, facts, advice):
    facts = city + "，".join(s for s in facts if s) + "。"
    return dict(
        ok=True,
        weather=True,
        text=facts + advice + "。",
        facts={"天气": facts, "建议": advice},
        required=(city.removesuffix("市") or city,) if city else (),
    )


def _missing(what):
    return dict(ok=False, text=f"暂时没查到{what}，稍后再问我吧。")


def _hours(data, focus, now):
    hours = data["hours"]
    wet = data.get("precipitation", "")
    temps = [h["temp"] for h in hours if h["temp"] is not None]
    pops = [h["pop"] for h in hours if h["pop"] is not None]
    low = min(temps) if len(temps) == 3 else None
    high = max(temps) if len(temps) == 3 else None
    pop = max(pops) if len(pops) == 3 else None
    facts = []
    # 正在下雨时，即使下一小时雨停，也不建议此刻空手出门。
    current = data.get("current") or {}
    now_wet = _sky_wet(current.get("code"))
    if focus in ("rain", "snow") and now_wet and -60 <= now - current["at"] <= 1800:
        facts.append("现在" + SKY[current["code"]])
    else:
        now_wet = ""
    facts.append("未来三小时")
    if focus == "wind" or (focus in ("temp", "outfit") and low is None):
        return _missing("未来三小时的风速" if focus == "wind" else "未来三小时的气温")
    if wet:
        facts.append(WET[wet])
    if focus == "snow" and wet not in ("snow", "mixed"):
        facts.append("预报里没有明确的降雪信号")
    if focus not in ("rain", "snow"):
        facts.append(_range(low, high))
    if pop is not None and (focus in ("rain", "snow") or low is None):
        facts.append(f"逐小时降水概率最高约{round(pop * 100)}%")
    return _answer(data["city"], facts, _advice(focus, now_wet or wet, low, pop=pop))


def _daily(data, focus, now, tomorrow):
    date = datetime.fromtimestamp(now, CHINA).date() + timedelta(days=int(tomorrow))
    day = next((d for d in data.get("days", ()) if d["date"] == date.isoformat()), None)
    period = "明天" if tomorrow else "今天"
    if focus == "wind":
        return _missing(period + "全天的风速")
    if not day:
        return _missing(period + "的预报")
    code, low, high, pop = (day[k] for k in ("code", "low", "high", "pop"))
    if (low is None or high is None) and focus in ("temp", "outfit"):
        return _missing(period + "的气温范围")
    if code is None and (focus == "snow" or (focus == "rain" and pop is None)):
        return _missing(period + "的雨雪预报")
    wet = _sky_wet(code)
    if not wet and pop is not None and pop >= data.get("threshold", 0.6):
        wet = "precipitation"
    facts = [period + "全天预报" + SKY.get(code, ""), _range(low, high)]
    if focus == "snow" and wet != "snow":
        facts.append("预报里没有明确的降雪信号")
    if pop is not None and (focus in ("rain", "snow") or wet == "precipitation"):
        facts.append(f"逐小时降水概率最高约{round(pop * 100)}%")
    if not (code is not None or any(facts[1:])):
        return _missing(period + "的预报")
    return _answer(
        data["city"], facts, _advice(focus, wet, low, high=high, pop=pop, fog=code in (45, 48))
    )


def _current(data, focus, now):
    current = data.get("current") or {}
    if not current or not -60 <= now - current["at"] <= 1800:
        if focus == "general" and data.get("hours"):
            return _hours(data, focus, now)
        return _missing("当前的天气")
    code, temp, feels, wind = (current.get(k) for k in ("code", "temp", "feels", "wind"))
    wet = _sky_wet(code)
    if focus == "wind" and wind is None:
        return _missing("当前的风速")
    if focus in ("temp", "outfit") and temp is None:
        return _missing("当前的气温")
    if code is None and focus in ("rain", "snow"):
        return _missing("当前的雨雪情况")
    if code is None and temp is None and focus != "wind":
        return _missing("当前的天气")
    facts = ["现在" + SKY.get(code, "")]
    if temp is not None:
        facts.append("气温约" + _degrees(temp))
    if feels is not None and (
        focus in ("temp", "outfit") or temp is None or abs(feels - temp) >= 2
    ):
        facts.append("体感约" + _degrees(feels))
    if wind is not None and (focus == "wind" or wind >= 25):
        facts.append(f"风速约每小时{round(wind)}公里")
    if focus in ("general", "outfit", "rain", "snow") and not wet and data.get("precipitation"):
        wet = data["precipitation"]
        facts.append("未来三小时" + WET[wet])
    return _answer(
        data["city"],
        facts,
        _advice(
            focus, wet, feels if feels is not None else temp, wind=wind, fog=code in (45, 48)
        ),
    )


def weather_answer(data, query, city, now):
    """只回答指定城市、日期。缺数据时明确说出能提供的范围。"""
    period, focus = query.get("period", "now"), query.get("focus", "general")
    if period == "other_city":
        return dict(ok=False, text=f"我现在能查{city}的天气。换个城市需要先调整天气设置。")
    if period == "unsupported":
        return dict(ok=False, text="我可以查现在、未来三小时和今明两天的天气，换个时段问我吧。")
    if not data or now >= data["expires_at"] or now < data.get("fetched_at", 0):
        return _missing("最新的天气")
    if "hours" not in data and "current" not in data and "days" not in data:
        # 兼容旧版仅有摘要的仿真预报。
        if period == "now" and focus == "general":
            return dict(ok=True, weather=True, text=data["summary"])
        return _missing("这个时段的预报")
    if period in ("today", "tomorrow"):
        return _daily(data, focus, now, period == "tomorrow")
    if period == "hours":
        return _hours(data, focus, now) if data.get("hours") else _missing("未来三小时的预报")
    return _current(data, focus, now)
