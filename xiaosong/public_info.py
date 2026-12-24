"""公开资料的本机查询与计价。密码只进入本机的屏幕和语音，不放入回复模型的事实。"""

from __future__ import annotations

import re
from decimal import Decimal

from . import knowledge

DIGITS = "零一二三四五六七八九"
UNIT = "瓶杯个份袋包罐盒支本件台斤张套块碗根串箱条盘"
COUNT = re.compile(rf"(?P<n>[1-9]\d?|[一二两三四五六七八九十]{{1,3}})(?P<u>[{UNIT}])")
# 用单字汉语读法提示听众大小写与符号，屏幕始终显示录入的原始字串。
LETTERS = "诶 毕 西 迪 伊 艾弗 吉 艾尺 爱 杰 开 艾勒 艾姆 恩 欧 批 丘 阿尔 艾丝 提 优 维 达不溜 艾克斯 歪 贼德".split()
SIGNS = dict(
    zip(
        "!\"#$%&'()*+,-./:;<=>?@[\\]^_\x60{|}~",
        "感叹号 双引号 井号 美元符号 百分号 和号 单引号 左圆括号 右圆括号 星号 加号 逗号 横杠 点 斜杠 冒号 分号 小于号 等号 大于号 问号 艾特 左方括号 反斜杠 右方括号 脱字符 下划线 反引号 左花括号 竖线 右花括号 波浪号".split(),
        strict=True,
    )
)


def spell_password(value):
    def spoken(ch):
        if ch == " ":
            return "空格"
        if ch in "0123456789":
            return DIGITS[int(ch)]
        if ch in SIGNS:
            return SIGNS[ch]
        return ("大写" if ch.isupper() else "小写") + LETTERS[ord(ch.lower()) - ord("a")]

    return (
        "访客无线网密码是，"
        + "，".join(
            "".join(spoken(ch) for ch in value[i : i + 4]) for i in range(0, len(value), 4)
        )
        + "。"
    )


def _integer(number):
    number = number.replace("两", "二").replace("〇", "零")
    if number.isascii() and number.isdigit():
        return int(number)
    if number in DIGITS and len(number) == 1:
        return DIGITS.index(number)
    if re.fullmatch("[一二三四五六七八九]?十[一二三四五六七八九]?", number):
        a, b = number.split("十")
        return (DIGITS.index(a) if a else 1) * 10 + (DIGITS.index(b) if b else 0)
    return None


def price_question(text, last):
    """短追问只指向上一次公开查询命中的商品，绝不继承写权限。"""
    if not last:
        return
    match = re.fullmatch(
        rf"(?:那|如果|要是)?(?:我)?(?:买|要|来|再来)?{COUNT.pattern}(?:一共|合计|总共)?"
        r"(?:要|是|得)?(?:多少钱|多少元|多少块|多少|呢|怎么算|怎么卖)",
        text,
    )
    if match:
        return dict(action="lookup", kind="price", item=last, quantity=match["n"] + match["u"])


def _total(value, quantity):
    """只对能够明确判断单位与单价的人民币金额做精确十进制乘法。"""
    measure = COUNT.fullmatch(quantity)
    if not measure:
        return None
    count = _integer(measure["n"])
    if count is None or not 1 <= count <= 99:
        return None
    unit = measure["u"]
    amount = r"(\d{1,8}(?:\.\d{1,2})?|[一二两三四五六七八九十]{1,3})(?:元|块钱?|人民币)"
    data = re.sub(r"\s+", "", value)
    m = re.fullmatch(rf"(?:(?:每|一|1){unit})?{amount}(?:[/每一]{unit}|/1{unit})?", data)
    if not m:
        return None
    if not re.search(rf"(?:每|一|1|/){unit}", data) and unit != "个":
        return None
    number = m[1] if m[1].isascii() else _integer(m[1])
    if number is None:
        return None
    total = format(Decimal(number) * count, "f")
    return (total.rstrip("0").rstrip(".") if "." in total else total) + "元"


def answer_published(kind, item, value):
    if kind == "wifi":
        return dict(
            ok=True, local_only=True, text="访客无线网密码已经更新，来访的人现在可以问我了。"
        )
    return dict(
        ok=True,
        text=f"记好了，{item}，{value}。访客也能查到。",
        facts={"公开项目": item, "内容": value, "状态": "已保存，访客可查"},
        required=(item, value) if kind == "price" else ("访客",),
        info_kind=kind,
        **({"price_item": item} if kind == "price" else {}),
    )


def answer_lookup(db, scene, intent):
    kind, item = intent.get("kind"), intent.get("item")
    if kind == "help":
        return dict(
            ok=True,
            local_only=True,
            text="可以问我商品价格、营业时间、访客无线网密码和物品位置。登记成员说出内容，我会自动归类。个人备忘只有本人能查。",
        )
    if kind not in ("price", "fact", "wifi") or not isinstance(item, str):
        return dict(ok=False, text="请说清要查的项目。")
    if item == "" and kind != "wifi":
        names = knowledge.catalog(db, scene, kind)
        label = "商品" if kind == "price" else "公开资料"
        return dict(
            ok=True,
            local_only=True,
            text=("可以问我这些" + label + "，" + "、".join(names) + "。")
            if names
            else "还没有登记" + label + "。",
        )
    found = knowledge.lookup(db, scene, kind, item)
    if not found:
        label = {"wifi": "访客无线网密码", "price": "这件商品的价格", "fact": "这条公开资料"}[
            kind
        ]
        return dict(
            ok=False, local_only=True, text="我还没有" + label + "，可以请登记成员添加。"
        )
    if "choices" in found:
        names = found["choices"]
        return dict(
            ok=False,
            clarify="item",
            choices=names,
            text="你想查哪一个？" + "、".join(names) + "。",
        )
    item, value = found["item"], found["text"]
    if kind == "wifi":
        return dict(
            ok=True,
            local_only=True,
            text="访客 WiFi 密码",
            display=[value, "请留意字母大小写"],
            speech=spell_password(value),
        )
    facts = {"公开项目": item, "单价" if kind == "price" else "内容": value}
    required = (item, value) if kind == "price" else ()
    text = f"{item}，{value}。"
    extra = {}
    if kind == "price":
        extra["price_item"] = item
        q = intent.get("quantity")
        if q and isinstance(q, str):
            total = _total(value, q)
            if total:
                facts.update(数量=q, 合计=total)
                text += f"{q}一共{total}。"
                required += (q, total)
            else:
                text += "这条记录没法按你说的数量准确换算。"
                extra["local_only"] = True
    return dict(ok=True, text=text, facts=facts, required=required, info_kind=kind, **extra)
