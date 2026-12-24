"""星光小精灵。纯视图，不读取成员资料、不保留私人对话，也不持有相机或麦克风。"""

from __future__ import annotations

import math
import time
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ART = Path(__file__).resolve().parents[1] / "assets" / "star"
W, H = 640, 480
FONT = "/maixapp/share/font/SourceHanSansCN-Regular.otf"
INK = "#fffaf1"
MUTED = "#c4d9fc"
GOLD = "#ffe5a0"
PLUM = "#27244a"
NAMES = ("mail", "listen", "think", "sleep")
HOME = (("mail", "留言"), ("remind", "提醒"), ("query", "查询"), ("more", "更多"))
MIC = (18, 382, 271, 462)
BACK = (18, 71, 146, 132)
TILES = [(a, b, a + 154, b + 177) for b in (79, 274) for a in (296, 467)]
ROWS = [(274, b, 622, b + 75) for b in (117, 205, 293, 381)]


def scale(width, height):
    f = min(width / W, height / H)
    return f, (width - round(W * f)) // 2, (height - round(H * f)) // 2


def hits(page, items):
    if page != "home":
        yield "back", BACK
    yield "talk", MIC
    for (key, _), rect in zip(items, TILES if page == "home" else ROWS):
        yield key, rect


def hit(width, height, page, x, y, items):
    f, left, t = scale(width, height)
    x, y = (x - left) / f, (y - t) / f
    for k, (a, b, c, d) in hits(page, items):
        if a <= x < c and b <= y < d:
            return k
    return None


def _pose(title):
    if any(s in title for s in ("新留言", "有留言", "转达", "信箱", "收信", "留言")):
        return "mail"
    if any(s in title for s in ("低电", "充电", "电量")):
        return "sleep"
    if any(s in title for s in ("准备", "理解", "查询", "核对", "思考", "加载")):
        return "think"
    if any(s in title for s in ("请说", "我在", "说话", "倾听", "录入", "收音")):
        return "listen"
    return "home"


def _wifi():
    try:
        return Path("/sys/class/net/wlan0/operstate").read_text().strip() == "up"
    except OSError:
        return False


def _rect(d, b, r, fill, outline=None, w=1):
    d.rounded_rectangle(b, r, fill=fill, outline=outline, width=w)


def _spark(d, x, y, size, color):
    d.polygon(
        [
            (x, y - size),
            (x + size * 0.24, y - size * 0.24),
            (x + size * 0.78, y),
            (x + size * 0.24, y + size * 0.24),
            (x, y + size),
            (x - size * 0.24, y + size * 0.24),
            (x - size * 0.78, y),
            (x - size * 0.24, y - size * 0.24),
        ],
        fill=color,
    )


@lru_cache(16)
def _glass(width, height, lit=False, rounding=28):
    """按钮背景只构建一次。预乘透明度的顶边高光适配深色背景。"""
    ss = 2
    im = Image.new("RGBA", (width * ss, height * ss))
    d = ImageDraw.Draw(im)
    box = (0, 0, width * ss - 1, height * ss - 1)
    _rect(d, box, rounding * ss, (44, 76, 135, 243) if not lit else (78, 106, 169, 251))
    d2 = ImageDraw.Draw(im)
    _rect(
        d2,
        (4, 4, width * ss - 5, height * ss - 5),
        max(1, rounding * ss - 4),
        (23, 46, 94, 235) if not lit else (66, 85, 155, 249),
    )
    _rect(
        d2,
        box,
        rounding * ss,
        None,
        (136, 163, 233, 245) if not lit else (255, 229, 163, 255),
        4 if not lit else 7,
    )
    _rect(
        d2,
        (5, 5, width * ss - 6, height * ss - 6),
        rounding * ss - 5,
        None,
        (91, 127, 196, 216),
        2,
    )
    return im.resize((width, height), Image.Resampling.LANCZOS)


def _panel(im, rect, lit=False, r=26):
    a, b, c, e = rect
    tile = _glass(c - a, e - b, lit, r)
    im.paste(tile, (a, b), tile)


