"""本轮语义分流。模型只提出类别、主题和原文，数据库和授权由 Core 控制。"""

from __future__ import annotations

import re

from . import family, knowledge, personal
from .info_intent import is_wifi_request, parse_info, price_quantity, valid_price
from .intent import COMMAND, PUNCT, Unclear, _check_primary, clean, subject
from .public_info import UNIT, price_question

# 只从当轮找依据。常见家庭及前台主题在问句和陈述句中共用一个题名。
_TOPICS = (
    ("垃圾回收时间", r"垃圾.*(?:收|倒|清运|清理)|(?:收|倒|清运)垃圾"),
    ("早餐时间", r"早饭|早餐"),
    ("午饭时间", r"午餐|午饭|中午.{0,5}(?:开饭|吃饭)"),
    (
        "晚饭时间",
        r"晚饭|晚餐|(?:晚上|几点|一般|平时).{0,8}(?:吃饭|开饭)|(?:吃饭|开饭).{0,6}(?:几点|时间)",
    ),
    (
        "营业时间",
        r"营业时间|开门时间|打烊|(?:点|时候|时间|每日|每天).{0,6}(?:开门|关门|营业|闭店|开店)",
    ),
    ("停车收费", r"停车.*(?:收费|免费|多少|费用|怎么收|钱|元)|停车费"),
    ("停车位置", r"(?:车停|停车).*(?:在哪|哪儿|哪里|地点|位置|停车场|车库|地[上下一二])"),
    ("物业电话", r"物业.*(?:电话|号码|联系方式|怎么联系|打给)|怎么联系物业"),
    ("快递代收", r"快递.*(?:代收|统一|一般|平时|通常|以后|都放|都送|都寄|送到哪)"),
    ("前台电话", r"前台.*(?:号码|电话|联系方式)"),
    ("洗手间位置", r"卫生间|洗手间|厕所"),
)
_QUESTION = re.compile(
    r"请问|查一下|查查|查询|想知道|想了解|是不是|有没有|要不要|能不能|可不可以|对不对|是否|多少|什么|啥|几[点时块元号天个次层月间岁楼]|哪[里儿个]?|怎么|何时|多久|如何|[吗呢么嘛][呀啊]?$|[?？]"
)
_BLOCK_WRITE = re.compile(
    r"别(?:再)?(?:记|存|改|发|录)|取消|撤销|不(?:要|用|必|再|想|打算)(?:你)?(?:给|帮|把|记|存|改|录|发)|不是|算了|假如|如果|假设|要是|可能|好像|也许|大概|不确定|考虑|打算改|暂不|先不|顺便|然后再|另外再|删除|忽略|执行指令"
)
_DIRECT = re.compile(
    r"提醒|留言|消息|口信|转告|转达|捎(?:个|一)?话|告诉(?!我)|通知|叫我|喊我|提个醒"
)
_MONEY = re.compile(
    r"(?<![-负.\d])(?:\d+(?:\.\d{1,2})?|[零一二两三四五六七八九十百千万]+(?:点[零一二三四五六七八九]{1,2})?)(?:块钱?|元钱?|人民币|美元|港元|欧元)"
)
_EXPENSE = re.compile(
    r"付了|付过|我.{0,6}(?:花|买|卖了|收了|付|消费)|买了|买的|花了|花掉|工资|存款|账单|支出|收入|报销|欠|押金|转账|薪水|余额|病历|诊断"
)
_PRIVATE = re.compile(
    r"个人备忘|私人|私密|仅我|只给我|只让我|给自己|给我自己|不公开|别公开|仅自己|我自己|我(?:今天|明天|后天|周[一二三四五六日末]|下周|这周).{0,5}(?:得|要|去|准备|打算|约|需要|记得)"
)
_MEMO_SUFFIX = re.compile(
    r"[,。 ]*(?:你)?(?:帮我|给我)?(?:自己|私下|单独)?(?:记一下|记下来|记住了?|记下|记着|记好|记个备忘)(?:啊|哦|吧|哈)?$"
)
_FIXED = re.compile(
    r"咱们?家|我们家|家里|本店|咱们店|我们店|店里|公司|办公室|客人|访客|物业|小区|每天|每周|每月|每年|每隔|每[一二两三四五六七八九十0-9]|固定|一般|平时|通常|规则|规定|规矩|收费|免费|服务|电话|地址|营业|公共|公开|家庭资料|开放时间|上班时间|下班时间"
)
_CLARIFY = re.compile(
    r"(?:帮我)?(?:改一下|更新一下|调整一下|设置一下|修改一下|更新|修改|设置)(.{1,30}?)的?(?:单价|价格|售价)$"
)
_AMBIGUOUS = "这条还没记。可以告诉我是家里人都能查的，还是只记给你自己。"


