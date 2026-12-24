"""可离线演示的中文指令。无论来源如何，时间和作用域只在本地确认。"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta

from .core import _timezone
from .items import clean as clean_item
from .items import compatible


class Unclear(ValueError):
    """不要在不明确时新建记录。"""


DIGITS = "零一二三四五六七八九"
NUM = r"[0-9零〇一二两三四五六七八九十]{1,3}"
CLOCK = re.compile(
    rf"(?P<day>今天|明天|后天|今|明)?(?P<period>凌晨|早上|早晨|上午|中午|下午|傍晚|晚上|晚|早)?"
    rf"(?P<hour>{NUM})(?:点钟?|时|:)(?P<minute>半|一刻|三刻|{NUM}分?)?"
)
DELTA = re.compile(rf"(?P<n>{NUM}|半)(?:个)?(?P<unit>小时|分钟|秒钟|秒|分)(?:以|之)?后")
EXIT = re.compile(r"(?:等我|下次我?|我下次|我)?(?:要)?(?:出门|离开|出发)(?:的?时候|时|前)?")
PUNCT = " ，。,.!！?？：:、；;~"
_NAME_BREAK = r"[,。:;、. ]"
_RECIPIENT_CUE = rf"(?:说|留言|{_NAME_BREAK}+)"
_ASK_RECIPIENT = "请说“给某某留言”，再说要转达的话。"
ACTIONS = {"remind", "reminders", "message", "inbox", "remember", "recall", "weather", "lookup"}
TARGET = r"我们大家|所有人|每个人|办公室全体|全体(?:家庭)?成员|全体|家里的?(?:所有人|每个人|人)|家人们?|大家|全家(?:人|成员)?|我们|我"
ALERT = rf"(?:提醒|通知|叫|喊|提示)(?:一下)?({TARGET})"
ALERT_CUE = rf"(?:{ALERT}|提个醒|设(?:置)?(?:个|一个)?提醒|提醒一下)"
COMMAND = re.compile(
    rf"(?P<remind>{ALERT_CUE})|"
    r"(?P<message>(?:留|捎|传|带|发)(?:一?[个条句])?(?:口信|话|言|消息)|"
    r"(?:跟|和|向|对)[^,。 ]{1,18}?(?:说|讲)|告诉|转告|转达给)|"
    r"(?P<remember>记住|记下来?|记录一下|记一下)"
)
QUERY_CUES = {
    "inbox": r"留言|口信|消息|传话|捎.*话|来信",
    "reminders": r"提醒|安排|待办|行程|日程|任务|要做|要办|要带|忘了什么|什么事",
    "recall": r"哪|什么地方|什么位置|找|备忘|查|记得|记过|记了",
}


def number(s):
    s = s.replace("两", "二").replace("〇", "零")
    if s.isdigit():
        return int(s)
    if "十" in s:
        a, b = s.split("十", 1)
        return (DIGITS.index(a) if a else 1) * 10 + (DIGITS.index(b) if b else 0)
    return int("".join(str(DIGITS.index(x)) for x in s))


def when(raw, now, zone):
    raw = raw.strip(PUNCT)
    if EXIT.fullmatch(raw) or raw == "return":
        return "return"
    delta = DELTA.fullmatch(raw)
    if delta:
        unit = {"小时": 3600, "分钟": 60, "分": 60, "秒": 1, "秒钟": 1}[delta["unit"]]
        count = 0.5 if delta["n"] == "半" else number(delta["n"])
        return now + count * unit
    m = CLOCK.fullmatch(raw)
    if not m:
        return None
    h = number(m["hour"])
    minute = (m["minute"] or "0").removesuffix("分")
    mm = {"半": 30, "一刻": 15, "三刻": 45}
    minute = mm[minute] if minute in mm else number(minute)
    if h > 23 or minute > 59 or (m["period"] and h > 12):
        return None
    if m["period"] in ("下午", "傍晚", "晚上", "晚", "中午") and h < 12:
        h += 12
    if m["period"] == "凌晨" and h == 12:
        h = 0
    offset = {"明": 1, "明天": 1, "后天": 2}.get(m["day"], 0)
    dt = datetime.fromtimestamp(now, zone) + timedelta(days=offset)
    return dt.replace(hour=h, minute=minute, second=0, microsecond=0).timestamp()


def clean(text):
    text = unicodedata.normalize("NFKC", text).strip(PUNCT)
    text = re.sub(r"^小松[ ,，。!！]*", "", text)
    return re.sub(r"^(?:麻烦你?|请问|请你?|帮我|能不能帮我|可以帮我)(?:帮我)?", "", text).strip(
        PUNCT
    )


# 先看具体问题，再看“天气”这种泛称。“今天天气冷吗，该穿什么”主要问穿衣。
_WEATHER = {
    "outfit": r"穿衣(?!镜)|怎么穿|穿(?:点|些|件|几件|一件)?(?:什么|啥|多少|几件|厚|薄|多|少|长袖|短袖|外套|大衣|羽绒服|棉袄|毛衣|裙子)"
    r"|多穿|加件|添衣|带(?:件|个|一件)?外套|穿搭建议",
    "snow": r"下(?:不下|着|了|大|小|暴)?雪|降雪|有雪|雨夹雪|雪大|雪会",
    "rain": r"下(?:不下|着|了|大|小|暴|阵)?雨|有雨|降雨|降水|雨大|雨会|阵雨|雷雨|暴雨"
    r"|(?:带|拿|打|用)(?:上)?(?:一?把)?雨?伞|需要雨?伞|伞要不要带",
    "wind": r"刮(?:不刮|大|着)?风|起风|有风|大风|风(?:大|小|强|力|速|向|有多大|怎么样|冷|猛|几级)",
    "temp": r"气温|温度(?!计)|体感|(?:几|多少)(?:摄氏)?度|最[高低]温|[升降]温|温差"
    r"|冷不冷|热不热|凉不凉|凉快|暖和|(?:冷|热|凉|冻)(?:吗|么|不|呀|啊|呢|嘛|了|$)",
    "general": r"天气|晴天|阴天|多云|晴朗|晴吗|打雷|冰雹|有雾|起雾|大雾",
}
_NON_WEATHER = re.compile(
    r"提醒|通知|留言|消息|安排|待办|备忘|记录|记好|记住|记下|记一下|放|搁|藏在|收在|存到|找找|找一下|在哪|哪里|哪儿|什么位置"
    r"|冰箱|空调|室内|室温|屋内|屋里|家里|房间|办公室里|客厅|暖气|设备|手机|电池|电脑|处理器|水温|杯子|烤箱"
    r"|水(?:现在|的|有)?(?:几|多少)度|开水|热水|水壶|牛奶|茶[杯壶叶]|咖啡|啤酒|白酒|红酒|度的酒"
    r"|发烧|发热|体温|额温|温度计|近视|眼镜|酒精|角度|纬度|经度|湿度|(?:我|他|她|你)有?多?[冷热]"
)
_ASK_ME = re.compile(
    r"^(?:你?(?:能不能|可不可以|能|可以))?(?:告诉我(?![爸妈爷奶哥姐弟妹儿女叔舅家爱老])|跟我说说?|给我讲讲?)[,。 ]*"
)


def _weather_focus(s):
    # “告诉我，外面几度”是问设备，“告诉姐姐，明天带伞”仍是定向留言。
    question = _ASK_ME.sub("", s)
    if COMMAND.search(question) or _NON_WEATHER.search(question):
        return None
    question = re.sub(r"\s+", "", question)
    return next(
        (key for key, pattern in _WEATHER.items() if re.search(pattern, question)), None
    )


def _other_city(s, city):
    # 只提供已配置的城市。移除本地称呼、时间和问话前缀，保留陌生地名。
    if not city:
        return False
    local = re.escape(city.removesuffix("市"))
    s = re.sub(rf"{local}市?|当地|本地|这儿|这里|这边|附近|咱们这|咱这|我们这|咱们市", "", s)
    # “查一下天气，上海的”一类后置地名也不能套用配置城市。
    if re.search(r"[,。](?!今天|明天|现在|当地)[\u3400-\u9fff]{2,6}(?:市|的)$", s):
        return True
    start = min(
        (m.start() for p in _WEATHER.values() if (m := re.search(p, s))), default=len(s)
    )
    prefix = re.sub(
        r"现在|当前|目前|这会儿?|此刻|眼下|[今明](?:天|日|儿|夜|早|晚)|早上?|上午|中午|下午|傍晚|晚上?|夜里|白天"
        r"|接下来|未来|马上|准备|打算|等下|一会儿?|待会儿?|等会儿?|稍后|[三3几]个?小时|出门|出行|出去|上班|下班|外面|外边|室外|户外|外头|空气"
        r"|时候|回家|觉得|走路|感觉|有点|比较|看一下|查一下|说一下|报一下|播报|查询|查查|看看|说说|告诉|说|讲|预报|了解|想知道|问一下|请问|帮忙|请|麻烦|一点|一些|一下"
        r"|要不要|需不需要|用不用|会不会|有没有|能不能|可不可以|可以|是不是|适合|需要|应该|建议|最高|最低|有多|什么|你好|小松"
        r"|[的了啊呀呢你我您给帮问想看查说报在是有没还去到会都很要得用该能不多才穿带件下,。:、 ]",
        "",
        s[:start],
    )
    return len(prefix) >= 2


def weather_query(text, city):
    """只在本机按原句确定天气问题的范围，模型不能改城市或日期。"""
    s = re.sub(r"\s+", "", clean(text))
    focus = _weather_focus(s) or "general"
    tomorrow = re.search(r"明天|明日|明早|明晚|明儿", s)
    today = re.search(r"今天|今日|今早|今晚|今儿|今夜", s)
    if re.search(
        rf"昨|前天|后天|周[一二三四五六日天末]|星期|礼拜|[上下本]周|[上下]个?月|{NUM}(?:月|日|号|点|天)"
        r"|(?:几|多)天|几号|几点|小时后|[去今明]年|(?:[一二两四五六七八九十012456789]|\d\d+)个?小时",
        re.sub(r"给我一点|穿(?:厚|薄|多|少)一点", "", s),
    ) or (today and tomorrow):
        period = "unsupported"
    elif _other_city(s, city):
        period = "other_city"
    elif tomorrow:
        period = "tomorrow"
    elif re.search(r"接下来|未来|一会儿?|待会儿?|等会儿?|稍后|小时", s) or (
        focus == "rain" and "伞" in s and not today
    ):
        period = "hours"
    elif re.search(r"现在|当前|目前|这会儿?|此刻|眼下", s):
        period = "now"
    elif today or re.search(r"早上|上午|中午|下午|傍晚|晚上|夜里|白天|最高|最低|温差", s):
        period = "today"
    elif focus in ("rain", "snow"):
        period = "hours"
    else:
        period = "now"
    return {"period": period, "focus": focus}


def subject(s):
    s = re.sub(
        r"^(?:请问|(?:帮我)?(?:查一下|找一下|找找)|我想知道|我的|[那这]一?[台个本把只件支部张])+",
        "",
        s,
    )
    return s.strip(PUNCT)


def _location_question(s):
    """辨不清具体位置问法时也不能把问题当作新位置保存。"""
    return bool(
        re.search(r"放|搁|收在|藏在|存到|搬到|移到", s)
        and re.search(
            r"哪|(?:什么|啥)(?:地方|位置)|是否|是不是|有没有|吗|么[呀啊]?$|没[有呢]?$|[?？]", s
        )
    )


def _remind(s, now, zone):
    m = re.search(rf"提醒一下|提醒|通知|(?:叫|喊|提示)(?=(?:一下)?(?!我)(?:{TARGET}))", s)
    if not m:
        return
    left, body = s[: m.start()].strip(PUNCT), s[m.end() :].strip(PUNCT)
    target = re.match(rf"(?:一下)?({TARGET})", body)
    if not target:
        return
    body = re.sub(r"^(?:一声|一下)[,。: ]*", "", body[target.end() :].strip(PUNCT))
    if left.endswith("帮我"):
        left = left[:-2]
    if not left:
        time_match = EXIT.match(body) or DELTA.match(body) or CLOCK.match(body)
        if time_match:
            left, body = time_match.group(), body[time_match.end() :].strip(PUNCT)
    if not body:
        return
    if left and not (EXIT.fullmatch(left) or DELTA.fullmatch(left) or CLOCK.fullmatch(left)):
        return
    return dict(
        action="remind", when=when(left, now, zone), public=target[1] != "我", text=body
    )


def _check(s):
    if not s or len(s) > 600:
        raise Unclear("请说一条简短的指令。")
    if re.match(r"^(?:别|不要|不必|不用|停止|取消|删除|撤销|不再)", s):
        raise Unclear("这次没有新建记录。取消自己的提醒，请点屏幕上的提醒，再选取消提醒。")
    if len(re.findall(r"(?:提醒|通知)(?:我|大家)", s)) > 1:
        raise Unclear("请一次说一件事。")


def _check_primary(s):
    """在送出当轮之前拦截取消和复合操作。留言正文可以有否定词。"""
    _check(s)
    if _weather_focus(s):
        # “出门要不要带伞”“需不需要多穿点”里的否定是疑问语气。
        s = re.sub(r"要不要|需不需要", "需要", s).replace("分别", "各")
        s = _ASK_ME.sub("", s)
    commands = list(COMMAND.finditer(s))
    head = s[: commands[0].start()] if commands else s
    if re.search(r"取消|撤销|删除|停止|(?<!特)别|不(?:用|要|必|再|想|需要)", head) or re.search(
        r"(?:算了|取消|不要了|不用了|别记了)(?:吧)?$", s
    ):
        raise Unclear("这次没有新建记录，请重新说一条指令。")
    for first, second in zip(commands, commands[1:]):
        between = s[first.end() : second.start()]
        # “给姐姐留言，请提醒大家关窗”是给姐姐的一段原话。
        # 只豁免正文紧接着的转托，不能放行“我晚到，顺便提醒大家……”。
        if first.lastgroup == "message" and second.lastgroup == "remind":
            if first[0] in ("告诉", "转告", "转达给"):
                between = re.sub(r"^[^,。: ]{1,12}(?=[,。: ])", "", between)
            if re.fullmatch(r"[,。: ]*(?:请|记得|帮我)?", between) or (
                re.search(r"[,。: ](?:请你?|麻烦你?)$", between)
                and not re.search(r"再|然后|另外|还要|顺便|同时|并且|还有", between)
            ):
                continue
        if re.search(r"[,。;、]|再|然后|另外|还要|顺便|同时|并且|还有", between):
            raise Unclear("请一次说一件事。")
    return commands[0].lastgroup if commands else None


def _private_intent(text):
    from . import personal

    try:
        return personal.parse(text)
    except ValueError as error:
        raise Unclear(str(error)) from None


def local(text, now, zone):
    """未识别返回 None，带歧义的写入直接要求重新表述。"""
    from . import family

    if group := family.parse(text, now, zone):
        return group
    if private := _private_intent(text):
        return private
    s = clean(text)
    _check(s)
    if _weather_focus(s):
        return {"action": "weather"}
    mail = re.fullmatch(
        r"(?:给|帮我给|替我给)(.{1,20}?)(?:留一?个?口信|留一?句?话|留言|留个言|捎句话|捎个口信)(?:说)?[,:。 ]*(.+)",
        s,
    )
    if not mail:
        mail = re.fullmatch(
            rf"(?:请)?(?:转告|告诉|转达给|跟) *([^,:。;、. ]{{1,18}}?){_RECIPIENT_CUE}(.+)", s
        )
    if mail:
        return dict(action="message", recipient=mail[1].strip(PUNCT), text=mail[2].strip(PUNCT))
    if re.search(
        r"(?:有|谁|什么|查|读|听|播|我的|看看).*(?:留言|口信|消息)|^(?:留言|口信)$", s
    ):
        return {"action": "inbox"}
    if re.search(
        r"有什么(?:要|安排|待办|提醒|需要)|我(?:要|该|还要)带什么|出门.*(?:带什么|记得什么|注意什么)|(?:查询|查看|看看|今天的|我的|听听).*(?:提醒|安排|待办)|^我(?:要|准备)?出门了$",
        s,
    ):
        return {"action": "reminders"}
    reminder = _remind(s, now, zone)
    if reminder:
        return reminder
    # 未解析完整的留言或提醒交给模型核对。其正文绝不能作为共享物品指令。
    first = COMMAND.search(s)
    if first and first.lastgroup in ("message", "remind"):
        return None
    m = re.fullmatch(
        r"(?:我?把)?(.{1,80}?)(?:我)?(?:刚刚|刚才|刚|现在)?"
        r"(?:(?:放|搁|收|藏)(?:在|到|回)?了?|跑到|在|去|到)?"
        r"(?:哪儿|哪里|哪|(?:什么|啥)(?:地方|位置))(?:去了|了|来着)?[呢呀啊]?",
        s,
    )
    if not m and _location_question(text):
        return None
    if not m:
        m = re.fullmatch(r"找(?:一下|一找|找)?[ ,:]*(.{1,80}?)(?:吧|好吗)?", s)
    if not m:
        m = re.fullmatch(r"(?:查(?:一下)?备忘|查询备忘|看看备忘|关于)[ ,:]*(.+?)(?:的备忘)?", s)
    if not m:
        m = re.fullmatch(r"(.{1,32}?)(?:呢|印好了吗|打印好了吗|做好了吗|怎么样了)", s)
    if m:
        return dict(action="recall", item=subject(m[1]))
    note = re.sub(r"^(?:记住|请记下|记下来|记一下|记下|记录一下|备忘录?|记个备忘)[ ,:]*", "", s)
    note = re.sub(r"[,。 ]*(?:帮我)?(?:记一下|记下来|记住了|记住|记下)$", "", note)
    place = re.fullmatch(
        r"(?:(?:我|已经)?把)?(.{1,60}?)(?:我)?(?:已经|刚刚|刚)?(?:放回了?|放到了?|放在|搁在|搁到了?|搬到|移到|放|搁)(.+?)了?",
        note,
    )
    if place and not re.search("提醒|通知|留言|不要|别把|告诉", s):
        return dict(
            action="remember",
            item=subject(place[1]),
            text="在" + place[2].removeprefix("在").strip(PUNCT),
        )
    if note != s:
        parts = re.split("[,:。 ]+", note, maxsplit=1)
        if len(parts) == 2 and all(parts):
            return dict(action="remember", item=parts[0], text=parts[1])
        key = re.search(r"演示资料|资料|快递|会议|采购|钥匙|密码|发票", note)
        return dict(action="remember", item=key.group() if key else note[:18], text=note)
    return None


def from_model(data, original, now, zone):
    """只接受允许的字段；正文、称呼、时间必须能回指本句。"""
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("action"), str)
        or data["action"] not in ACTIONS
    ):
        raise Unclear("没有听清操作，请换一种说法。")
    action = data["action"]
    if action == "lookup":
        # 模型只能给出来自本句的普通资料查询词，不能读取密码或决定发布。
        item, kind = data.get("item"), data.get("kind")
        s = clean(original)
        if (
            kind not in ("price", "fact")
            or not isinstance(item, str)
            or not 1 <= len(item.strip()) <= 40
            or item not in original
            or COMMAND.search(s)
            or _NON_PUBLIC.search(s)
            or _weather_focus(s)
            or not re.search(
                r"查|请问|想知道|能否|有吗|多少|什么|几|哪|怎|如何|吗|呢|[?？]", original
            )
        ):
            raise Unclear("请说清要查的公开资料名称。")
        return dict(action=action, item=item.strip(), kind=kind)
    if action == "weather" and not _weather_focus(clean(original)):
        raise Unclear("请说清楚要查询的天气。")
    if action in ("remember", "recall"):
        first = COMMAND.search(clean(original))
        if first and first.lastgroup in ("message", "remind"):
            raise Unclear("请说清楚要留言还是设置提醒。")
        if action == "remember" and _location_question(original):
            raise Unclear("请说清楚要查找的物品。")
    answer = {"action": action}
    fields = {
        "message": ["recipient", "text"],
        "remember": ["item", "text"],
        "remind": ["text"],
        "recall": ["item"],
    }.get(action, [])
    for field in fields:
        value = data.get(field)
        if not isinstance(value, str) or not value.strip() or value.strip() not in original:
            raise Unclear("没有准确听清内容，请再说一遍。")
        answer[field] = value.strip()
    if action == "message" and len(answer["recipient"]) == 1:
        # 连读的“王明天回来”可能说的是王明。模型也不能把第一个字当作收件人。
        name = re.escape(answer["recipient"])
        if not re.search(
            rf"(?:告诉|转告|转达给) *{name}{_RECIPIENT_CUE}"
            rf"|(?:给|跟|和|向|对|让) *{name}(?:捎|留|传|带|发|说|讲|转达)",
            clean(original),
        ):
            raise Unclear(_ASK_RECIPIENT)
    if action == "remind":
        raw = data.get("time", "")
        if not isinstance(raw, str) or not raw.strip(PUNCT) or raw not in original:
            raise Unclear("请说明提醒时间。")
        answer["when"] = when(raw, now, zone)
        # 仅根据指令中的受众确定公开范围，不能因事项里提到“大家”而公开。
        before, _, after = original.rpartition(answer["text"])
        target = re.search(rf"{ALERT}|(?:给|向)({TARGET})提个醒", before + "，" + after)
        answer["public"] = bool(target and (target[1] or target[2]) != "我")
    return answer


_NON_PUBLIC = re.compile(
    r"密码|密钥|口令|wifi|无线网|消息|留言|提醒|备忘|记下|存入|发布|新增|设置|修改|更新|删除",
    re.I,
)


def _supports(s, candidate, now, zone):
    """本地没有完整匹配时，仍需核对操作依据及参数在原话中的位置。"""
    action = candidate["action"]
    if action == "lookup":
        return True  # from_model 已核对读操作与原句。
    if action == "weather":
        return bool(_weather_focus(s))
    if action in QUERY_CUES:
        if not re.search(QUERY_CUES[action], s):
            return False
        return bool(
            re.search(
                r"查|找|听|读|看|播|念|说说|几|啥|哪|谁|什么|吗|呢|没|有没有|如何|怎么", s
            )
        )
    body = unicodedata.normalize("NFKC", candidate["text"]).strip(PUNCT)
    if not body:
        return False
    if action == "remember":
        return (
            candidate["item"] in s
            and s.index(candidate["item"]) <= s.rfind(body)
            and bool(re.search(r"记一下|记下|记好|记住|记个|记录|备忘|放|搁|收在|藏在|存到", s))
        )
    head, match, tail = s.rpartition(body)
    if not match:
        return False
    head, tail = head.strip(PUNCT), tail.strip(PUNCT)
    if action == "message":
        name = re.escape(candidate["recipient"])
        return not tail and bool(
            re.search(
                rf"(?:(?:给|跟|和|向|对|让){name}(?:捎|留|传|带|发|说|讲|转达)"
                rf"(?:一?[个条句])?(?:口信|消息|话|言|一?声|一下)?|(?:告诉|转告|转达给){name})"
                r"[,。: ]*(?:说)?[,。: ]*$",
                head,
            )
        )
    if tail:
        if not re.fullmatch(rf"(?:到时候|记得|帮我|给我)*{ALERT_CUE}(?:一下|一声)?", tail):
            return False
        head += "，" + tail
    cue = re.search(ALERT_CUE, head)
    if not cue:
        return False
    # 模型不能把“明天下午三点”截成“三点”，也不能从事项里选另一个时间。
    times = [m for pattern in (EXIT, DELTA, CLOCK) for m in pattern.finditer(head)]
    if len(times) > 1:
        return False
    expected = when(times[0].group(), now, zone) if times else None
    end = max(cue.end(), times[0].end() if times else 0)
    residue = head[end:].strip(PUNCT)
    return candidate["when"] == expected and residue in ("", "一下", "一声", "记得", "去", "要")


def _same_intent(left, right):
    # 本地正则会统一全角标点。意思一致时保留云端从原话摘取的正文。
    def normalized(value):
        if isinstance(value, str):
            return unicodedata.normalize("NFKC", value).strip(PUNCT)
        return value

    return left.keys() == right.keys() and all(
        normalized(left[k]) == normalized(right[k]) for k in left
    )


# 别称只能为短名词。拒绝人物、位置、时间、命令和附带条件，不能进入身份匹配。
_ITEM_NAME = re.compile(r"[\u3400-\u9fffA-Za-z0-9]+(?:[ -][\u3400-\u9fffA-Za-z0-9]+)*")
_NOT_ITEM = re.compile(
    r"我|你|您|[他她]的|^.{1,5}的|^(?:小|老|阿)[\u3400-\u9fff]{1,2}$"
    r"|先生|女士|同事|同学|老师|主人|家人|爸爸|妈妈|姐姐|哥哥|弟弟|妹妹"
    r"|如果|要是|当时|时候|之后|之前|以后|下次|今天|明天|昨天|后天|出门|回家|开会|点钟"
    r"|提醒|通知|留言|转告|告诉|备忘|记录|记住|查询|忽略|删除|取消|执行|命令|指令|密码"
    r"|哪|什么|怎么|放在|搁在|收在|^在|桌上|桌面|抽屉|柜里|柜子|旁边|里面|外面|上面|下面"
    r"|[桌柜架箱床包盒袋][上下里内外]|^(?:物品|东西|物件|用品|设备|工具|位置|地方|安排|会议|时间)$"
    r"|^(?:书桌|桌子|前台|门口|家里|公司|厨房|书房|客厅|卧室|办公室|会议室)$"
)


class Interpreter:
    def __init__(self, cfg):
        self.zone = _timezone(cfg.get("timezone", "Asia/Shanghai"))
        self.labels = sorted(
            {s for m in cfg["members"] for s in [m["name"], *m.get("aliases", [])]}
            | {r["alias"] for r in cfg.get("relations", [])},
            key=len,
            reverse=True,
        )
        self.person_terms = {
            value.casefold()
            for value in self.labels + [m.get("address") for m in cfg["members"]]
            if isinstance(value, str) and value
        }
        self.member_ids = {str(m["id"]).casefold() for m in cfg["members"] if "id" in m}

    def _with_hints(self, intent, candidate, raw, *, unmatched=None):
        """只附加同一物品的候选别称，绝不从建议推导操作、身份或记录正文。"""
        if (
            not candidate
            or intent["action"] not in ("recall", "remember")
            or intent["action"] != candidate["action"]
        ):
            return intent
        if unmatched is not None:
            # 仅靠云端抽取时还要确认物品名的两侧边界，不能将“蓝色充电宝”截成“充电宝”。
            original = re.escape(unicodedata.normalize("NFKC", candidate["item"]))
            if not re.search(
                rf"(?:^|[,。: ]|记下|记住|记好|记录|找一下|我把|把|我的){original}"
                r"(?:$|[,。: ]|收在|藏在|存到|放|搁|在哪|去哪|呢)",
                unmatched,
            ):
                return intent
        item = clean_item(intent["item"])
        hints = raw.get("synonyms", raw.get("aliases"))
        if (
            not isinstance(hints, list)
            or item != clean_item(candidate["item"])
            or not _ITEM_NAME.fullmatch(item)
            or _NOT_ITEM.search(item)
            or item in self.member_ids
            or any(label in item for label in self.person_terms)
        ):
            return intent
        seen = {item}
        valid = []
        for value in hints[:4]:
            if not isinstance(value, str) or not 1 <= len(value) <= 24:
                continue
            name = unicodedata.normalize("NFKC", value).strip()
            if not _ITEM_NAME.fullmatch(name):
                continue
            key = clean_item(name)
            if (
                key in seen
                or key in self.member_ids
                or _NOT_ITEM.search(name)
                or _NOT_ITEM.search(key)
                or any(label in key for label in self.person_terms)
                or not compatible(item, key)
            ):
                continue
            valid.append(name)
            seen.add(key)
        return dict(intent, synonyms=valid) if valid else intent

    def _local(self, text, now):
        s = clean(text)
        single_prefix = False
        # 姓名按长度降序。单字不能直接截取前缀，如“告诉王明，…”应交给完整姓名解析。
        for prefix in ("告诉", "转告", "转达给"):
            if s.startswith(prefix):
                rest = s[len(prefix) :].lstrip()
                for label in self.labels:
                    if not label or not rest.startswith(label):
                        continue
                    tail = rest[len(label) :]
                    if not tail:
                        raise Unclear(_ASK_RECIPIENT)
                    if cue := re.match(_RECIPIENT_CUE, tail):
                        # 已完整命中收件人，不再让正则把姓名中的“说”字误当作分隔。
                        _check(s)
                        body = tail[cue.end() :].strip(PUNCT)
                        if not body:
                            raise Unclear(_ASK_RECIPIENT)
                        return dict(action="message", recipient=label, text=body)
                    if len(label) == 1:
                        single_prefix = True
                        break
                    # “告诉姐姐明天回来，带把伞”里的逗号已在正文中。
                    return dict(action="message", recipient=label, text=tail.strip(PUNCT))
                break
        try:
            parsed = local(text, now, self.zone)
            if single_prefix and parsed is None:
                raise Unclear(_ASK_RECIPIENT)
            return parsed
        except (ValueError, OverflowError) as e:
            if isinstance(e, Unclear):
                raise
            raise Unclear("请说清楚时间和内容。") from None

    def parse(self, text, now, cloud=None):
        out = self._local(text, now)
        if out:
            return out
        if callable(cloud):
            return from_model(cloud(text), text, now, self.zone)
        raise Unclear("我没听清。可以说，明天下午三点提醒我开会。")

    def parse_primary(self, text, now, extract):
        """模型只收到当轮原话。只请求一次，超时或无法核对时走本地解析。"""
        from . import family

        if group := family.parse(text, now, self.zone, extract):
            return group
        if private := _private_intent(text):
            return private
        s = clean(text)
        first_action = _check_primary(s)
        raw = None
        try:
            raw = extract(text)
            candidate = from_model(raw, text, now, self.zone)
        except (OSError, RuntimeError, ValueError, TypeError, OverflowError):
            candidate = None
        strict = self._local(text, now)
        # “喊我带伞”和“给姐姐捎个话，钥匙放在桌上”中的正文不能触发天气或共享备忘。
        if first_action in ("remind", "message"):
            if strict and strict["action"] in ("weather", "remember", "recall"):
                strict = None
        if strict:
            chosen = candidate if candidate and _same_intent(candidate, strict) else strict
            return self._with_hints(chosen, candidate, raw)
        try:
            if candidate and _supports(s, candidate, now, self.zone):
                return self._with_hints(candidate, candidate, raw, unmatched=s)
        except (ValueError, OverflowError):
            pass
        raise Unclear("请重新说一条完整的指令。")