@lru_cache(8)
def _glyph(key):
    """独立渲染图标，使用通用几何图标，不依赖系统 Emoji 字体。"""
    s = 3
    im = Image.new("RGBA", (80 * s, 80 * s))
    d = ImageDraw.Draw(im)

    def xy(v):
        return tuple(round(i * s) for i in v)

    def path(points, c, w=4):
        d.line(xy(points), fill=c, width=w * s, joint="curve")

    def disk(rect, c, stroke=None, w=4):
        d.ellipse(xy(rect), fill=c, outline=stroke, width=w * s)

    def rr(rect, r, c, stroke=None, w=4):
        _rect(d, xy(rect), r * s, c, stroke, w * s)

    if key == "mail":
        rr((6, 16, 74, 65), 9, "#ffefd0", "#fff7e8", 3)
        path([9, 22, 40, 45, 71, 22], "#b38479", 3)
        d.polygon(xy([30, 41, 50, 41, 40, 53]), "#f17383")
        for x in (35, 45):
            disk((x - 6, 35, x + 6, 47), "#f17383")
    elif key == "remind":
        disk((33, 5, 47, 20), GOLD)
        disk((31, 56, 49, 74), "#ffb568")
        rr((16, 13, 64, 59), 23, "#ffda83")
        rr((15, 36, 65, 58), 6, "#ffda83")
        rr((8, 51, 72, 63), 6, "#ffeaac")
        d.arc(xy((24, 21, 56, 51)), 190, 260, "#fff7dc", width=4 * s)
    elif key == "query":
        path([50, 50, 70, 70], "#a9cffc", 11)
        disk((64, 64, 75, 75), "#a9cffc")
        disk((8, 6, 59, 57), "#245379", "#a8eee8", 6)
        d.arc(xy((18, 16, 48, 46)), 187, 260, "#d7ffff", width=3 * s)
    elif key == "more":
        for (x, y), c in zip(
            ((9, 9), (45, 9), (9, 45), (45, 45)), ("#d4c5ff", "#ffdc8f", "#a4e1f9", "#dfcfff")
        ):
            rr((x, y, x + 26, y + 26), 9, None, c, 5)
    else:
        rr((27, 5, 53, 48), 13, None, PLUM, 6)
        d.arc(xy((16, 10, 64, 60)), 0, 180, PLUM, width=6 * s)
        path([40, 59, 40, 72], PLUM, 6)
        path([27, 72, 53, 72], PLUM, 6)
    return im.resize((43, 43) if key == "talk" else (74, 74), Image.Resampling.LANCZOS)


