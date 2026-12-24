"""本地解析公开资料。只返回本轮意图，绝不访问成员、数据库或网络。"""

from __future__ import annotations

import re
import unicodedata

WIFI_ITEM = "访客WiFi密码"
_WIFI = re.compile(
    r"[wｗ]\s*[iｉ]\s*[-‐‑－]?\s*[fｆ]\s*[iｉ]|歪\s*[发法菲飞饭翻]|无线\s*网(?:络)?|(?:无线|网络|上网)(?=密码)",
    re.I,
)
_DIGITS = str.maketrans("零〇一幺二两三四五六七八九", "0011223456789")
_PROMPT = "请单独说一条公开资料，说明名称和内容。"
_PASSWORD_PROMPT = "请单独说设置访客无线网密码，再按提示录入。"
_WRITE = r"添加|新增|增加|发布|录入|设置|设定|修改|更新|记住|记下|记录|记一下|保存"
_READ = r"查询|查一下|查查|查看|查下|查|看看|读一下|(?:能不能|可以|能)?告诉我|我想知道"
_PUBLIC = r"(?:公开|公共)(?:信息|资料|知识|内容)"
_HEADER = re.compile(
    rf"^(?:(?P<write>{_WRITE})|(?P<read>{_READ}))?(?:一下)?[ ,，:：]*"
    rf"(?:(?:一条|一项|一个|条|个)?的?(?P<public>{_PUBLIC}))?[ ,，:：]*"
)
_CHANGE = r"修改为|修改成|调整为|更新为|改为|改成|改到|设为|设置为|设成|设置成|定为|变为"
_DIVIDER = rf"{_CHANGE}|是|为|[:：]"
_OTHER = re.compile(
    r"留言|口信|留(?:一?条|一?句|一?个)?话|捎(?:一?[个句])?话|转告|转达|告诉(?!我)|提醒|通知|提个醒|喊我|叫我"
    r"|(?:跟|向|和|对)[^,，。 ]{1,15}(?:说|讲)|(?:留|发|捎|传|带)(?:一?[个条句])?(?:言|消息|口信|话)"
    r"|待办|日程|行程|安排|备忘|记录我(?!们)|笔记本在|放在|放哪|放到|搁在|收在|藏在"
    r"|天气|气温|温度(?!计)|体感|温差|风速|风向|风力|降水|降雨|下雨|降雪|下雪|刮风|带伞"
    r"|穿衣(?!镜)|穿搭|穿什么|怎么穿|几度|多少度|摄氏度|冷不冷|热不热|风大"
)
_UNSAFE = re.compile(
    r"取消|算了|删除|撤销|停止|不要|不用|不必|别(?:给|把|改|记|设|存|添|发)|不(?:是|能|想|要|再|许|用|改|设|记|需)"
    r"|不把|不将|别更新|别修改|暂不|先不|然后|顺便|同时|另外|接着|并且|再(?:把|加|改|记|设|发布|添加|查询)|[;；]"
)


def is_wifi_request(text):
    """供调用方在联网前检查原句。即使语法不完整也能识别无线网关键词。"""
    return isinstance(text, str) and bool(_WIFI.search(unicodedata.normalize("NFKC", text)))


def normalize_password(raw):
    """保留大小写、内部空格和符号，仅转换整串口述数字。"""
    if not isinstance(raw, str) or any(unicodedata.category(c) == "Cc" for c in raw):
        return ""
    value = raw.strip().removesuffix("。")
    if not value or value in ("取消", "算了", "停止", "不要了", "不改了"):
        return ""
    if value.startswith("“") and value.endswith("”"):
        return value[1:-1]
    if re.fullmatch(r"[0-9零〇一幺二两三四五六七八九 ，、,]+", value) and re.search(
        r"[零〇一幺二两三四五六七八九]", value
    ):
        return re.sub(r"[ ，、,]", "", value).translate(_DIGITS)
    return value


def _lookup(kind, item):
    return {"action": "lookup", "kind": kind, "item": item}


def _publish(kind, item, value):
    return {"action": "publish", "kind": kind, "item": item, "text": value}


