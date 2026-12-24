"""按记录日确定所指日期，按收听日表达。仅处理有明确日历含义的词。"""

from datetime import date, datetime, timedelta
import re
from unicodedata import normalize


_DAYS = {"前": -2, "昨": -1, "今": 0, "明": 1, "后": 2, "大前": -3, "大后": 3}
_LABEL = {-2: "前天", -1: "昨天", 0: "今天", 1: "明天", 2: "后天"}
_DAY = r"大?[前后]天|[昨今明](?:天|日|儿个?|早|晚|夜)"
_WEEK = r"(?P<week>上|这|本|下)个?(?:周|星期|礼拜)(?P<weekday>[一二三四五六日天])"
# 书名和明确引语按原文保留。“后天性”“明日之星”等不是日期。
_RELATIVE = re.compile(
    rf'(?P<literal>《[^》]*》|“[^”]*”|「[^」]*」|"[^"]*"|后天性|明日之星|明日黄花|今日头条)'
    rf'|(?P<day>{_DAY})|{_WEEK}'
)


def _offset(token):
    return _DAYS[token[:2] if token.startswith("大") else token[0]]


def _relative_day(match, then):
    if match["day"]:
        offset = _offset(match["day"])
    else:
        weeks = {"上": -1, "这": 0, "本": 0, "下": 1}[match["week"]]
        weekday = "一二三四五六日".index(match["weekday"].replace("天", "日"))
        offset = 7 * weeks + weekday - then.weekday()
    return then + timedelta(days=offset)


# 删除比朗读更保守。仅接受句首有单个明确日期、后面紧跟具体行动的简单计划。
_ABSOLUTE = re.compile(
    r"(\d{4})年(\d{1,2})月(\d{1,2})[日号]|(\d{4})([-/])(\d{1,2})\5(\d{1,2})"
)
_ACTION = re.compile(
    r"(?:凌晨|早上|早晨|上午|中午|下午|傍晚|晚上)?"
    r"(?:[0-9零一二两三四五六七八九十]{1,3}(?:点钟?|时|:)(?:半|一刻|三刻|[0-9零一二两三四五六七八九十]{1,3}分?)?)?"
    r",?(?:我(?:自己)?)?(?:还|先|打算|计划|必须|记得|别忘了)?(?:要|得|需要|准备)?"
    r"(?P<task>(?:去|取|拿|接|买|带|交|收|约了|参加|办理|提交|归还|预约|通知)\w+"
    r"|(?:开会|出差|出发|复诊|体检|还书|修车|看牙|报到|考试|面试|开庭|缴费|上课|值班)\w*)"
    r"[。.!]?"
)
_UNCERTAIN = re.compile(
    r"每|长期|永久|永远|一直|始终|定期|开始|起初|以后|今后|之后|之前|届时|将来|重复|循环|持续|"
    r"保留|保存|删除|别删|记录|日记|日常|生日|纪念日|周年|有效期|到期|截止|已经|(?<!约)了|"
    r"可能|大概|也许|如果|要是|有空|或者|改期|推迟|待定|不一定|再说|这句|原话|例句|示例|例子|"
    r"引用|书名|标题|歌词|台词|周|星期|礼拜|月底|年末|明年|下个?月|[0-9一二两三四五六七八九十]+[年月日号天晚]"
)


def planned_day(body, created, zone):
    """返回可用于定期清理的单次计划日。歧义、引文和非计划记录均返回 None。"""
    if not isinstance(body, str) or not body.isprintable() or len(body) > 500:
        return None
    text = normalize("NFKC", body).replace(" ", "")
    text = re.sub(r"^(?:我(?:自己)?)?(?:计划|打算|定于|要在)?", "", text)
    relative = _RELATIVE.match(text)
    try:
        then = datetime.fromtimestamp(created, zone).date()
        if relative and not relative["literal"]:
            target = _relative_day(relative, then)
            tail = text[relative.end():]
        elif absolute := _ABSOLUTE.match(text):
            fields = absolute.group(1, 2, 3) if absolute[1] else absolute.group(4, 6, 7)
            target = date(*map(int, fields))
            tail = text[absolute.end():]
        else:
            return None
    except (ValueError, TypeError, OSError, OverflowError):
        return None
    action = _ACTION.fullmatch(tail)
    if (not action or target < then or _RELATIVE.search(tail)
            or _UNCERTAIN.search(action["task"])):
        return None
    return target


def _label(target, current):
    days = (target - current).days
    if days in _LABEL:
        return _LABEL[days]
    year = f"{target.year}年" if target.year != current.year else ""
    return f"{year}{target.month}月{target.day}日"


def for_listener(body, created, now, zone, *, note=False):
    then = datetime.fromtimestamp(created, zone).date()
    current = datetime.fromtimestamp(now, zone).date()
    if current <= then:
        return body
    dates = []

    def substitute(match):
        if match["literal"]:
            return match[0]
        token = match["day"]
        target = _relative_day(match, then)
        dates.append(target)
        label = _label(target, current)
        if token and token[-1] in "早晚夜":
            part = "早" if token[-1] == "早" else "晚"
            return label[0] + part if label in ("今天", "明天", "昨天") else label + part + "上"
        return label

    result = _RELATIVE.sub(substitute, body)
    if note and dates and max(dates) < current:
        # 没有完成状态。即使时间已经过去，也只能描述当时记下的计划。
        if re.match(rf"^(?:我)?(?:{_DAY}|{_WEEK})", body) and not re.search(
            r"已经|已完成|去了|做了|完了|原计划|原本", body
        ):
            return "原计划是" + re.sub(r"^我", "", result)
    if note and dates:
        # 转述时去掉计划开头的第一人称，让本机直接朗读也自然。
        return re.sub(r"^我(?=大?[前后]天|[昨今明][天早晚]|[0-9]+[年月])", "", result)
    return result


def matches_day(text, query):
    """按日期查找时，“今天”也包括今早和今晚，后天与大后天分开。"""
    if not re.fullmatch(_DAY, query) or query[-1] in "早晚夜":
        return query in text
    return any(
        m["day"] and _offset(m["day"]) == _offset(query) for m in _RELATIVE.finditer(text)
    )
