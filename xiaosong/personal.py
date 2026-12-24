"""个人备忘的本地意图和存储。调用方提供当轮核验的成员编号并管理事务。"""

from __future__ import annotations

import re
import unicodedata

from .knowledge import contains_secret
from .note_dates import for_listener, matches_day

SCHEMA = """
CREATE TABLE IF NOT EXISTS personal_notes(
    id INTEGER PRIMARY KEY,
    scene TEXT NOT NULL,
    author TEXT NOT NULL,
    body TEXT NOT NULL,
    created REAL NOT NULL,
    FOREIGN KEY(scene,author) REFERENCES members(scene,member_id)
);
CREATE INDEX IF NOT EXISTS personal_notes_recent
    ON personal_notes(scene,author,created DESC,id DESC);
"""

_DENIED = "请先用已登记的人脸或声音确认本人。"
_UNCLEAR = "请说“给自己记一条”加上内容，或问“我最近有什么备忘”。"
_SECRET = "个人备忘不能保存或查询密码、验证码等敏感信息。"
_SEP = " ，,。.:：、！!？?"
_NOTE = r"(?:备忘录?|便签|笔记(?!本))"
_PRIVATE = r"(?:个人|私人|私密|私有)"
_MINE = rf"(?:(?:我自己|本人|我)的?{_PRIVATE}?|{_PRIVATE})的?{_NOTE}"
_MYSELF = r"(?:给|帮|替|为)(?:我)?自己"
_SAVE = r"(?:记下来|记录|记住|记下|记|写下|写|存下|存|新增|添加|保存)"
_ONE = r"(?:一下|一?[条个份件笔])?"
_READ = r"(?:查一下|查查|查找|查询|查看|查|搜一下|搜搜|搜索|找一下|找找|看看|看一下|读一下|读读|朗读|念一下|念念|听听|列出|打开|读|念)"
_SCOPE = re.compile(
    rf"{_MINE}|{_MYSELF}(?:{_SAVE}|留)|{_PRIVATE}(?:的)?(?:{_NOTE}|记录)|"
    rf"(?:我|自己).{{0,12}}(?:{_NOTE}|记[了过]些?什么)|"
    rf"{_READ}(?!关于|共享|公开).{{1,20}}的{_NOTE}|"
    r"私密|私人|私下|仅自己|只给我|只让我|不公开|不要公开|别公开|不要分享|仅我可见"
)
_LIST = re.compile(
    rf"(?:最近|之前|刚才|刚刚)?我(?:自己)?(?:最近|之前|刚才|刚刚)?(?:还|都)?"
    rf"(?:有(?:没有)?|记(?:录)?(?:下|过|了)|给(?:我)?自己记(?:录)?(?:下|过|了))"
    rf"(?:些|过|了)?(?:什么|哪些|啥|几条)?(?:事(?:情)?|内容|{_PRIVATE}?{_NOTE})?[呢吗啊呀]?"
)
_TOPIC = re.compile(
    rf"(?:我的|我(?:最近)?有(?:没有)?(?:什么|哪些)?|我记过|{_PRIVATE}的?|我?(?=关于|有关))"
    rf"(?:关于|有关|和)?(.{{1,100}}?)(?:相关|有关)?的{_PRIVATE}?{_NOTE}[呢吗]?"
)
_WRITE = re.compile(
    rf"^(?:我?{_MYSELF}{_SAVE}{_ONE}(?:{_MINE}|{_NOTE})?"
    rf"|(?:给我|帮我|替我)?{_SAVE}{_ONE}{_MINE}"
    rf"|(?:给我|帮我|替我){_SAVE}{_ONE}{_NOTE}"
    rf"|(?:在|往){_MINE}(?:里|中)?{_SAVE}{_ONE}"
    rf"|{_MINE}(?:里|中)?{_SAVE}{_ONE}"
    rf"|(?:私下|私密|仅给我|只给我){_SAVE}{_ONE})"
)
_AFTER = re.compile(
    rf"(.+?)[ ，,。:：、]*(?:请|麻烦你?)?(?:{_MYSELF}|私下|仅给我|只给我)"
    rf"{_SAVE}{_ONE}(?:{_PRIVATE}?{_NOTE})?[吧哦啊哈]?"
)
# “记一下”本身也可用于公开物品。只有后面的内容是本人安排才省略“给自己”。
_JOT = r"(?:帮我|给我|替我|为我)?(?:记录一下|记一下|记下来|记住|记下|记一条|记个事(?:情)?)[吧哦啊哈]?"
_DAY = (
    r"(?:今天|明天|后天|大后天|[今明][早晚]|明儿个?|"
    r"(?:下个?|这)?(?:周|星期|礼拜)[一二三四五六日天末]?|周末)"
)
_PERIOD = r"(?:凌晨|早上|早晨|上午|中午|下午|傍晚|晚上)"
_TIME = r"[0-9零一二两三四五六七八九十]{1,3}(?:点钟?|时|:)(?:半|一刻|三刻|[0-9零一二三四五六七八九十]{1,3}分?)?"
_PLAN = re.compile(
    rf"^(?:我(?:自己)?)?{_DAY}{_PERIOD}?(?:{_TIME})?"
    r"[,。:、]?(?:我(?:自己)?)?(?:还|先|打算|想|计划|必须|记得|别忘了)?"
    r"(?:要|得|去|需要|准备|约了|有个|有一场|开会|出差|出发|复诊|体检|取|接|买|带|交|还书|修车|看牙|提醒|通知)"
)
_FRAGMENT = re.compile(
    rf"(?P<who>我自己|我们|我|本人|他|她|咱们)?(?:{_DAY}{_PERIOD}?|{_PERIOD})"
    rf"(?P<clock>{_TIME})?(?P<tail>(?:我自己|我们|我|本人|他|她|咱们)?"
    r"(?:还|也|就|先|再|想|得|要|去|得去|需要|打算|计划|必须|准备|记得|别忘了|有个|有一场|约了|要把|去做){0,5})"
)
_INCOMPLETE = "只听到了时间，还没记下。请再说一遍要做的事。"


