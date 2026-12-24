"""全家留言。模型辨认事项日期，设备核对原句中的受众、时间和额外广播授权。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from .intent import CLOCK, DELTA, NUM, PUNCT, Unclear, clean, number, when
from .knowledge import contains_secret

_GROUP = (
    r"(?:我们大家|所有人|每个人|全家(?:人|成员)?|全体(?:家庭)?成员|全体|大家(?:伙儿?)?|"
    r"(?:咱们?|我们)?家里(?:的)?(?:所有人|每个人|全体成员|人)|(?:所有的?)?家人们?|一家人)"
    r"(?!庭|福|便利店)"
)
_NOTE = r"(?:留|捎|带|传|发)(?:一?[个条句段])?(?:口信|话|言|消息|留言|通知)"
_GAP = r"[,。:、 ]*"
_WEEKDAY = r"(?:下|这|本)?(?:周|星期|礼拜)[一二三四五六日天末]"
_DATE = rf"(?:今天|今日|今儿个?|今(?=[晚早夜])|明天|明日|明儿个?|明(?=[晚早])|后天|{_WEEKDAY}|{NUM}月{NUM}[号日])"
_PERIOD = r"(?:凌晨|早上|早晨|上午|中午|下午|傍晚|晚上|晚|早)"
_HOUR = rf"{_PERIOD}?{NUM}(?:点钟?|时|:)(?:半|一刻|三刻|{NUM}分?)?"
_DURATION = rf"(?:{NUM}|半)个?(?:小时|分钟|秒钟|秒|分)"
_STAMP = rf"(?:{_DATE}?{_HOUR}|{_DURATION}(?:以|之)?后)"
_HEAD = re.compile(
    rf"^(?:我(?:想|要)|我(?=给)|你)?(?:帮我|帮忙|替我|请|麻烦你)?(?:先|现在|记得)?{_GAP}"
    rf"(?:(?:等到|等|到|在)?(?P<start>{_STAMP}|{_DATE})(?:的时候|时)?{_GAP}(?:再|帮我)?)?"
    rf"(?:(?:告诉|转告|转达给|转达|告知)(?:一下)?{_GROUP}"
    rf"|(?:给|为|向){_GROUP}{_GAP}(?:都|分别)?{_NOTE}"
    rf"|(?:跟|和|给|向|对){_GROUP}(?:都|分别)?(?:说|讲)(?:一下|一声|句话|句)?"
    rf"|(?:{_NOTE}|群发(?:一条)?(?:消息|留言)?)给{_GROUP}"
    rf"|(?P<notify>通知(?:一下)?{_GROUP})"
    rf"|(?P<alert>(?:提醒|提示|叫|喊)(?:一下)?{_GROUP}|(?:给|向){_GROUP}提个醒))"
    rf"(?:一下|一声)?{_GAP}"
)
_AGAIN = re.compile(
    rf"(?:然后|另外|同时|并且|并)?(?:再)?(?:到|在|等到|当天)?"
    rf"(?P<time>{_STAMP}|提前{_DURATION}|到点(?:了)?|到时(?:候)?|届时|那时(?:候)?)"
    rf"(?:的时候|时)?{_GAP}(?:请|帮我)?(?:再)?"
    rf"(?:提醒|通知|叫|喊|播报|广播)(?:一下)?(?:{_GROUP})?"
    rf"(?:一声|一次|一遍|一下|下)?(?:啊|吧|哦|哈)?$"
)
_CUTOFF = re.compile(
    rf"(?:这条(?:留言|消息)|[,。; ]|(?=有效期|保留到))"
    rf"(?:(?:只?有效(?:期)?(?:到|至)|截至|截止到?|最晚到|保留到)"
    rf"(?P<end>{_STAMP}|{_DATE})(?:为止)?|到?(?P<stop>{_STAMP}|{_DATE})(?:失效|过期|就不用提醒了))$"
)
_AMBIGUOUS = "请说清楚要转告的内容和时间。需要再广播时，请说具体几点。"


def _day(value, start):
    """所有日期都相对说话当天计算，不用云端提供的当前时间。"""
    if value.startswith("明"):
        return start + timedelta(days=1)
    if value.startswith("后天"):
        return start + timedelta(days=2)
    if re.fullmatch(_WEEKDAY, value):
        weekday = "一二三四五六日".find(value[-1])
        if weekday < 0:
            weekday = 6
        delta = weekday - start.weekday()
        if value.startswith("下") or (delta < 0 and not value.startswith(("本", "这"))):
            delta += 7
        return start + timedelta(days=delta)
    if "月" in value:
        month, date = value[:-1].split("月")
        return start.replace(month=number(month), day=number(date))
    return start


def _midnight(value):
    return value.replace(hour=0, minute=0, second=0, microsecond=0)


def _at(raw, start, *, end=False, context=None):
    """还原时刻。仅在有明确晚间语境时把后续的“六点半”读成傍晚。"""
    if DELTA.fullmatch(raw):
        return when(raw, start.timestamp(), start.tzinfo)
    date = re.match(_DATE, raw)
    day = _day(date[0], start) if date else start
    clock = raw[date.end() :] if date else raw
    if not clock:
        return (_midnight(day) + timedelta(days=int(end))).timestamp()
    mark = CLOCK.fullmatch(clock)
    if not mark:
        raise Unclear(_AMBIGUOUS)
    if context and not date:
        day = context
        if (
            not mark["period"]
            and context.hour >= 12
            and not mark["hour"].startswith("0")
            and 0 < number(mark["hour"]) < 12
        ):
            clock = "下午" + clock
    value = when(clock, day.timestamp(), start.tzinfo)
    if value is None:
        raise Unclear(_AMBIGUOUS)
    return value


def _event_time(raw, start, anchor):
    # “明天下午五点再告诉大家晚上六点开饭”中，晚上六点承接送达的日期。
    return _at(raw, start if re.match(_DATE, raw) else anchor)


def _window(body, start, anchor, model, cutoff):
    times = [_event_time(t[0], start, anchor) for t in re.finditer(_STAMP, body)]
    if cutoff:
        return _at(cutoff, start, end=True)
    deadline = re.search(
        rf"({_STAMP})(?:之)?前(?!后)|(?:截止到?|截至|有效至)({_STAMP}|{_DATE})", body
    )
    if deadline:
        raw = deadline[1] or deadline[2]
        return _at(raw, start if re.match(_DATE, raw) else anchor, end=True)
    if re.search(r"每天|每周|每晚|每个星期|长期|永远|一直有效|从.{1,8}(?:开始|起)", body):
        return None
    days = {m[0]: _day(m[0], start) for m in re.finditer(_DATE, body)}
    if days:
        # 原话里同时出现多个日期时，让模型确定哪个日期关系到事项。
        # 只接收原话中的整段日期。离线时取最晚一天，避免提前丢信。
        hint = model.get("date")
        if isinstance(hint, str) and hint in body:
            date = re.fullmatch(rf"({_DATE}){_PERIOD}?", hint)
            if date and date[1] in days:
                return (_midnight(days[date[1]]) + timedelta(days=1)).timestamp()
        return (_midnight(max(days.values())) + timedelta(days=1)).timestamp()
    if times or re.search(r"今晚|明晚|今早|明早|上午|下午|傍晚|晚上|中午|早上", body):
        last = max(times, default=anchor.timestamp())
        end_day = datetime.fromtimestamp(last, start.tzinfo)
        return (_midnight(end_day) + timedelta(days=1)).timestamp()
    return None


def _broadcast(value, body, start, anchor):
    if not value:
        return None
    events = list(re.finditer(_STAMP, body))
    ref = None
    if len(events) == 1:
        raw = events[0][0]
        ref = datetime.fromtimestamp(_event_time(raw, start, anchor), start.tzinfo)
        # “今天六点开饭”若早六点已过，且今天仍有唯一将来的六点，可回指傍晚。
        if (
            ref.date() == start.date()
            and ref <= start
            and 0 < ref.hour < 12
            and re.fullmatch(rf"(?:今天|今日|今儿)?{NUM}点(?:半|钟)?", raw)
            and ref + timedelta(hours=12) > start
            and not re.search("早餐|早饭|早起|早班", body)
        ):
            ref += timedelta(hours=12)
    if not re.fullmatch(_STAMP, value):
        if not ref:
            raise Unclear("要在几点提醒大家呢？请把事情和播报时间一起说。")
        if value.startswith("提前"):
            seconds = when(value[2:] + "后", 0, start.tzinfo)
            if not seconds:
                raise Unclear(_AMBIGUOUS)
            return ref.timestamp() - seconds
        return ref.timestamp()
    if len(events) > 1 and re.fullmatch(_HOUR, value) and not re.match(_PERIOD, value):
        raise Unclear(_AMBIGUOUS)
    if not ref and not re.match(_DATE, value) and not DELTA.fullmatch(value):
        days = {_day(m[0], start) for m in re.finditer(_DATE, body)}
        if len(days) > 1:
            raise Unclear(_AMBIGUOUS)
        ref = _midnight(next(iter(days), anchor))
    return _at(value, start, context=ref)


def follow_up(text):
    """只认完整的追加广播指令。带新事项的定时指令继续走正常路径。"""
    s = clean(text)
    m = _AGAIN.fullmatch(s)
    if m and re.search("再|一次|一遍|到点|提前|到时候", s):
        return m["time"]


def additional_time(text, body, created, available, now, zone):
    stamp = follow_up(text)
    if not stamp:
        raise Unclear(_AMBIGUOUS)
    try:
        if DELTA.fullmatch(stamp):
            return when(stamp, now, zone)
        return _broadcast(
            stamp,
            body,
            datetime.fromtimestamp(created, zone),
            datetime.fromtimestamp(available, zone),
        )
    except (ValueError, OverflowError, TypeError):
        raise Unclear(_AMBIGUOUS) from None


def _split(body):
    """只允许同一件事附加一次明确广播。不把第二件事吞进第一条。"""
    body = re.sub(rf"^(?:说|就是说){_GAP}", "", body)
    body = re.sub(rf"^(?:请)?(?:提醒|通知)(?:一下)?{_GROUP}{_GAP}", "", body)
    cutoff = _CUTOFF.search(body)
    if cutoff:
        body = body[: cutoff.start()].rstrip(PUNCT)
    again = _AGAIN.search(body)
    if again:
        body = body[: again.start()].rstrip(PUNCT)
        if re.search(
            r"(?:不要|不用|不必|别|无需|禁止|不需要|不想|取消|先不)(?:再|在|到|于|帮我)*$", body
        ):
            raise Unclear("请只说要转告的事，或明确说明需要广播的时间。")
    if not body or re.search(
        r"^(?:算了|取消|撤销|不用了|不要了|别发了|说什么|留什么|什么|有留言吗|了|了?吗|了吗呀)$"
        r"|[,。; ](?:算了|取消|撤销|不用了|不要了|别发了)(?:吧)?$|算了(?:吧)?$"
        r"|除了|(?:别|不要|不许|不能|不想)(?:再)?(?:让|跟|给|向|和|通知|转告).{1,12}(?:说|讲|发|知道|听|留|传)"
        r"|(?:别|不要|不许|不能|不想)(?:再)?(?:通知|转告)|取消(?:通知|群发|转告|留言)"
        r"|除了?.{1,10}(?:以外|之外)|(?:别|不要)(?:再)?(?:告诉|发给)|仅限|只发给|只告诉|只让"
        r"|(?:给我?自己|给我|帮我)(?:单独)?(?:记|存)(?:下|一|个|条)|私人备忘|个人备忘"
        r"|(?:提醒|通知|叫|喊)(?:一下)?(?:我|家人|大家|全家|所有人|全体)"
        r"|再(?:提醒|广播|播报|通知|喊|叫)|(?:取消|不要|不用|别)(?:再)?(?:广播|转告|发|提醒)"
        r"|给.{1,12}(?:留言|捎话|传话)|(?:另[外一]|顺便|然后|还要|再帮我|同时|并且).{0,8}"
        r"(?:记录|记住|记下|记一|提醒|通知|告诉|发给|转告|保存|设置|存入|查一下|添加)"
        r"|[,。; ](?:帮我|请)?(?:记住|记录一下|记下|记一下|提醒|通知|转告|告诉|设置|存入|帮我查)",
        body,
    ):
        raise Unclear("请只说一件要转告大家的事。如需再广播，请说明时间。")
    return (
        body,
        again["time"] if again else None,
        (cutoff["end"] or cutoff["stop"]) if cutoff else None,
    )


def parse(text, now, zone, extract=None):
    """未匹配全家留言时交还原有的分类流程，不调用模型。"""
    s = clean(text)
    head = _HEAD.match(s)
    if not head:
        return None
    if len(s) > 600 or contains_secret(s):
        raise Unclear("请说简短的留言，不要包含密码。")
    body = s[head.end() :].strip(PUNCT)
    # “七点提醒大家吃饭”和“提醒大家七点吃饭”仍是普通公共计时。
    # “通知大家七点吃饭”说的是事件时间，“七点通知大家”指定了播报时间。
    if (head["alert"] and (head["start"] or re.match(_STAMP, body))) or (
        head["notify"] and head["start"]
    ):
        return None

    body, broadcast, cutoff = _split(body)
    start = datetime.fromtimestamp(now, zone)
    try:
        available = _at(head["start"], start) if head["start"] else None
        if (
            head["start"]
            and re.fullmatch(_DATE, head["start"])
            and available == _midnight(start).timestamp()
        ):
            available = None
        anchor = datetime.fromtimestamp(available, zone) if available else start
        due = _broadcast(broadcast, body, start, anchor)
        if (available is not None and available <= now) or (due is not None and due <= now):
            raise Unclear("这个时间已经过了，请再说一次要转告的事和新的时间。")
        if available is not None and due is not None and due < available:
            raise Unclear("广播时间比开始转告还早，请确认这两个时间再说一次。")
        model = {}
        if callable(extract):
            try:
                result = extract(text)
                if isinstance(result, dict) and result.get("action") == "family":
                    model = result
            except (OSError, RuntimeError, ValueError, TypeError, OverflowError):
                pass
        expiry = _window(body, start, anchor, model, cutoff)
        if expiry is not None and expiry <= max(available or now, due or now, now):
            raise Unclear("这条留言的有效时间和送达时间有冲突，请再说一次。")
        return dict(action="family", text=body, expiry=expiry, due=due, available=available)
    except Unclear:
        raise
    except (ValueError, OverflowError, TypeError):
        raise Unclear(_AMBIGUOUS) from None