def _wifi(s, head, asking):
    # 不对口令执行 NFKC、大小写折叠或通用尾标点清理。
    body = _WIFI.sub("WiFi", s, count=1)
    match = re.fullmatch(
        r"(?:把|将)?(?:这儿|这里|本店|咱们|你们|我们|办公室|家里|当前|现在|店里|公司|酒店|这边)?的?"
        r"(?:访客|客人|公共|公开|免费)?\s*WiFi\s*(?:的|网络)?\s*(?:连接)?(?:密码|口令|密钥)\s*(.*)",
        body,
    )
    if not match:
        if re.fullmatch(
            r"(?:这里的?|访客|公共)?WiFi怎么(?:连|连接|用)[呢呀啊吗?？。!！]*", body
        ):
            return _lookup("wifi", WIFI_ITEM)
        if "密码" in s or "口令" in s or "密钥" in s:
            raise ValueError(_PASSWORD_PROMPT)
        return None
    tail = match[1].strip()
    if _UNSAFE.search(tail.replace(";", "")) or re.search(
        r"[,，。;]\s*(?:再|还|也|并|把|将|设置|查询|修改|添加)", tail
    ):
        raise ValueError(_PASSWORD_PROMPT)
    query = tail.strip(" ，。,.!！?？")
    if not query:
        if head["write"]:
            return _publish("wifi", WIFI_ITEM, "")
        return _lookup("wifi", WIFI_ITEM)
    if re.fullmatch(
        r"(?:现在|到底)?(?:是|为|叫|改成|改为)?(?:多少|什么|啥|几位|几号|哪个|怎么写|怎么说)?(?:了|来着)?[呢呀啊嘛吗吧]*",
        query,
    ) and query not in ("为", "是", "改成", "改为"):
        return _lookup("wifi", WIFI_ITEM)
    if (
        asking
        or head["read"]
        or re.search(r"(?:吗|是不是|对不对|多少|什么|啥|几位)[呢呀啊]*$", query)
    ):
        return _lookup("wifi", WIFI_ITEM)
    change = re.match(rf"^[,， ]*(?:{_DIVIDER})\s*", tail)
    if not change and not head["write"]:
        raise ValueError(_PASSWORD_PROMPT)
    value = tail[change.end() :] if change else tail.lstrip("，, ")
    if value.endswith(("？", "?")) and not head["write"]:
        raise ValueError(_PASSWORD_PROMPT)
    password = normalize_password(value)
    if value and not password:
        raise ValueError(_PASSWORD_PROMPT)
    return _publish("wifi", WIFI_ITEM, password)


_UNIT = r"公斤|千克|小时|分钟|包|袋|瓶|听|箱|杯|罐|支|个|件|本|份|斤|盒|台|套|张|条|块|根|碗|盘|串|次|天|晚|人"
_EACH = rf"(?:一|每|1)(?:{_UNIT})"
_COUNT = re.compile(rf"([0-9]+|[一二两三四五六七八九十百]+)({_UNIT})(?!钱)")
_PRICE = r"价格|价钱|单价|售价|零售价|定价|卖价|标价"
_PRICE_Q = re.compile(
    rf"^(.*?)(?:的)?(?:(?:{_PRICE})(?:是|为)?(?:多少钱?|几块钱?|多少元|什么)?"
    rf"|(?:一共|合计|总共)?(?:要|卖|是|值|得)?(?:多少钱|几块钱?|几元|多少元|多少块钱?|什么价(?:钱)?|怎么卖|怎么收费))"
    rf"(?:{_EACH})?(?:来着|了)?[呢呀啊嘛吗吧]*$"
)
_NUM = r"(?:[0-9]+(?:\.[0-9]{1,2})?|[零〇一二两三四五六七八九十百千万]+(?:点[零一二三四五六七八九]{1,2})?)"
_MONEY = re.compile(
    rf"(?P<price>(?:人民币)?(?:[¥￥$]{_NUM}(?:元)?|{_NUM}(?:块钱?|人民币|元钱?|美元|港元|欧元|英镑)"
    rf"(?:[零一二两三四五六七八九0-9]{{1,2}}(?:角|毛|分)?)?)(?P<unit>{_EACH}|/(?:{_UNIT}))?)$"
)
_SHORT_PRICE = re.compile(rf"({_NUM})([,。]?)(一(?!块)(?:{_UNIT}))$")
_SELL = rf"(?:{_DIVIDER}|(?:就|只|才|也)?(?:卖|收|要|是)|售价|定价)"
_PRICE_PAUSE = re.compile(
    rf"[啊呀呢]?[,。:]+(?=(?:{_EACH}|{_SELL}|(?:的)?(?:{_PRICE})|多少钱|几块|怎么卖))"
)


