"""按场景保存主动公布的资料。只更新完整题名，别名及部分匹配仅供查询。"""

from __future__ import annotations

import re
import unicodedata

from .info_intent import WIFI_ITEM, valid_price

SCHEMA = """
CREATE TABLE IF NOT EXISTS public_knowledge(
    id INTEGER PRIMARY KEY,
    scene TEXT NOT NULL,
    author TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('wifi','price','fact')),
    item_key TEXT NOT NULL,
    item TEXT NOT NULL,
    body TEXT NOT NULL,
    updated REAL NOT NULL,
    UNIQUE(scene,kind,item_key),
    CHECK(kind <> 'wifi' OR (item_key='wifi' AND item='访客WiFi密码')),
    FOREIGN KEY(scene,author) REFERENCES members(scene,member_id)
);
"""

_NETWORK = r"(?:访客|宾客|客人|来宾|公共|游客)?(?:wi[-‐]?fi|无线网(?:络)?|无线|上网|网络)"
_WIFI = re.compile(_NETWORK + r"的?(?:密码|口令|密钥)")
_SECRET = re.compile(
    r"密码|口令|密钥|秘钥|令牌|验证码|动态码|校验码|安全码|支付码|门禁码|开门码|登录码"
    r"|银行卡|信用卡|储蓄卡|卡号|[账帐][户号]|身份证号|个人识别码"
    r"|password|passcode|passwd|passphrase|apikey|accesstoken|secretkey|privatekey|bankcard"
    r"|(?<![a-z])(?:pin|psk|pwd|cvv|otp|token)(?![a-z])"
    r"|\d{13,}"
)
_FACT_ALIASES = {
    "营业时间": (
        "开门时间",
        "闭店时间",
        "关门时间",
        "营业时段",
        "打烊时间",
        "开放时间",
        "营业时间表",
    ),
    "工作时间": ("上班时间", "办公时间", "上班时段"),
    "前台电话": (
        "电话",
        "电话号码",
        "联系电话",
        "前台号码",
        "前台联系方式",
        "前台电话号码",
        "联系方式",
    ),
    "营业地址": ("地址", "店铺地址", "店面地址", "门店地址", "门店位置", "店址"),
    "停车位置": ("停车地点", "停车场位置", "停车场地址"),
    "洗手间位置": ("厕所位置", "卫生间位置"),
}
_ALIASES = {alias: name for name, names in _FACT_ALIASES.items() for alias in names}
_PRODUCT_WORDS = {
    "美式咖啡": "美式咖啡",
    "美式": "美式咖啡",
    "拿铁咖啡": "拿铁咖啡",
    "拿铁": "拿铁咖啡",
    "卡布奇诺咖啡": "卡布奇诺咖啡",
    "卡布奇诺": "卡布奇诺咖啡",
    "优盘": "u盘",
    "usb闪存盘": "u盘",
    "移动电源": "充电宝",
    "手提电脑": "笔记本电脑",
    "笔电": "笔记本电脑",
    "coca-cola": "可口可乐",
    "cocacola": "可口可乐",
    "pepsi": "百事可乐",
}
_PRODUCT = re.compile("|".join(map(re.escape, _PRODUCT_WORDS)))
_SPEC = re.compile(
    r"超大杯|特大杯|[大中小][杯瓶袋包份盒号]|[冰热冷温]饮|去冰|少冰|无糖|低糖|全糖"
    r"|\d+(?:\.\d+)?(?:ml|kg|g|l|号|瓶|片|袋|件|包|杯|盒|罐|份)?"
)
_UNITS = {"毫升": "ml", "升": "l", "千克": "kg", "公斤": "kg", "克": "g"}


def _key(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split()).strip("。!?,")


def contains_secret(text) -> bool:
    """过滤显式口令和账号信息，包括被空格、标点分隔的关键词。"""
    if not isinstance(text, str):
        return False
    value = _key(text)
    compact = re.sub(r"[\W_]", "", value)
    return bool(
        _SECRET.search(compact)
        or _SECRET.search(value)
        or re.fullmatch(_NETWORK, value)
        or re.search(r"(?:wi[-‐]?fi|无线网(?:络)?)(?:是|为|改成|设成|[:=])", value)
        or re.search(r"(?:wifi|无线网(?:络)?)[a-z0-9零一二三四五六七八九幺]", compact)
    )


def _valid(text, limit):
    return (
        isinstance(text, str)
        and 0 < len(text) <= limit
        and text.isprintable()
        and bool(text.strip())
    )