class Screen:
    """固定 640×480 设计坐标。只缓存不含用户信息的主页和原画。"""

    def __init__(self, width=640, height=480, font=FONT, *, bold=None, art=ART):
        self.width, self.height = width, height
        self.font = font
        self.bold = bold or font
        self.fonts = {}
        self.level = None
        self.charging = False
        self.online = False
        self.clock = ""
        self.last_poll = -100.0
        self._backgrounds = {}
        self._home = None
        self._key = None
        self._dirty = True
        self.art = Path(art)
        self._font(30)
        self._load()

    def _load(self):
        with Image.open(self.art / "home.png") as im:
            self._backgrounds["home"] = im.convert("RGB").resize(
                (W, H), Image.Resampling.LANCZOS
            )
        # 四个独立绘制的姿态按 sprite 图集坐标装载，后续切换无磁盘或网络访问。
        with Image.open(self.art / "poses.png") as im:
            w, h = im.width // 2, im.height // 2
            for i, name in enumerate(NAMES):
                x, y = i % 2 * w, i // 2 * h
                self._backgrounds[name] = (
                    im.crop((x, y, x + w, y + h))
                    .convert("RGB")
                    .resize((W, H), Image.Resampling.BILINEAR)
                )

    def _font(self, size, heavy=False):
        key = (size, heavy)
        if key not in self.fonts:
            self.fonts[key] = ImageFont.truetype(str(self.bold if heavy else self.font), size)
        return self.fonts[key]

    def _text(self, d, cx, cy, s, size, color=INK, *, heavy=False, limit=None, left=False):
        s = str(s)
        f = self._font(size, heavy)
        if limit:
            while size > 20 and d.textlength(s, font=f) > limit:
                size -= 2
                f = self._font(size, heavy)
            if d.textlength(s, font=f) > limit:
                while s and d.textlength(s + "…", font=f) > limit:
                    s = s[:-1]
                s += "…"
        a, b, c, e = d.textbbox((0, 0), s, font=f)
        d.text(
            (round(cx - a if left else cx - (a + c) / 2), round(cy - (b + e) / 2)),
            s,
            font=f,
            fill=color,
            stroke_width=int(heavy and self.bold == self.font),
            stroke_fill=color,
        )

    def poll(self, now):
        if now - self.last_poll < 3:
            return
        self.last_poll = now
        self.online = _wifi()
        self.clock = time.strftime("%H:%M")

    def status(self, level, charging):
        self.level = level if isinstance(level, (int, float)) and 0 <= level <= 100 else None
        self.charging = bool(charging)

    def _bar(self, d):
        self._text(d, 19, 31, self.clock, 34, heavy=True, left=True)
        white = INK if self.online else "#acb4d4"
        for r in (9, 16, 23):
            d.arc((499 - r, 42 - r, 499 + r, 42 + r), 220, 320, white, width=4)
        d.ellipse((496, 39, 502, 45), white)
        if not self.online:
            d.line((483, 15, 515, 47), fill="#ffbc9c", width=3)
        level = self.level
        _rect(d, (578, 21, 617, 42), 5, None, INK, 2)
        _rect(d, (619, 27, 622, 36), 1, INK)
        if level is not None:
            self._text(d, 549, 31, f"{round(level)}%", 19)
            if level > 0:
                _rect(
                    d,
                    (582, 25, 582 + round(31 * level / 100), 38),
                    2,
                    "#88f2bc" if self.charging else "#ff937b" if level <= 20 else INK,
                )
        else:
            self._text(d, 597, 31, "?", 16)
        if self.charging:
            d.polygon(
                [(600, 18), (590, 33), (597, 33), (595, 44), (607, 29), (600, 29)],
                fill="#1b3556",
            )

    def _talk(self, im, d, pressed):
        _rect(d, MIC, 40, "#ffda92" if pressed == "talk" else "#fff2d9", "#fffcef", 3)
        mic = _glyph("talk")
        im.paste(mic, (38, 400), mic)
        self._text(d, 167, 422, "点我说话", 34, PLUM, heavy=True)

    def _frame(self, page, title, items, pressed):
        home = page == "home"
        pose = "home" if home else _pose(title)
        im = self._backgrounds[pose].copy()
        d = ImageDraw.Draw(im)
        self._bar(d)
        self._talk(im, d, pressed)
        if not home:
            _panel(im, BACK, pressed == "back", 25)
            d.line([(46, 91), (36, 101), (46, 111)], fill=INK, width=4)
            self._text(d, 93, 101, "返回", 25, heavy=True)
            self._text(d, 447, 79, title, 31, GOLD, heavy=True, limit=339)
        for i, ((key, label), box) in enumerate(zip(items, TILES if home else ROWS)):
            a, b, c, e = box
            _panel(im, box, key == pressed, 29 if home else 22)
            if home:
                ico = _glyph(HOME[i][0])
                im.paste(ico, ((a + c) // 2 - 37, b + 24), ico)
                self._text(d, (a + c) // 2, b + 132, label, 34, heavy=True, limit=c - a - 8)
            else:
                self._text(d, a + 22, (b + e) // 2, label, 29, heavy=True, limit=280, left=True)
                d.line(
                    [(c - 32, b + 29), (c - 23, b + 38), (c - 32, b + 47)], fill=MUTED, width=3
                )
        return im

    def fit(self, im):
        if (self.width, self.height) == (W, H):
            return im
        scale_factor, left, t = scale(self.width, self.height)
        result = Image.new("RGB", (self.width, self.height), "#07132a")
        result.paste(
            im.resize(
                (round(W * scale_factor), round(H * scale_factor)), Image.Resampling.BILINEAR
            ),
            (left, t),
        )
        return result

    def menu(self, page, title, items, *, pressed=None, now=None, private=False):
        now = time.monotonic() if now is None else now
        self.poll(now)
        home = page == "home" and not private and tuple(items) == HOME and not pressed
        if home:
            key = (self.clock, self.level, self.charging, self.online)
            if self._home is None or self._key != key:
                self._home = self._frame(page, title, items, None)
                self._key = key
            im = self._home.copy()
            d = ImageDraw.Draw(im)
            for i, (x, y) in enumerate(
                ((25, 118), (254, 82), (62, 345), (254, 330), (118, 55))
            ):
                s = math.sin(now * 2.6 + i * 1.93)
                _spark(d, x, round(y + 3 * s), round(4 + 3 * s), GOLD if i % 2 else INK)
        else:
            im = self._frame(page, title, items, pressed)
        self._dirty = False
        return self.fit(im)

    def _lines(self, d, lines, size, width):
        f = self._font(size)
        rows = []
        for line in lines:
            chars = []
            span = 0
            for ch in str(line)[:480]:
                length = d.textlength(ch, font=f)
                if ch == "\n" or span + length > width:
                    rows.append("".join(chars))
                    chars = []
                    span = 0
                    if ch == "\n":
                        continue
                chars.append(ch)
                span += length
            if chars:
                rows.append("".join(chars))
        return rows

    def message(self, title, lines, *, now=None):
        """不缓存正文。在收音、处理、留言、低电时显示各自的精灵动作。"""
        self._dirty = True
        self.poll(time.monotonic() if now is None else now)
        title = title.split("·")[-1].strip().removeprefix("小松  /  ")
        pose = _pose(title)
        im = self._backgrounds[pose].copy()
        d = ImageDraw.Draw(im)
        self._bar(d)
        _panel(im, (276, 74, 622, 455), False, 31)
        self._text(d, 449, 118, title, 31, GOLD, heavy=True, limit=309)
        d.line((304, 156, 594, 156), fill="#5777ab", width=2)
        lines = [
            {
                "提示不会把留言标成已读": "听完才会标为已读",
                "等我说完“请说”再开口": "请等我说完再开口",
            }.get(str(s), str(s))
            for s in lines
        ]
        for size in (29, 26, 23, 21):
            rows = self._lines(d, lines, size, 300)
            step = size + 11
            if len(rows) * step <= 262 and (
                size == 21 or not any(len(row) == 1 for row in rows)
            ):
                break
        n = 262 // step
        if len(rows) > n:
            rows = rows[:n]
            rows[-1] = rows[-1][:-1] + "…"
        start = 295 - (len(rows) - 1) * step / 2
        for i, s in enumerate(rows):
            self._text(
                d,
                449,
                start + i * step,
                s,
                size,
                INK if i == 0 or len(rows) > 3 else MUTED,
                limit=306,
            )
        return self.fit(im)