def _supply_yuan(s):
    """“十八一杯”口语省略了元。“十一杯”可能是数量，不能擅自拆成十元一杯。"""
    match = _SHORT_PRICE.search(s)
    if not match or not match.start() or _MONEY.search(s):
        return s
    if not match[2] and match[1].endswith(("十", "百", "千", "万", "零", "〇")):
        return s
    return s[: match.start()] + match[1] + "元" + match[3]


def _spoken_price(s, head):
    # 仅在价格语法边界处理 ASR 停顿。保留商品之间的分隔符，防止两份报价合并。
    if head["write"] or re.match(rf"商品(?:的)?(?:{_PRICE})[,。:]", s):
        s = re.sub(rf"^(?:一条|一个)?(?:商品|产品|饮品)(?:的)?(?:{_PRICE})[,。:]*", "", s)
    s = re.sub(r"^(?:嗯+|呃+|那个)[,。]+", "", s)
    s = re.sub(r"^(?:咱们家?|我们家?|咱家|本店|店里|这家店)(?:店里?|这边)?的?[,。]*", "", s)
    s = re.sub(r"[,。]+(?:嗯+|呃+)[,。]*", ",", s)
    s = re.sub(r"[,。]+(?:这个|那个)[,。]+", ",", s)
    s = re.sub(r"(就|只|才)[,。]+(?=卖|要|收|是)", r"\1", s)
    s = re.sub(r"[呀啊哦啦哈]$", "", s)
    if _PRICE_Q.fullmatch(s):
        s = re.sub(rf"[,。]+(?={_COUNT.pattern})", "", s)
    return _PRICE_PAUSE.sub("", _supply_yuan(s))


def valid_price(value):
    """只接受有明确货币且至多带一个计价单位的短价格，整串匹配。"""
    if not isinstance(value, str) or not 1 <= len(value) <= 40:
        return False
    if _MONEY.fullmatch(value):
        return True
    unit = re.match(_EACH, value)
    amount = _MONEY.fullmatch(value[unit.end() :]) if unit else None
    return bool(amount and not amount["unit"])


def price_quantity(text):
    """口语商品数量，不把价格或 500 毫升等规格当成购买数量。"""
    if not isinstance(text, str):
        return None
    compact = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).strip(" ,。.!?")
    # “拿铁十八块吗”里的“块”是金额，“三块蛋糕多少钱”里的“块”才是数量。
    if not _PRICE_Q.fullmatch(compact):
        compact = _MONEY.sub("", _supply_yuan(re.sub(r"(?:吗|嘛|对不对)$", "", compact)))
    matches = list(_COUNT.finditer(compact))
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError("请一次只查一种商品和一个数量。")
    raw, unit = matches[0].groups()
    raw = raw.replace("两", "二")
    if re.fullmatch(r"[1-9][0-9]?", raw):
        count = int(raw)
    elif re.fullmatch(r"[一二三四五六七八九]", raw):
        count = int(raw.translate(_DIGITS))
    elif re.fullmatch(r"[一二三四五六七八九]?十[一二三四五六七八九]?", raw):
        a, b = raw.translate(_DIGITS).split("十")
        count = int(a or 1) * 10 + int(b or 0)
    else:
        raise ValueError("请说一到九十九之间的整数数量。")
    return count, unit


_BAD_PRODUCT = re.compile(
    r"买了|买的|卖了|花了|付了|收了|账单|余额|工资|薪水|奖金|收入|支出|报销|欠|钱包|现金|押金"
    r"|我的|昨天|刚才|刚刚|上次|明天|如果|原来|能否|是否|可不可以|能不能|能吗|请问|改成|改为|设置|更新"
    r"|多少|几个|几块|和|以及|还有|分别|一起|一共|[，,:、!?？！]"
    r"|^(?:我要|我想|想要|我买|来一|给我|帮我|我点|买一|先来|再来|你们|他们)"
    r"|听说|记得|听人说|记错|今天|限时|原价|平时|之前|一般卖|上周"
    r"|(?:并非|还没|不卖|别卖|不收|不准|别定|不定|未定|没有|还是|或者|大约|大概|可能|差不多|大致)"
)