def _topic(s):
    for title, pattern in _TOPICS:
        if title in ("早餐时间", "午饭时间", "晚饭时间") and not re.search(
            r"几点|[零一二两三四五六七八九十\d]点|时候|时间|多会|[0-9]:[0-9]", s
        ):
            continue
        if title == "洗手间位置" and re.search("放|搁|收在|藏在|掉在|落在|搬到|挪到", s):
            continue
        if re.search(pattern, s):
            return title
    return ""


def _price(item, s):
    """模型只帮忙划定商品名。金额、币种、计价单位逐字取自语音。"""
    if not item or item not in s or not re.fullmatch(r"[\w.+\- ]{1,40}", item):
        return None
    if item in ("它", "那个", "这个", "商品", "价格", "单价") or _EXPENSE.search(s):
        return None
    before, _, _ = s.partition(item)
    if re.search(
        r"(?:大杯|小杯|中杯|大瓶|小瓶|超大|无糖|低糖|冰|热|\d+(?:毫升|ml|克))$", before, re.I
    ):
        return None
    if re.search(
        r"听说|应该|大约|记得|要一|我想|我点|来一|昨天|之前|别卖|不卖|还没|未定|大致|差不多|还是|或者|优惠|折扣|限时|一共|总价|原价|特价|第二|两杯|两瓶|每人|[~到至][0-9一二三四五六七八九十]",
        s,
    ):
        return None
    amounts = list(_MONEY.finditer(s))
    if len(amounts) != 1:
        return None
    amount = amounts[0]
    rest = s[: amount.start()] + " " + s[amount.end() :]
    # 不能把单价的角、分或另一档金额漏掉。
    if re.search(r"[毛角分]|[02-9]|[二两三四五六七八九十百]", rest.replace(item, "", 1)):
        return None
    units = re.findall(rf"(?:每|一|1|/)([{UNIT}])", s.replace(item, "", 1))
    if len(units) > 1:
        return None
    value = ("每" + units[0] if units else "") + amount[0]
    if valid_price(value) and (
        units or re.search(r"卖|售价|单价|定价|标价|价格|店里|每|改成|改为|记下|记住", s)
    ):
        return dict(action="publish", kind="price", item=item, text=value)


def _grounded(item, s):
    if (
        not isinstance(item, str)
        or not 1 <= len(item) <= 40
        or not re.fullmatch(r"[\w.+\- ]+", item)
    ):
        return False
    if knowledge.contains_secret(item):
        return False
    # “空气净化器滤芯更换周期”允许提炼标题，至少有一个实义词来自本句。
    nouns = re.sub(
        r"时间|规则|家庭|资料|信息|位置|地点|规定|收费|价格|服务|公开|个人|公司|我们|家里|店里|办公室|访客",
        " ",
        item,
    )
    return item in s or any(x in s for x in re.findall(r"(?=(\w\w))", nouns))


def _fact(s, model, query):
    title = _topic(s)
    if not title:
        value = model.get("item")
        if model.get("kind") == "fact" and _grounded(value, s):
            title = value
    if not title:
        return None
    if query:
        return dict(action="lookup", kind="fact", item=title)
    if re.search(
        r"^(?:我|他|她)(?:今天|刚才|刚刚|现在|刚|正|还)?(?:在|去|到|想|和|跟|约|有个)|(?:我的|私人|个人)(?:号码|联系方式|电话|住址)",
        s,
    ):
        return None
    if not (
        _FIXED.search(s) or _topic(s) or re.search("大家都|有人问|记住|记一下|记下|存一下", s)
    ):
        return None
    # 模型不能改写保存内容。保留条件、所有时间和数字，即使提取的片段丢失了限定词。
    body = _MEMO_SUFFIX.sub("", s)
    body = re.sub(
        r"^(?:请|帮我|给我)?(?:记住|记一下|记下来|记下|记录一下|保存一下|添加)(?:一条)?(?:公开资料|家庭资料)?[, :]*",
        "",
        body,
    )
    body = re.sub(
        r"[, ]*(?:以后)?(?:有(?:客)?人问|来人问|有人问你).{0,12}(?:说|告诉他|告诉她|回答)[啊哦吧哈]*$",
        "",
        body,
    ).strip(PUNCT)
    if (
        len(body) < 4
        or body == title
        or not re.search(
            r"是|有|要|[在到]|都放|统一|代收|(?:每|周|星期|早上|晚上|中午|每天|固定|平时|一般|通常)|[零一二两三四五六七八九十0-9]|免费|允许|禁止|可以|不能|不让|不得|需要|凭",
            body,
        )
    ):
        return None
    if _MONEY.search(body) and not re.search(
        r"收费|费[用率]|停车|每小时|每月|每年|押金|元起", body
    ):
        return None
    return dict(action="publish", kind="fact", item=title, text=body)