def publish(db, scene, actor, kind, item, text, now) -> int:
    """由 Core 在同一事务中写入事件。即使更新已有记录也重新检查登记状态。"""
    if not _valid(actor, 96) or actor == "@guest":
        raise ValueError("请先用已登记的身份发布资料。")
    if not _valid(scene, 96) or kind not in ("wifi", "price", "fact"):
        raise ValueError("请确认发布的场景和资料类别。")
    if type(now) not in (float, int) or not 0 <= now <= 253402214399:
        raise ValueError("请检查设备时间。")
    if not _valid(item, 100):
        raise ValueError("请说清要发布的资料名称。")
    item = item.strip()
    key = _key(item)
    if kind == "wifi":
        if not _WIFI.fullmatch(key):
            raise ValueError("仅能公布访客无线网络的密码。")
        if not _valid(text, 63) or not text.isascii():
            raise ValueError("访客网络密码需要一到六十三个可显示的英文字符、数字或符号。")
        item, key = WIFI_ITEM, "wifi"
    else:
        if not key or not any(c.isalnum() for c in key) or not _valid(text, 500):
            raise ValueError("请说清资料名称和内容。")
        text = text.strip()
        if contains_secret(item) or contains_secret(text) or contains_secret(item + text):
            raise ValueError("普通公示资料不能包含账号、卡号或口令。")
        if kind == "price" and not valid_price(text):
            raise ValueError("请说清商品的金额和计价单位。")

    # 检查成员和覆盖写入在同一条语句执行。数据库中每个题目只有一条现值。
    cur = db.execute(
        """
        INSERT INTO public_knowledge(scene,author,kind,item_key,item,body,updated)
        SELECT scene,member_id,?,?,?,?,? FROM members
        WHERE scene=? AND member_id=? AND active=1
        ON CONFLICT(scene,kind,item_key) DO UPDATE SET
            author=excluded.author,body=excluded.body,updated=excluded.updated
        """,
        (kind, key, item, text, now, scene, actor),
    )
    if cur.rowcount != 1:
        raise ValueError("请先用已登记的身份发布资料。")
    # SQLite 更新冲突行时 lastrowid 可能属于上一条无关的插入。
    return db.execute(
        "SELECT id FROM public_knowledge WHERE scene=? AND kind=? AND item_key=?",
        (scene, kind, key),
    ).fetchone()[0]


def _query_name(key, kind):
    if kind == "fact":
        return _ALIASES.get(key, key)
    key = _PRODUCT.sub(lambda m: _PRODUCT_WORDS[m[0]], key)
    return re.sub(r"(?<=\d)(毫升|千克|公斤|升|克)", lambda m: _UNITS[m[0]], key)


def _matches(query, candidate):
    # 同一商品的规格可以前置或后置。500 毫升不能命中 1500 毫升。
    specs = _SPEC.findall(query)
    if specs:
        if sorted(specs) != sorted(_SPEC.findall(candidate)):
            return False
        query = _SPEC.sub("", query)
        candidate = _SPEC.sub("", candidate)
    return (
        query == candidate
        or (len(query) >= 2 and query in candidate)
        or (query in ("水", "茶", "奶", "酒") and candidate.endswith(query))
    )


def lookup(db, scene, kind, item) -> dict:
    """查询仅限指定类别。歧义时只返回题名，不取出任何一项的正文。"""
    if not _valid(scene, 96) or not _valid(item, 100) or kind not in ("wifi", "price", "fact"):
        return {}
    key = _key(item)
    if kind == "wifi":
        if not _WIFI.fullmatch(key):
            return {}
        key = "wifi"
    elif not key or contains_secret(item):
        return {}

    def find(name):
        row = db.execute(
            "SELECT item,kind,body FROM public_knowledge WHERE scene=? AND kind=? AND item_key=?",
            (scene, kind, name),
        ).fetchone()
        return {"item": row[0], "kind": row[1], "text": row[2]} if row else {}

    exact = find(key)
    if exact or kind == "wifi":
        return exact
    query = _query_name(key, kind)
    same, related = [], []
    rows = db.execute(
        """SELECT item_key,item FROM public_knowledge
           WHERE scene=? AND kind=? ORDER BY updated DESC,id DESC""",
        (scene, kind),
    )
    for name, title in rows:
        candidate = _query_name(name, kind)
        if candidate == query:
            same.append((name, title))
        elif _matches(query, candidate):
            related.append((name, title))
    choices = same or related
    if len(choices) == 1:
        return find(choices[0][0])
    if choices:
        return {"choices": [title for _, title in choices[:3]]}
    return {}


def catalog(db, scene, kind) -> list[str]:
    """语音目录只列本场景最近发布的普通题目或商品。"""
    if kind not in ("fact", "price") or not _valid(scene, 96):
        return []
    return [
        row[0]
        for row in db.execute(
            """SELECT item FROM public_knowledge
               WHERE scene=? AND kind=? ORDER BY updated DESC,id DESC LIMIT 8""",
            (scene, kind),
        )
    ]