def _product(name, *, reading=False):
    name = re.sub(r"^(?:把|将|这个|这款|那个|那款|现在|那|这)+", "", name).strip(" ，,:：")
    name = re.sub(rf"(?:的)?(?:{_PRICE})?$", "", name)
    if reading:
        name = re.sub(r"^(?:我要买|我要|我买|买|来|要)", "", name)
        count = _COUNT.search(name)
        if count and (count.start() == 0 or count.end() == len(name)):
            price_quantity(name)
            name = name[: count.start()] + name[count.end() :]
    each = re.search(rf"^(?:{_EACH})|(?:{_EACH})$", name)
    unit = each.group() if each else ""
    if each:
        name = name[: each.start()] + name[each.end() :]
    name = name.removesuffix("的")
    if (
        not name
        or len(name) > 40
        or _BAD_PRODUCT.search(name)
        or _COUNT.search(name)
        or name.endswith(("负", "-", ".", "加", "减", "总价", "改成", "设置为"))
        or not re.fullmatch(r"[\w\u3400-\u9fff.+\- ]+", name)
        or name
        in (
            "它",
            "这个",
            "那个",
            "改",
            "更改",
            "是",
            "为",
            "多少钱",
            "就",
            "还",
            "也",
            "吧",
            "原价",
            "那就",
            "之前",
            "单价",
            "价格",
        )
    ):
        raise ValueError("请说清一种商品的名称和单价。")
    return name, unit


def _price(s, head, last_price, question):
    s = _spoken_price(s, head)
    query = _PRICE_Q.fullmatch(s)
    if query:
        name = query[1]
        if name in ("", "那", "它", "这个", "那个") or _COUNT.fullmatch(name):
            name = last_price
        if not name:
            raise ValueError("想查哪一种商品的价格呢？")
        return _lookup("price", _product(name, reading=True)[0])
    if question or re.search(r"[,。]?(?:对吧|吧)$", s):
        question = True
        s = re.sub(r"[,。]?(?:对不对|对吗|是吗|吗|嘛|对吧|吧)$", "", s)
    s = _supply_yuan(s)
    amount = _MONEY.search(s)
    if amount:
        before = s[: amount.start()].rstrip(" ，,。")
        if re.search(
            r"别(?!名)|不(?!加糖|加冰|加奶|含糖)|未定|没[有想]|并非|想问|真[的能]|能卖|要卖吗|难道|怎么|觉得|好像|应该",
            before,
        ):
            raise ValueError("没有改价，请单独说清商品和确认好的单价。")
        if re.search(r"[,，、。]|[元块](?!档|款|区)|[¥￥$]", before) or re.search(
            rf"{_NUM}(?:到|至|或|还是|或者|和|加|/|~|[-—])?$", before
        ):
            raise ValueError("请一次只说一种商品和一个价格。")
        change = re.search(rf"{_SELL}({_EACH})?$", before)
        if change:
            before = re.sub(rf"(?:的)?(?:{_PRICE})$", "", before[: change.start()]) + (
                change[1] or ""
            )
        if not before or _BAD_PRODUCT.search(before):
            if not before or change or head["public"]:
                raise ValueError("请明确说出商品名和单价，例如拿铁每杯十八元。")
            return None
        item, unit = _product(before)
        if head["read"] or question:
            return _lookup("price", item)
        value = unit + amount["price"]
        if not valid_price(value):
            raise ValueError("请只说明一种计价单位和一个价格。")
        return _publish("price", item, value)
    if last_price and re.match(rf"^(?:那|就|把它)?(?:{_CHANGE})", s):
        raise ValueError("改价时请重新说商品名和完整单价。")
    # 只有上轮查价成功、这轮明确追问时才把“那美式呢”解释为查价。
    if last_price and not head["write"] and not head["public"] and not head["read"]:
        follow = re.fullmatch(r"那?(.{1,20}?)呢", s)
        if follow and _COUNT.fullmatch(follow[1]):
            return _lookup("price", last_price)
        if follow and not re.search(
            r"哪|怎么|什么|现在|今天|明天|后天|刚才|我|你|他|她|在|的|呢|那|这|改|元|块|记|电话|时间|地址|位置|提醒|笔记本|钥匙|雨伞",
            follow[1],
        ):
            return _lookup("price", _product(follow[1], reading=True)[0])
    return None


_HOURS = r"营业时间|开门时间|关门时间|打烊时间|开放时间|营业时段"
_PHONE = r"前台(?:的)?(?:电话(?:号码)?|联系方式|联系号码|号码)"
_FACTS = {_HOURS: "营业时间", _PHONE: "前台电话", r"营业地址|店铺地址|门店地址": "营业地址"}


def _fact_key(name):
    for pattern, key in _FACTS.items():
        if re.fullmatch(pattern, name):
            return key
    return name