def incomplete_plan(text):
    """只拦截缺少事项的完整短句，保留提醒追问的合法时间回答。"""
    if not isinstance(text, str) or not text or len(text) > 600:
        return False
    s = re.sub(r"[,。.!?、;~…—]|(?<![0-9]):|:(?![0-9])", "", _key(text))
    s = re.sub(r"^(?:嗯|呃|啊|那个|你好|小松|请你?|麻烦你?|能不能|可以){0,8}", "", s)
    s = re.sub(r"(?:那个|这个|然后|[嗯呃啊哦呀呢吧啦哈嘛])+$", "", s)
    body = _WRITE.sub("", s, count=1)
    body = re.sub(rf"^{_JOT}|{_JOT}$", "", body).strip("嗯呃啊哦呀呢吧啦哈嘛")
    matched = _FRAGMENT.fullmatch(body)
    if not matched:
        return False
    return bool(body != s or matched["who"] or matched["tail"] or not matched["clock"])


def _spoken_plan(text):
    start = re.match(_JOT, text)
    end = re.search(rf"(?:麻烦你?|请你?)?{_JOT}$", text)
    if not start and not end:
        return None
    body = (text[start.end() :] if start else text[: end.start()]).strip(_SEP)
    compact = _key(body)
    if not _PLAN.match(compact):
        return None
    # 复合指令、询问与撤销不能落到后面的共享便签兜底分支。
    if re.search(
        r"提醒|通知|留言|转告|告诉大家|顺便|公开|取消|不记了|别记了|算了|"
        r"要不要|是不是|什么时候|几[点时]|哪里|哪儿|什么|[吗呢么]$|[?？]", compact
    ):
        raise ValueError(_UNCLEAR)
    return body