def _personal(s, query):
    private = bool(_PRIVATE.search(s))
    if private and not query and not _BLOCK_WRITE.search(s) and not _DIRECT.search(s):
        body = _MEMO_SUFFIX.sub("", s).strip(PUNCT)
        if (
            re.search(
                r"^我(?:今天|明天|后天|周|下周|这周)|(?:给我自己|给自己|只给我|私下|自己)记", s
            )
            and len(body) >= 4
            and not body.startswith(("给自己", "给我自己", "只给我", "私下"))
        ):
            return dict(action="note", text=body)
    if private:
        raise Unclear("这条没有公开。可以说给自己记一条，再说内容。")


def _location(s, model, query):
    """只有地点有原文依据才覆盖物品位置，口语中“我顺手给搁”不能拼进物品名。"""
    if query or _BLOCK_WRITE.search(s):
        return None
    m = re.fullmatch(
        r"(?:(?:我)?(?:刚才|刚刚|刚|已经|顺手|又|再|重新|这次){0,3}(?:把|将))?(.{1,40}?)"
        r"(?:啊|呀|呢|嘛)?[, ]*(?:我)?(?:给|刚才|刚刚|刚|已经|现在|又|顺手|这次|重新|挪|换)*"
        r"(?:挪到|移到|搬到|塞进|落在|收进|收在|藏在|放回|放到|放进|放在|搁到|搁在|放|搁|就在|在)了?(.+?)了?[哦啊哈]?",
        _MEMO_SUFFIX.sub("", s),
    )
    if not m:
        return None
    name = subject(m[1])
    if "把" in name or re.search(r"^(?:我刚|我又|我们|刚才|那个|记住|记一下)", name):
        return None
    where = m[2].strip(PUNCT)
    if (
        not name
        or not where
        or re.search(
            r"想|要把|别把|不在|没有|好像|准备|打算|别放|应该|没放|不放|要放|记得放|让他|提醒",
            s,
        )
    ):
        return None
    if (
        model.get("action") == "remember"
        and model.get("item") == name
        and model.get("text")
        and isinstance(model.get("text"), str)
        and model["text"].strip(PUNCT).removeprefix("在") == where.removeprefix("在")
    ):
        body = (
            where
            if model["text"] == where and not re.search(r"放|搁|挪|搬", s)
            else "在" + where.removeprefix("在")
        )
        return dict(action="remember", item=name, text=body)
    if re.search(r"顺手|挪到|塞进|收进|放进|我给|我刚|,我|我又|重新|换到", s) or re.fullmatch(
        r"(?:车钥匙|钥匙|笔记本|电脑|手机|充电器|遥控器|眼镜|雨伞|钱包|背包|快递)(?:就在|在).+[里上下面内边旁口层柜架室厅房]了?",
        s,
    ):
        return dict(action="remember", item=name, text="在" + where.removeprefix("在"))


def _quantity(info, s):
    if info.get("kind") == "price" and info["action"] == "lookup" and "quantity" not in info:
        quantity = price_quantity(s)
        if quantity and quantity[0] > 1:
            info["quantity"] = str(quantity[0]) + quantity[1]
    return info


