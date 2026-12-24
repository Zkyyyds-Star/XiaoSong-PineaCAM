"""在单个场景内匹配物品。云端可建议同义词，但不能选择记录或决定写入。"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

LEXICON = Path("/root/models/melotts/melotts-lexicon.txt")
_COLOR = re.compile(r"(?:深|浅)?[黑白红蓝黄绿紫粉橙灰棕金银褐青]色?|透明|玫瑰金")
_MODEL = re.compile(r"[a-z]*\d+[a-z0-9-]*|[零一二三四五六七八九十]+号")
_PARTS = (
    "保护套",
    "保护壳",
    "充电线",
    "数据线",
    "充电器",
    "电池",
    "键盘",
    "屏幕",
    "鼠标垫",
    "遥控器",
    "配件",
    "壳",
    "套",
    "袋",
    "包",
    "盒",
    "盖",
    "线",
    "架",
    "卡",
    "扣",
    "本芯",
    "芯",
)
_QUALIFIERS = (
    "大号",
    "小号",
    "办公",
    "开会",
    "会议",
    "绘画",
    "家用",
    "工作",
    "游戏",
    "备用",
    "台式",
    "纸质",
    "电子",
    "蓝牙",
    "有线",
    "无线",
    "车钥匙",
    "家门",
    "门禁",
    "汽车",
    "左边",
    "右边",
    "男士",
    "女士",
    "儿童",
)
_OWNER = re.compile(r"^(?:小|老|阿)[\u4e00-\u9fff]{1,2}(?=的)|^[^的]{1,5}(?=的)")
_PREFIX = re.compile(
    r"^(?:请问|我想知道|我刚才|我的|咱们的|请帮我找一下|刚才|刚刚|那个|这个|那台|这台|那把|这把|那本|这本|那只|这只|那部|这部|那支|这支|那件|这件|那张|这张|那一台|这一台|放在|搁在)+"
)
_GROUPS = {
    "笔记本": (
        "笔记本电脑",
        "笔电",
        "手提电脑",
        "便携式电脑",
        "便携电脑",
        "laptop",
        "notebook电脑",
        "手提式电脑",
    ),
    "手机": ("移动电话", "智能手机"),
    "充电宝": ("移动电源", "便携电源"),
    "充电器": ("充电头", "电源适配器"),
    "u盘": ("优盘", "usb闪存盘", "usb盘", "闪存盘"),
    "雨伞": ("伞",),
    "钥匙": ("钥匙串",),
    "遥控器": ("遥控板",),
    "身份证": ("居民身份证",),
    "耳机": ("耳麦",),
    "鼠标": ("鼠标器",),
}
_KINDS = {word: group for group, words in _GROUPS.items() for word in (group, *words)}
_KINDS["电脑"] = "笔记本"
_SHORT = {
    "笔记本": (
        "本子",
        "笔记薄",
        "笔记簿",
        "笔计本",
        "笔记夲",
        "笔记木",
        "记事本",
        "手提",
        "notebook",
    ),
    "电源线": ("电线",),
    "水杯": ("杯子", "保温杯", "茶杯"),
    "门禁卡": ("门卡", "工卡"),
}


def clean(name):
    if not isinstance(name, str):
        return ""
    text = unicodedata.normalize("NFKC", name).casefold()
    text = re.sub(r"[\s，。,.、!！?？:：'\"“”‘’]+", "", text)
    stripped = _PREFIX.sub("", text)
    text = (stripped or text).replace("用的", "").removesuffix("来着")
    return re.sub(r"([黑白红蓝黄绿紫粉橙灰棕金银褐青])色的?", r"\1", text)


def compatible(left, right, *, same_sound=False):
    """颜色、型号、归属、用途与配件不由相似度猜测。"""
    a, b = clean(left), clean(right)
    if not a or not b:
        return False
    if a == b:
        return True
    if a in _KINDS and b in _KINDS:
        return _KINDS[a] == _KINDS[b]
    for pattern in (_COLOR, _MODEL, _OWNER):
        if pattern.findall(a) != pattern.findall(b):
            return False
    if any((p in a) != (p in b) for p in _QUALIFIERS):
        return False
    if any(a.endswith(p) != b.endswith(p) for p in _PARTS) and not (
        same_sound and a.endswith(_PARTS) != b.endswith(_PARTS)
    ):
        return False
    return True


@lru_cache(maxsize=1)
def sounds(path=LEXICON):
    """复用板端中文词典。只取单字读音，缺失时继续按文字和别名匹配。"""
    result = {}
    try:
        with path.open(encoding="utf8", errors="ignore") as f:
            for line in f:
                if len(line) < 3 or line[1] != " " or not "\u3400" <= line[0] <= "\u9fff":
                    continue
                parts = line.split()
                syllable = "".join(x for x in parts[1:] if not x.isdigit())
                if syllable:
                    result[line[0]] = syllable
    except OSError:
        pass
    return result


def homophone(a, b):
    if len(a) != len(b) or len(a) < 2 or sum(x != y for x, y in zip(a, b)) != 1:
        return False
    d = sounds()
    return all(x == y or (x in d and d[x] == d.get(y)) for x, y in zip(a, b))


class ItemMatcher:
    def __init__(self, aliases):
        self.aliases = {s: root for root, words in _GROUPS.items() for s in words}
        self.aliases.update(
            {clean(k): clean(v) for k, v in aliases.items() if clean(k) and clean(v)}
        )
        self.suffixes = sorted((s for s in self.aliases if s in _KINDS), key=len, reverse=True)
        self.canonical = set(self.aliases.values())

    def key(self, name):
        value = clean(name)
        if value in self.aliases:
            return self.aliases[value]
        if value in self.canonical or value.endswith(tuple(_GROUPS)):
            return value
        for suffix in self.suffixes:
            if len(suffix) >= 2 and value.endswith(suffix):
                prefix = value[: -len(suffix)]
                if suffix == "电脑" and prefix.endswith(("台式", "平板", "一体机", "台式机")):
                    continue
                if prefix.endswith(self.aliases[suffix]):
                    continue
                return prefix + self.aliases[suffix]
        return value

    def find(self, query, keys, hints=(), *, writing=False):
        """返回按时间从新到旧的候选键和是否需要再问。"""
        q = self.key(query)
        if not q:
            return [], False
        if q in keys:
            return [q], False
        synonyms = {self.key(h) for h in hints if isinstance(h, str) and compatible(query, h)}
        short = set()
        for root, words in _SHORT.items():
            if q == root or q in words:
                short.update((root, *words))
        direct = []
        possible = []
        for key in keys:
            if min(len(key), len(q)) >= 2 and key.endswith(q):
                direct.append(key)
                continue
            phonetic = len(key) >= 3 and homophone(q, key)
            if not compatible(q, key, same_sound=phonetic):
                continue
            if phonetic:
                direct.append(key)
                continue
            if key in short or key in synonyms:
                (possible if writing else direct).append(key)
                continue
            if not writing and len(key) >= 2 and q.endswith(key):
                possible.append(key)
                continue
            if min(len(q), len(key)) >= 3 and abs(len(q) - len(key)) <= 1:
                similarity = SequenceMatcher(None, q, key, autojunk=False).ratio()
                if similarity >= 0.75 or (
                    similarity >= 0.66 and q[:2] == key[:2] and not writing
                ):
                    possible.append(key)
        if direct:
            return direct, len(direct) > 1
        return possible, bool(possible)