def _key(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def _topic(item):
    if not isinstance(item, str) or len(item) > 100 or not item.isprintable():
        raise ValueError("请用简短的关键词查询个人备忘。")
    if contains_secret(item):
        raise ValueError(_SECRET)
    if item and not any(c.isalnum() for c in item):
        raise ValueError(_UNCLEAR)
    return item


def _body(text):
    if not isinstance(text, str) or not text.isprintable() or not 1 <= len(text) <= 500:
        raise ValueError("请说清个人备忘的内容，最多五百字。")
    if not any(c.isalnum() for c in text):
        raise ValueError(_UNCLEAR)
    if incomplete_plan(text):
        raise ValueError(_INCOMPLETE)
    if contains_secret(text):
        raise ValueError(_SECRET)
    return text.strip()


def parse(text):
    """在价格、物品和公开备忘之前调用。含私人标记的模糊请求禁止转入公开流程。"""
    if not isinstance(text, str):
        raise ValueError(_UNCLEAR)
    if incomplete_plan(text):
        raise ValueError(_INCOMPLETE)
    s = text.strip(_SEP)
    s = re.sub(r"^(?:(?:你好)?小松(?:小松)?[ ，,。!]*)?(?:请问|麻烦你?|请你?|能不能)?", "", s)
    s = s.strip(_SEP)
    # 听写会把“给自己记一条”听成“寄一条”。仅在明确指向自己的备忘短语中纠正。
    s = re.sub(
        r"((?:给|帮|替)(?:我)?自己)寄(?=一条(?:[，,。:： ]|备忘|今天|明天|周))", r"\1记", s
    )
    compact = _key(s)
    plan = None
    if not _SCOPE.search(compact):
        plan = _spoken_plan(s)
        if not plan:
            return None
    if contains_secret(s):
        raise ValueError(_SECRET)
    if (
        not text.isprintable()
        or len(s) > 600
        or re.search(
            r"^(?:别|不要|不用|取消|删除|撤销|清空|修改|公开|分享)|(?:算了|别记了|取消|不记了)$"
            r"|(?:顺便|同时|然后|另外|并且|再)(?:公开|发布|留言|提醒|设置|记下|记住|给)",
            compact,
        )
    ):
        raise ValueError(_UNCLEAR)

    # 先识别问句，特别是“我给自己记了什么”，避免按“记”字截出一条新备忘。
    query = re.sub(rf"^(?:帮我|给我|替我)?{_READ}", "", compact).strip(_SEP)
    date_word = r"(?:大?[前后]天|[昨今明]天)"
    dated = re.fullmatch(
        rf"(?:我(?P<after>{date_word})|(?P<before>{date_word})我)"
        rf"(?:有(?:没有)?(?:哪些|什么|啥|几条)?)?的?{_PRIVATE}?{_NOTE}[呢吗呀啊]?",
        query,
    )
    if dated:
        return {"action": "notes", "item": dated["after"] or dated["before"]}
    if scoped_date := re.fullmatch(
        rf"({date_word})(?:有(?:哪些|什么|啥|几条)?)?的?{_PRIVATE}{_NOTE}[呢吗呀啊]?", query
    ):
        return {"action": "notes", "item": scoped_date[1]}
    if _LIST.fullmatch(query) and re.search(r"什么|哪些|啥|几条|吗|没有", query):
        return {"action": "notes", "item": ""}
    header = re.match(rf"^(?:(?:我)?最近的?)?{_MINE}", query)
    if header:
        tail = query[header.end() :].strip(_SEP)
        if re.fullmatch(
            r"(?:里|中|里面)?(?:最近)?(?:都|还)?(?:有|记了|记过|写了|提到了|是)?"
            r"(?:什么|哪些|啥|几条)?(?:内容|事)?[呢吗呀啊]?",
            tail,
        ):
            return {"action": "notes", "item": ""}
        if query != compact or re.match(r"^(?:里面|里|中|关于|有关)", tail):
            topic = re.sub(
                r"^(?:里面|里|中)?(?:有没有|有哪些|查一下|有)?(?:关于|有关)?", "", tail
            )
            topic = re.sub(r"(?:的?(?:内容|记录|那条|备忘)|的)?[吗呢]?$", "", topic)
            if topic and not re.match(_SAVE, topic):
                return {"action": "notes", "item": _topic(topic)}
    match = _TOPIC.fullmatch(query)
    if match and (query != compact or re.match(r"我(?:最近)?有|我的关于", query)):
        return {"action": "notes", "item": _topic(match[1])}

    command = re.sub(r"^(?:帮我|替我)(?=给|在|往)", "", s)
    start = _WRITE.match(command)
    suffix = _AFTER.fullmatch(command) or re.fullmatch(
        rf"(?:把|将)(.+?)(?:记|写|存|保存)(?:在|到|进|入){_MINE}(?:里|中)?", command
    )
    if plan:
        body = plan
    elif start:
        body = command[start.end() :]
    elif suffix:
        body = suffix[1]
    else:
        # 转写可能漏掉“我的备忘，周三去修车”中的停顿，允许时间词紧跟标题。
        direct = re.fullmatch(
            rf"(?:{_MINE}|{_PRIVATE}记录)(?:[ ，,。:：、]+|(?=今天|明天|后天|下周|周[一二三四五六日末天]))(.+)",
            command,
        )
        if not direct:
            raise ValueError(_UNCLEAR)
        body = direct[1]
    body = body.strip(_SEP)
    if text.rstrip().endswith(("?", "？")) or re.search(
        r"^(?:取消|删除|撤销|清空|修改|公开|分享|不记|是什么|有没有|有哪些|什么|哪些|了什么|过什么)"
        r"|^(?:了|过|口信|消息|备忘|留言)$"
        r"|(?:吗|呢|哪里|在哪|哪儿|多少钱)$",
        body,
    ):
        raise ValueError(_UNCLEAR)
    return {"action": "note", "text": _body(body)}


def _identity(scene, actor):
    if actor == "@guest" or not all(
        isinstance(x, str) and x.strip() and x.isprintable() and len(x) <= 96
        for x in (scene, actor)
    ):
        raise ValueError(_DENIED)


def save(db, scene, actor, body, now):
    """在调用者的事务中追加记录。停用或跨场景成员不能写入。"""
    _identity(scene, actor)
    if type(now) not in (int, float) or not 0 <= now <= 253402214399:
        raise ValueError("请检查设备时间。")
    cur = db.execute(
        """
        INSERT INTO personal_notes(scene,author,body,created)
        SELECT scene,member_id,?,? FROM members
        WHERE scene=? AND member_id=? AND active=1
        """,
        (_body(body), now, scene, actor),
    )
    if cur.rowcount != 1:
        raise ValueError(_DENIED)
    return cur.lastrowid


def read(db, scene, actor, item="", *, now=None, tz=None):
    """每条按自己的记录日单独换算，先筛选再取最近三条，不改写原文。"""
    _identity(scene, actor)
    query = _key(_topic(item))
    rows = db.execute(
        """
        SELECT n.body,n.created FROM members m LEFT JOIN personal_notes n
          ON n.scene=m.scene AND n.author=m.member_id
        WHERE m.scene=? AND m.member_id=? AND m.active=1
        ORDER BY n.created DESC,n.id DESC
        """,
        (scene, actor),
    )
    result = []
    active = False
    for body, created in rows:
        active = True
        if not body or contains_secret(body):
            continue
        if now is not None and tz is not None:
            body = for_listener(body, created, now, tz, note=True)
        if matches_day(_key(body), query):
            result.append(body if body.endswith(("。", "！", "？", "!", "?")) else body + "。")
            if len(result) == 3:
                break
    if not active:
        raise ValueError(_DENIED)
    if not result:
        return "没找到相关的个人备忘。" if query else "你还没有个人备忘。"
    return ("相关的个人备忘有，" if query else "你最近记下的是，") + "".join(result)