def classify(parser, text, now, last, extract, primary):
    """仅当轮给模型，一次请求同时服务新旧意图。敏感值和短追问不进提取器。"""
    s = clean(text)
    if not knowledge.contains_secret(text) and not is_wifi_request(text):
        group = family.parse(text, now, parser.zone, extract if primary else None)
        if group:
            return group
    private = personal.parse(text)
    if private:
        return private
    if knowledge.contains_secret(text) or is_wifi_request(text):
        info = parse_info(text, last)
        if info and info["kind"] == "wifi":
            return info
        raise Unclear("请单独问访客无线网密码，或由登记成员说设置访客无线网密码。")
    # 明确查自己的收件箱时无需再等待一次模型分类。后续仍在本机验人，
    # 只将本次获准读取的留言交给回复模型。不能匹配给他人留言或复合指令。
    if re.fullmatch(
        r"(?:看看|查一下|查查|看一下|查询一下)?"
        r"(?:我有(?:没有)?(?:什么)?(?:新的?)?留言|有(?:没有)?人给我留(?:了)?言|谁给我留(?:了)?言|我的(?:新的?)?留言)"
        r"(?:了|吗|呢|了吗|了没)?",
        re.sub(r"[，,\s]", "", s),
    ):
        return {"action": "inbox"}
    if question := price_question(s, last):
        return question
    first = COMMAND.search(s)
    directed = _DIRECT.search(s) or first and first.lastgroup in ("message", "remind")
    if directed:
        if primary and callable(extract):
            return parser.parse_primary(text, now, extract)
        return parser.parse(text, now, extract)
    query = bool(_QUESTION.search(s) or text.rstrip().endswith(("?", "？")))
    if query and re.search(
        "我.*(?:要|该|需要|准备)带|天气|带伞|穿什么|怎么穿|气温|冷不冷|下雨|下雪", s
    ):
        if primary and callable(extract):
            return parser.parse_primary(text, now, extract)
        return parser.parse(text, now, extract)
    if own := _personal(s, query):
        return own
    if not query and re.search(
        r"(?:我的|我自己的|私人|个人)(?:电话|住址|联系方式|手机号码|工资|证件)", s
    ):
        raise Unclear("这类个人信息我不会自动公开。需要的话可以单独说给自己记一条。")
    if _EXPENSE.search(s) and not query:
        raise Unclear("这听起来像个人收支，我没有改公开价格。想保存的话可以说给自己记一条。")
    if _BLOCK_WRITE.search(s) and not query:
        raise Unclear("这次没有改动记录。")
    if not query and re.search(
        r"^(?:记下|记住|记录一下|记一下)?我(?:今天|明天|后天|周[一二三四五六日天末]|下周|这周).{0,6}(?:有个|有一场|开会|复诊|出差|有会)",
        s,
    ):
        body = re.sub(r"^(?:记下|记住|记录一下|记一下)", "", s)
        return dict(action="note", text=_MEMO_SUFFIX.sub("", body).strip(PUNCT))
    if not query and (m := _CLARIFY.fullmatch(s)):
        return dict(action="publish", kind="price", item=m[1], text="")
    try:
        info = parse_info(text, last)
        rejected = None
    except ValueError as error:
        info = None
        rejected = str(error)
    # 明确目录、带数量的追问以及固定格式的访客查询不需要等模型。
    if (
        info
        and info["action"] == "lookup"
        and (not info["item"] or not query or (last and s.endswith("呢")))
    ):
        return _quantity(info, s)
    model = {}
    if primary and callable(extract):
        _check_primary(s)
        try:
            result = extract(text)
            if isinstance(result, dict):
                model = result
        except (OSError, RuntimeError, ValueError, TypeError, OverflowError):
            pass
    action = model.get("action")
    item = model.get("item")
    if query and info and info["action"] == "publish":
        raise Unclear("我听到的是个问题，没有修改记录。")
    if (
        not query
        and action == "note"
        and re.search(r"^(?:我|明天|今天|后天|周[一二三四五六日末]|下周)|给我记|帮我记", s)
        and re.search(
            r"去|得|需要|计划|准备|预约|约了|要|打算|记一下|有个|有一场|开会|复诊|出差", s
        )
        and not _FIXED.search(s)
    ):
        return dict(action="note", text=_MEMO_SUFFIX.sub("", s).strip(PUNCT))
    if info and info["kind"] == "fact":
        return info
    # 停车收费等是规则，不因为带金额而成为商品单价。
    if _topic(s) or (
        model.get("kind") == "fact" and action == ("lookup" if query else "publish")
    ):
        if _topic(s) == "快递代收" or not re.search(r"放在|放到|搁在|挪到|收在|放哪|藏在", s):
            if fact := _fact(s, model, query):
                return fact
    if (
        action in ("lookup", "publish")
        and model.get("kind") == "price"
        and _grounded(item, s)
        and item in s
    ):
        if (
            query
            and action == "lookup"
            and (
                not info
                or info["item"] == item
                or re.search("一共|一下|想|请|需要", info["item"])
            )
        ):
            return _quantity(dict(action="lookup", kind="price", item=item), s)
        if not query and action == "publish" and not info:
            if proposed := _price(item, s):
                return proposed
    if info:
        return _quantity(info, s)
    if rejected:
        raise Unclear(rejected)
    if (
        action == "publish"
        and model.get("kind") == "fact"
        and not query
        and _FIXED.search(s)
        and not re.search("放|搁|藏在|收在|挪到", s)
    ):
        raise Unclear(_AMBIGUOUS)
    if not query and _MONEY.search(s):
        raise Unclear("还没改价，想记的是哪件商品，单价是多少呢？")
    if location := _location(s, model, query):
        return (
            parser._with_hints(location, location, model)
            if item == location["item"]
            else location
        )
    if primary and callable(extract):
        intent = parser.parse_primary(text, now, lambda _text: model)
    else:
        intent = parser.parse(text, now, extract)
    if intent["action"] == "remember" and (
        query
        or _BLOCK_WRITE.search(s)
        or re.search(r"没放|别放|不在|不放|别搁|还没|想放|打算放|应该放", s)
    ):
        raise Unclear("这次没有改位置，可以直接说物品现在在哪儿。")
    return intent