def _fact(s, head, question):
    s = re.sub(r"^(?:那|本店|店里|这家店|你们店|你们|这里|咱们|我们)(?:的)?", "", s)
    if re.fullmatch(
        r"(?:每天|今天|现在|早上|晚上)?(?:几点|什么时候|多久)(?:开始|结束|才)?(?:开门|闭店|开业|营业|关门|打烊|开店)[呀呢啊吗]*",
        s,
    ) or re.fullmatch(r"(?:营业|开门)(?:到|至)几点[呢呀啊]*", s):
        return _lookup("fact", "营业时间")
    known = "|".join(_FACTS)
    if not (head["public"] or head["read"] or re.match(rf"^(?:把|将)?(?:{known})", s)):
        return None
    # 必须在分离“是”和正文前判断疑问词，不能保存“什么”“多少”等问题。
    q = re.fullmatch(
        r"(.+?)(?:是|为)?(?:多少|什么|啥|几(?:点|时)(?:到几点)?|怎么联系|是什么时候|什么时候|怎么样|呢)[啊呢呀吗]*",
        s,
    )
    if q:
        return _lookup("fact", _fact_key(q[1]))
    if head["read"] or re.fullmatch(known, s):
        return _lookup("fact", _fact_key(s))
    pair = re.fullmatch(rf"(?:把|将)?(.{{1,40}}?)(?:{_DIVIDER}|[,， ])(.+)", s)
    if pair:
        item, value = (part.strip(" ，,:：") for part in pair.groups())
        if (
            question
            or not item
            or not value
            or re.search(r"吗$|是不是|能不能|是否|多少|什么|[?？]", s)
        ):
            raise ValueError(_PROMPT)
        return _publish("fact", _fact_key(item), value)
    if head["write"]:
        raise ValueError(_PROMPT)
    return _lookup("fact", _fact_key(s))


def parse_info(text, last_price=None):
    """无匹配返回 None。歧义时抛出只含固定提示的 ValueError，不能把敏感原话写入日志。"""
    if not isinstance(text, str) or not text.strip() or len(text) > 600:
        return None
    raw = re.sub(
        r"^(?:你好小松|小松小松|小松|麻烦你?|请问|请你?|帮我|能不能帮我|可以帮我|[ ，,。:：])+",
        "",
        text.strip(),
    )
    if _OTHER.search(raw):
        return None
    head = _HEADER.match(raw)
    body = raw[head.end() :].strip()
    if not head["write"]:
        catalog = body.strip(" ,。！!？?")
        if re.fullmatch(
            r"(?:你们?|这里|现在|店里)?(?:有|可以查|能查|都能查)?(?:哪些|什么|啥|所有|全部)?(?:商品|商品价格|商品清单|商品列表|商品价目表|价格表|价目表|价格清单)[呢吗呀]*"
            r"|(?:你)?(?:都)?(?:可以|能)查(?:什么|哪些)价格",
            catalog,
        ):
            return _lookup("price", "")
        if (
            head["public"]
            and (
                not catalog
                or re.fullmatch(
                    r"(?:都有|有)?(?:哪些|什么|啥|哪几条|哪些内容|什么内容)[呢呀吗]*", catalog
                )
            )
        ) or re.fullmatch(
            rf"(?:你们?|这里|现在)?(?:有|可以查|能查)?(?:哪些|什么|所有|全部)?{_PUBLIC}[呢吗呀]*",
            catalog,
        ):
            return _lookup("fact", "")
    if not body:
        if head["public"]:
            raise ValueError(_PROMPT)
        return None
    asking = "请问" in text[: len(text) - len(raw)]
    if is_wifi_request(body):
        return _wifi(body, head, asking)
    s = unicodedata.normalize("NFKC", body).strip(" ,。.!?")
    if _UNSAFE.search(s):
        if head["public"] or re.search(rf"{_PRICE}|{_HOURS}|{_PHONE}|{_MONEY.pattern}", s):
            raise ValueError(_PROMPT)
        return None
    if re.search(r"密码|口令|密钥|验证码|银行卡", s):
        return None
    question = (
        asking
        or raw.endswith(("?", "？"))
        or re.search(r"(?:吗|嘛|对不对|是不是|可不可以)[?？。]?$", raw)
    )
    price = _price(re.sub(r"\s+", "", s), head, last_price, question)
    if price:
        return price
    if re.search(r"楼层|地址|地点|位置|哪[里儿]|在哪|放|搁|找|记得|记过", s) and not (
        head["public"] or re.search(r"营业地址|店铺地址|门店地址", s)
    ):
        return None
    return _fact(s, head, question)
