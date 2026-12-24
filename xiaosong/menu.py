"""已登记设备直接进入星光主页。新设备可在本机完成首次录入。"""

import sqlite3
import time
from contextlib import closing

from .settings import ROOT, load_active as load
from .vision import Vision, _check, screen_font, template_path


def _registered(cfg):
    """按成员计数，任一模板存在就可直接进入助手。菜单不读取特征。"""
    from .speaker import voice_path

    registered = {}
    for member in cfg["members"]:
        key = member["id"]
        modes = set()
        if template_path(cfg, key).is_file():
            modes.add("face")
        if voice_path(cfg, key).is_file():
            modes.add("voice")
        if modes:
            registered[key] = modes
    return registered


class _Panel:
    """按 640×480 设计，绘制和触点共用同一套坐标。"""

    def __init__(self, display, image, cfg):
        self.display, self.image = display, image
        self.scale = min(display.width() / 640, display.height() / 480)
        self.left = (display.width() - self.px(640)) // 2
        self.top = (display.height() - self.px(480)) // 2
        self.font, self.size = screen_font(image, display, cfg.get("vision", {}))
        self.bg, self.mint, self.gold, self.card, self.text, self.muted = (
            image.Color.from_rgb(*c)
            for c in (
                (13, 25, 57),
                (255, 236, 191),
                (251, 212, 136),
                (39, 58, 110),
                (245, 249, 255),
                (196, 210, 246),
            )
        )

    def px(self, n):
        return round(n * self.scale)

    def point(self, x, y):
        return self.left + self.px(x), self.top + self.px(y)

    def label(self, x, y, text, color, size=30):
        self.canvas.draw_string(
            *self.point(x, y),
            text,
            color,
            font=self.font,
            scale=self.px(size) / self.size,
            wrap=False,
        )

    def button(self, key, x, y, w, h, color):
        self.targets.append((key, x, y, x + w, y + h))
        a, b = self.point(x, y)
        w, h, r = self.px(w), self.px(h), self.px(14)
        self.canvas.draw_rect(a + r, b, w - 2 * r, h, color, -1)
        self.canvas.draw_rect(a, b + r, w, h - 2 * r, color, -1)
        for cx in (a + r, a + w - r - 1):
            for cy in (b + r, b + h - r - 1):
                self.canvas.draw_circle(cx, cy, r, color, -1)

    def begin(self, title):
        self.targets = []
        w, h = self.display.width(), self.display.height()
        self.canvas = self.image.Image(w, h)
        self.canvas.draw_rect(0, 0, w, h, self.bg, -1)
        for cx, cy, scale in ((49, 50, 21), (70, 30, 6), (25, 69, 4)):
            for dy in range(-scale, scale + 1):
                half = round(scale * (1 - abs(dy) / scale) ** 2)
                self.canvas.draw_line(
                    *self.point(cx - half, cy + dy),
                    *self.point(cx + half, cy + dy),
                    self.gold,
                    max(1, self.px(2)),
                )
        self.label(94, 25, title, self.text, 38)
        self.button("exit", 495, 16, 119, 66, self.card)
        self.label(527, 34, "退出", self.muted, 27)

    def home(self, cfg, enrolled):
        self.begin("小松")
        self.label(28, 103, "选择场景", self.muted, 23)
        for key, name, x in (("home", "家庭", 26), ("office", "办公室", 330)):
            active = cfg["scene"] == key
            self.button(key, x, 145, 284, 88, self.mint if active else self.card)
            ink = self.bg if active else self.text
            self.label(x + 26, 170, name, ink, 32)
            self.canvas.draw_circle(*self.point(x + 238, 189), self.px(13), ink, self.px(3))
            if active:
                self.canvas.draw_circle(*self.point(x + 238, 189), self.px(6), ink, -1)
        self.button("members", 26, 254, 588, 90, self.card)
        self.label(51, 281, "登记成员", self.text)
        total = len(cfg["members"])
        label = f"已登记  {len(enrolled)} / {total}" if enrolled else "访客可查，登记后可写"
        self.label(355, 286, label, self.mint if enrolled else self.gold, 23)
        self.label(569, 279, ">", self.muted)
        self.button("start", 26, 367, 588, 87, self.mint)
        self.label(251, 390, "启动小松", self.bg, 34)

    def members(self, cfg, enrolled, page, note):
        self.begin("登记成员")
        self.label(28, 95, note or f"{cfg['scene_name']}  ·  请选择要录入的成员", self.gold, 23)
        for i, member in enumerate(cfg["members"][page * 3 : page * 3 + 3]):
            y = 136 + 79 * i
            self.button(("member", member["id"]), 26, y, 588, 68, self.card)
            name = member["name"]
            self.label(48, y + 16, name if len(name) <= 5 else name[:4] + "…", self.text)
            self.label(203, y + 21, member["id"][:8], self.muted, 20)
            modes = enrolled.get(member["id"], set())
            for mode, title, x in (("face", "人脸", 317), ("voice", "声纹", 441)):
                done = mode in modes
                self.label(
                    x,
                    y + 21,
                    title + ("已录" if done else "未录"),
                    self.mint if done else self.gold,
                    22,
                )
            self.label(569, y + 14, ">", self.muted)
        self.button("back", 26, 388, 142, 68, self.card)
        self.label(69, 406, "返回", self.text, 27)
        if len(cfg["members"]) > 3:
            self.button("next", 180, 388, 150, 68, self.card)
            self.label(213, 406, "换一页", self.text, 27)
        self.button("run", 342, 388, 272, 68, self.mint)
        self.label(
            342 + (80 if enrolled else 53),
            406,
            "启动小松" if enrolled else "无需登记使用",
            self.bg,
            27,
        )

    def methods(self, cfg, member, modes):
        self.begin("选择录入方式")
        self.label(
            28,
            99,
            f"{cfg['scene_name']}  ·  {member['name']}   /   {member['id']}",
            self.gold,
            27,
        )
        for mode, title, x in (("face", "录入人脸", 26), ("voice", "录入声纹", 330)):
            self.button((mode, member["id"]), x, 155, 284, 155, self.card)
            self.label(x + 74, 182, title, self.text, 34)
            done = mode in modes
            self.label(
                x + 94,
                244,
                "已经录入" if done else "尚未录入",
                self.mint if done else self.gold,
                24,
            )
        self.label(28, 331, "任选一种即可认人，也可以两种都录。", self.muted, 24)
        self.button("back", 26, 388, 588, 68, self.mint)
        self.label(238, 405, "返回成员列表", self.bg, 27)

    def pick(self, touch, app, deadline=None):
        _check(self.display.show(self.canvas), "显示启动页")
        time.sleep(0.15)
        touch.clear()
        held = None
        while not app.need_exit() and (deadline is None or time.monotonic() < deadline):
            x, y, pressed = touch.read()
            if pressed:
                x, y = (x - self.left) / self.scale, (y - self.top) / self.scale
                hit = next(
                    (k for k, a, b, c, d in self.targets if a <= x < c and b <= y < d), False
                )
                # 按下和松开只产生一次动作，拖出原按钮则取消。
                held = hit if held is None or held == hit else False
            elif held:
                return held
            else:
                held = None
            time.sleep(0.015)
        return "exit"


def _choose(cfg, listing=False, note="", *, new_scene=False):
    from maix import app, display, image, touchscreen

    page, selected = 0, None
    deadline = time.monotonic() + 45 if new_scene else None
    with closing(display.Display()) as disp, closing(touchscreen.TouchScreen()) as touch:
        panel = _Panel(disp, image, cfg)
        while True:
            enrolled = _registered(cfg)
            if selected is not None:
                panel.methods(cfg, selected, enrolled.get(selected["id"], set()))
            elif listing:
                panel.members(cfg, enrolled, page, note)
            else:
                panel.home(cfg, enrolled)
            key = panel.pick(touch, app, deadline)
            note = ""
            if key in ("home", "office"):
                cfg = load(ROOT / "config" / (key + ".json"))
            elif key == "members" or key == "start" and not enrolled:
                listing, page = True, 0
            elif isinstance(key, tuple) and key[0] == "member":
                # 首位成员录入后，初始引导只允许启动，管理需回到主页核验。
                if enrolled:
                    note = "启动后请在更多中核验身份"
                    continue
                selected = next(m for m in cfg["members"] if m["id"] == key[1])
            elif key == "back":
                if new_scene and selected is None:
                    return cfg, "exit"
                listing, selected = selected is not None, None
            elif key == "next":
                page = (page + 1) % ((len(cfg["members"]) + 2) // 3)
            else:
                return cfg, key


def enroll(cfg, mode, member):
    """录入期间由单一页面独占摄像头或音频。确认流程由各驱动提供。"""
    if mode not in ("face", "voice", "supplement"):
        return "未识别录入方式，请重新选择"
    kind = "声纹" if mode == "voice" else "人脸"
    try:
        if mode == "voice":
            from .speaker import enroll_voice

            saved = enroll_voice(cfg, member)
        else:
            with closing(Vision(cfg)) as vision:
                if mode == "supplement":
                    if member not in vision.templates:
                        return "请先录入本人的人脸"
                    if not vision.can_supplement(member):
                        return "无法继续补录，已保留原样本"
                    if vision.enroll(member, supplement=True):
                        return "人脸补录完成，原样本已保留"
                    return "本次未补录，原样本已保留"
                saved = vision.enroll(member)
        return f"{kind}录入完成" if saved else "未完成录入，可重新选择"
    except ValueError:
        return f"未保存，请核对成员及{kind}样本"
    except (RuntimeError, OSError, sqlite3.Error):
        device = "麦克风" if mode == "voice" else "摄像头"
        return f"录入失败，请检查{device}及存储"


def switch_scene(current, target):
    """新场景需现场完成首次登记。取消或超时仍在原场景，防止开放管理入口。"""
    if not _registered(target):
        _, key = _choose(target, True, "首次切换请先登记，返回可取消", new_scene=True)
        if not isinstance(key, tuple):
            return current, "已保留原场景"
        note = enroll(target, *key)
        if not _registered(target):
            return current, note + "，已保留原场景"
    return target, "已切换到" + target.get("scene_name", "")


def main():
    from maix import app

    cfg = load(ROOT / "config" / "home.json")
    from .runtime import run

    if not app.need_exit():
        for profile in (cfg, load(ROOT / "config" / "office.json")):
            if _registered(profile):
                return run(profile)
    note = ""
    while not app.need_exit():
        cfg, key = _choose(cfg, bool(note), note)
        if key == "exit" or app.need_exit():
            break
        if key in ("run", "start"):
            return run(cfg)
        note = enroll(cfg, *key)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
