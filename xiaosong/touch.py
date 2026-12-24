"""板端功能中心。控件只传递用户选择，身份与提交仍由本轮采样和业务层决定。"""

from __future__ import annotations

import os
import re
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic

from . import family, knowledge, member_names
from .voice_words import EXTRA
from .info_intent import WIFI_ITEM, parse_info
from .intent import CLOCK, DELTA, EXIT, PUNCT, Unclear, clean, when

CUES = {
    "message": "请说要留的话。",
    "family": "请说想告诉大家的事。",
    "delay": "想提醒什么呢？请说。",
    "custom": "请说时间和要提醒的事。",
    "find": "请说要查的物品名称。",
    "lookup": "请说你想查的内容。",
    "note": "请说要记下的个人备忘。",
    "remember": "请说要记住的物品和位置。",
    "publish": "请说要公开的资料，密码请单独设置。",
    "verify": "请用登记的声音说，我要使用小松。",
    "member_name": EXTRA["member_name"],
}


@dataclass(frozen=True)
class Capture:
    kind: str
    value: str = ""
    owner: str | None = None
    # 极短姓名可能无法提取声纹。只在下一次本机核验期间暂存，不进日志或会话库。
    pending_name: str = field(default="", repr=False)

    @property
    def cue(self):
        return CUES[self.kind]

    def interpret(self, session, turn, text, extract):
        """按钮限定了操作类型。查询不能转成写入，模型也不能改动点选对象。"""
        raw = clean(text)
        if (
            not raw
            or len(raw) > 500
            or re.search(
                r"^(?:取消|算了|不发了|不记了|不用了|停止|撤销|不要了|别发了)(?:吧|啦)?$"
                r"|(?:算了|取消|不要了|不用了|别发了)(?:吧)?$",
                raw,
            )
        ):
            raise Unclear("好，这次没有保存。")
        if knowledge.contains_secret(text):
            raise Unclear("请单独使用访客无线网设置，其他操作不记录密码。")
        if self.kind == "member_name":
            return dict(action="member_name", text=text)
        if self.kind == "message":
            return dict(action="message", recipient=self.value, text=text.strip())
        if self.kind == "family":
            phrase = (
                text
                if re.match("^(?:告诉大家|给全家留言|给大家留言|通知大家)", raw)
                else "告诉大家，" + text
            )
            result = family.parse(phrase, turn["start"], session.parser.zone, extract)
            if result:
                return result
        if self.kind == "note":
            return dict(action="note", text=text.strip())
        if self.kind == "delay":
            if re.search(
                r"(?:分钟|小时|秒)后|提醒大家|通知大家|提醒所有人|^(?:取消|别|不要|不用)提醒",
                raw,
            ):
                raise Unclear("已经选好时间，只需说要提醒的事。")
            body = re.sub(r"^(?:提醒|叫)我[,， ]*", "", raw)
            due = "return" if self.value == "return" else turn["start"] + int(self.value)
            return dict(action="remind", when=due, public=False, text=body)
        if self.kind == "find":
            item = re.sub(r"(?:放)?(?:在)?(?:哪里|哪儿|哪)(?:了|呢)?$", "", raw)
            return dict(action="recall", item=item)
        if self.kind == "lookup":
            parsed = parse_info(text)
            if parsed and parsed["action"] == "lookup":
                return parsed
            if not parsed:
                return dict(action="lookup", kind=self.value or "fact", item=raw)
        if self.kind == "custom":
            stamp = DELTA.match(raw) or CLOCK.match(raw) or EXIT.match(raw)
            if stamp and not re.search("提醒|通知|叫我|大家|所有人", raw):
                due = when(stamp.group(), turn["start"], session.parser.zone)
                body = raw[stamp.end() :].strip(PUNCT)
                if body and due and body[0] not in "点分秒半":
                    return dict(action="remind", when=due, public=False, text=body)
        if self.kind in ("custom", "publish", "remember"):
            result = session.interpret(turn, text, extract)
            expected = {"custom": "remind", "publish": "publish", "remember": "remember"}
            if result["action"] == expected[self.kind] and result.get("kind") != "wifi":
                return result
        raise Unclear("没有执行，试试点我说话，再说一句完整的指令。")


def _short(label, limit=7):
    label = " ".join(str(label).split())
    return label[: limit - 1] + "…" if len(label) > limit else label


def _load_volume(file):
    try:
        value = int(file.read_text(encoding="ascii"))
        if value in (50, 80, 100):
            return value
    except (OSError, ValueError):
        pass
    return 100


def _store_volume(file, value):
    with TemporaryDirectory(dir=file.parent) as directory:
        temp = Path(directory) / "volume"
        temp.write_text(str(value), encoding="ascii")
        os.replace(temp, file)


HOME = [("mail", "留言"), ("remind", "提醒"), ("query", "查询"), ("more", "更多")]

PAGES = {
    "mail": ("留言", [("inbox", "听我的留言"), ("send", "给成员留言"), ("family", "全家留言")]),
    "remind": (
        "提醒",
        [("new", "新建提醒"), ("reminders", "我的待办"), ("cancel", "取消提醒")],
    ),
    "new": (
        "选择时间",
        [
            ("60", "一分钟后"),
            ("300", "五分钟后"),
            ("return", "下次出门"),
            ("custom", "自己说时间"),
        ],
    ),
    "query": (
        "查询",
        [
            ("weather", "西安天气"),
            ("objects", "物品位置"),
            ("facts", "公开资料"),
            ("notes_menu", "个人备忘"),
        ],
    ),
    "objects": (
        "物品和共享备忘",
        [("recent", "最近记录"), ("find", "说物品名称"), ("remember", "记录新位置")],
    ),
    "facts": (
        "公开资料",
        [
            ("fact", "日常资料"),
            ("price", "商品价格"),
            ("wifi", "访客无线网"),
            ("publish", "添加或更新"),
        ],
    ),
    "notes_menu": ("个人备忘", [("notes", "读我的备忘"), ("note", "记一条备忘")]),
    "more": (
        "更多",
        [
            ("members", "成员管理"),
            ("scenes", "切换场景"),
            ("volume", "播报音量"),
            ("quit", "退出小松"),
        ],
    ),
    "scenes": ("切换场景", [("home", "家庭"), ("office", "办公室")]),
    "volume": ("播报音量", [("50", "轻声 50%"), ("80", "适中 80%"), ("100", "正常 100%")]),
    "quit": ("确认退出小松？", [("exit", "确认退出"), ("back", "留在这里")]),
}
MANAGEMENT = {"members", "volume", "scenes", "quit"}
PRIVATE_ACTIONS = {"inbox", "notes", "reminders"}
LEVELS = {"50", "80", "100"}


class FaceAdvice:
    """仅记录短时的识别起伏。提示不提供任何权限，也不保留图像或特征。"""

    def __init__(self):
        self.cooldown = 0
        self.clear()

    def clear(self):
        self.person = None
        self.first = self.last = self.match = 0
        self.lost = 0
        self.known = self.stable = False

    def observe(self, d, now):
        v = d.vision
        if (
            now < self.cooldown or d.count != 1
            or getattr(v, "face_present", False) is not True
        ):
            self.clear()
            return
        member = d.face_in_frame
        if not 0 <= now - self.last <= d.frame_limit or (
            member and member != self.person
        ):
            self.clear()
        if member and member in d.core.enrolled:
            if self.person is None:
                if not getattr(v, "can_supplement", lambda _: False)(member):
                    return
                self.first, self.person = now, member
            self.stable |= d.core.actor == member
            self.match = now
        elif self.known:
            self.lost += 1
        if self.person and (now - self.match > 2 or now - self.first > 14):
            self.clear()
            return
        self.last, self.known = now, bool(member)

    def offer(self, now):
        return bool(
            self.person and self.lost >= 3 and self.stable
            and 4 <= now - self.first <= 14 and now - self.match <= 2
        )

    def dismiss(self, now):
        self.clear()
        self.cooldown = now + 600


class TouchFeed:
    """独占读取板载触摸。工作线程只提交短时事件，所有命中和授权留在主线程。"""

    def __init__(self, sensor, menu):
        self.sensor, self.menu = sensor, menu
        self.queue = deque()
        self.lock = Lock()
        self.stop = Event()
        self.worker = Thread(target=self._read, name="xs-touch", daemon=True)
        self.previous = None
        self.origin = None

    def start(self):
        self.worker.start()

    def close(self):
        self.stop.set()
        self.worker.join()

    def _read(self):
        while not self.stop.is_set():
            epoch = self.menu.epoch
            try:
                self.push(epoch, self.sensor.read())
            except (RuntimeError, OSError, ValueError):
                # 驱动短暂异常时废弃整次操作，不把丢失的采样当成抬手。
                self.origin = None
                self.stop.wait(0.05)
            self.stop.wait(0.01)

    def push(self, epoch, sample):
        x, y, pressed = sample
        event = (x, y, True) if pressed else None
        if event == self.previous:
            return
        if self.previous is None:
            self.origin = epoch
        self.previous = event
        with self.lock:
            if len(self.queue) >= 64:
                self.queue.clear()
                self.origin = None
            self.queue.append((monotonic(), self.origin, x, y, bool(pressed)))

    def drain(self):
        with self.lock:
            events, self.queue = self.queue, deque()
        return events


class Touch:
    """主线程上的菜单状态。每次重新进入受保护分支都核验，换人和闲置撤销权限。"""

    def __init__(self, device):
        self.d = device
        self.advice = FaceAdvice()
        self.volume_file = Path(device.cfg["data_dir"]) / "volume.percent"
        self.d.audio.level = _load_volume(self.volume_file) / 100
        self.page = "home"
        self.title = device.cfg.get("scene_name", "小松")
        self.items = HOME
        self.stack = []
        self.visible = self.pressed = None
        self.epoch = 0
        self.since = 0
        self.owner = self.voice_until = None
        self.name_draft = None
        self.selected = None
        self.rows = []
        self.index = 0

    def reset(self):
        self.stack.clear()
        self.owner = self.voice_until = self.selected = None
        self.name_draft = None
        self.rows = []
        self.index = 0
        self.page = "home"
        self.title = self.d.cfg.get("scene_name", "小松")
        self.items = HOME
        self.hide()

    def hide(self):
        if self.visible is not None:
            self.epoch += 1
        self.visible = self.pressed = None

    def notice(self, msg, now):
        self.reset()
        self.d.notice = msg
        self.d.hold = now + 3

    def go(self, key, now, title=None, items=None):
        if items is None:
            title, items = PAGES[key]
            if key == "mail" and self.d.core.scene != "home":
                items = items[:2]
            if key == "query":
                city = self.d.cfg.get("city", "").removesuffix("市")
                items = [("weather", _short(city + "天气")), *items[1:]]
            if key == "volume":
                title = f"音量 {round(self.d.audio.level * 100)}%"
            if key == "scenes":
                title = "当前" + self.d.cfg.get("scene_name", "")
        self.stack.append((self.page, self.title, self.items, self.rows, self.index))
        self.page, self.title, self.items = key, _short(title, 10), items
        self.rows, self.index = [], 0
        self.since = now
        self.hide()

    def back(self, now):
        if not self.stack or self.page in MANAGEMENT or self.page in ("send", "cancel", "name_confirm"):
            self.reset()
        else:
            self.page, self.title, self.items, self.rows, self.index = self.stack.pop()
            self.since = now
            self.hide()

    def listing(self, page, title, entries, now):
        if not entries:
            self.notice("这里暂时没有记录", now)
            return
        self.go(page, now, title, [])
        self.rows = entries
        self.paginate()

    def paginate(self):
        n = 3 if len(self.rows) > 4 else 4
        self.items = [
            (str(i), self.rows[i][0] if self.page in ("members", "send") else
             _short(self.rows[i][0], 10 if self.page == "cancel" else 7))
            for i in range(self.index, min(len(self.rows), self.index + n))
        ]
        if n == 3:
            more = self.index + n < len(self.rows)
            self.items.append(("next", "下一页" if more else "回第一页"))
        self.hide()

    def observe(self, now):
        if self.page == "face_help" and (
            self.d.count != 1 or not getattr(self.d.vision, "face_present", False)
            or now - self.since >= 15
        ):
            self.reset()
        if self.page == "heard" and (not self.d.receipt or now >= self.d.voice_window):
            self.reset()
        if self.page != "home" and not 0 <= now - self.since < 35:
            self.reset()
        if not self.owner:
            return
        if self.voice_until is not None:
            allowed = (
                now < self.voice_until
                and self.d.count == self.voice_count
                and self.d.last_frame is not None
                and 0 <= now - self.d.last_frame <= self.d.frame_limit
                and self.d.face_in_frame in (None, self.owner)
                and self.d.core.actor in (None, self.owner)
            )
        else:
            allowed = self.d.wake_member(now) == self.owner
        if not allowed:
            self.reset()

    def show(self, now):
        self.observe(now)
        d = self.d
        if (
            self.page == "home" and d.mode == "listen" and not self.pressed
            and not d.touched and not d.dialog.pending and not d.preview
            and not d.turn and not d.awake.is_set() and now >= d.voice_window
            and not d.pending and not d.ringing and (not d.timer or d.timer[1] - now > 15)
            and self.advice.offer(now)
        ):
            self.advice.dismiss(now)
            self.go("face_help", now, "人脸识别不稳定", [
                ("supplement", "补录人脸"), ("back", "稍后再说")
            ])
        self.d.last_screen = None
        state = self.d.battery.latest
        v = self.d.vision
        if hasattr(v, "set_status"):
            v.set_status(
                state.percent if state else None, bool(state and state.status == "Charging")
            )
        v.render_menu(
            self.page,
            self.title,
            self.items,
            private=bool(self.owner and self.voice_until is None),
            pressed=self.pressed,
            offset=self.index,
        )
        if self.visible is None:
            self.epoch += 1
            print("XS_TOUCH_MENU", self.page, flush=True)
        self.visible = (self.page, tuple(self.items), self.owner)

    def show_receipt(self, now):
        if self.page != "heard":
            self.reset()
            self.go("heard", now, "刚才听完了吗", [
                ("heard", "我已听完"), ("again", "再读一次"), ("later", "稍后再听")
            ])
        self.show(now)

    def delayed_navigation(self, stamp, age, x, y, pressed, queued):
        """仅为同页的公开导航和天气容忍短时阻塞，不能补触发麦克风或授权。"""
        if age > 1.8 or self.owner is not None or not self.visible:
            return False
        if self.page not in ("home", "query"):
            return False
        if pressed and not self.d.touched:
            # 已经积压的按下，必须和同批短按的抬起成对。长按或缺失抬起不追补。
            end = next((e for e in queued if not e[4]), None)
            if end is None or end[1] != self.epoch or not 0 <= end[0] - stamp <= 0.55:
                return False
        key = self.d.vision.hit_menu(self.page, x, y, self.items) if pressed else self.pressed
        return key is not None and key in dict(self.items)

    def handle(self, x, y, pressed, now):
        d = self.d
        self.observe(now)
        busy = (
            d.mode not in ("idle", "listen")
            or d.turn
            or d.pending
            or d.manual
            or d.direct
            or d.audio.listening.is_set()
            or d.cue.is_set()
            or d.awake.is_set()
            or d.ringing
        )
        if busy or not self.visible:
            if pressed != d.touched:
                print(
                    "XS_TOUCH_DOWN" if pressed else "XS_TOUCH_RELEASE",
                    "busy" if busy else "hidden",
                    flush=True,
                )
            self.pressed = None
            # 等待追问、密码确认、自动留言中断后仍可点屏幕继续。
            if (
                not busy
                and pressed
                and not d.touched
                and (
                    d.dialog.pending or d.dialog.local_next or d.preview or now < d.voice_window
                )
            ):
                self.capture(None)
            return
        if pressed:
            hit = d.vision.hit_menu(self.page, x, y, self.items)
            if not d.touched:
                self.pressed = hit
                print("XS_TOUCH_DOWN", "hit" if hit else "miss", flush=True)
            elif self.pressed != hit:
                self.pressed = None
            return
        key, self.pressed = self.pressed, None
        if not key or self.visible != (self.page, tuple(self.items), self.owner):
            if d.touched:
                print("XS_TOUCH_RELEASE", "cancelled", flush=True)
            return
        if key not in ("talk", "back") and key not in dict(self.items):
            return
        self.since = now
        print("XS_TOUCH_RELEASE", "accepted", flush=True)
        self.activate(key, now)

    def capture(self, plan):
        self.reset()
        d = self.d
        if plan is not None:
            d.dialog.pending = None
        d.queued_plan = plan
        d.manual = True
        if d.mode == "listen":
            d.stop.set()

    def direct(self, now, action, **fields):
        d = self.d
        self.reset()
        d.dialog.pending = None
        turn = d.dialog.begin(d.wake_member(now), now)
        turn.update(
            multiple=d.count > 1,
            seen=d.face_in_frame,
            solo_continuous=d.count == 1,
            camera_failed=d.count < 0,
        )
        if action == "weather":
            turn["weather_query"] = {"period": "now", "focus": "general"}
        d.direct = turn, dict(action=action, **fields)
        if d.mode == "listen":
            d.stop.set()

    def gate(self, action, now):
        d = self.d
        actor = d.wake_member(now)
        if actor in d.core.enrolled:
            self.authorize(action, actor, now, voice=False)
        elif d.count not in (0, 1):
            self.notice("请一位登记成员单独操作", now)
        elif d.voices:
            self.capture(Capture("verify", action))
        elif not d.core.enrolled and action == "members":
            self.open_members(now)
        else:
            self.notice("请先单独正对镜头，认出后再点", now)

    def authorize(self, action, actor, now, *, voice):
        d = self.d
        if (
            actor not in d.core.enrolled
            or d.count not in (0, 1)
            or d.face_in_frame not in (None, actor)
            or d.core.actor not in (None, actor)
            or (not voice and d.wake_member(now) != actor)
        ):
            self.notice("未通过本次验证，请重新操作", now)
            return
        self.owner = actor
        self.voice_count = d.count
        self.voice_until = now + 18 if voice else None
        if action == "supplement":
            if getattr(d.vision, "can_supplement", lambda _: False)(actor):
                self.control("enroll", "supplement", actor, actor)
            else:
                self.notice("请到成员管理核对人脸登记", now)
        elif action == "members":
            self.open_members(now)
        elif action in MANAGEMENT:
            self.go(action, now)
        elif action == "send":
            choices = []
            for member, name in d.core.names.items():
                if member == actor:
                    continue
                label = d.core.label_for(actor, member, name)
                # 不显示姓名简写指向的其他人，不将内部编号交给语言模型。
                target = label if d.core._resolve(actor, label) == [member] else name
                if d.core._resolve(actor, target) == [member]:
                    caption = label if label == name else label + " " + name
                    if member not in d.core.enrolled:
                        caption += " 待录"
                    choices.append((caption, target))
            self.listing("send", "想告诉谁？", choices, now)
        else:
            self.notice("请返回首页重试", now)

    def open_members(self, now):
        rows = []
        for member, name in self.d.core.names.items():
            state = "已录" if member in self.d.core.enrolled else "未录"
            rows.append((name + " " + state, member))
        if self.owner in self.d.core.enrolled:
            rows.append(("＋ 口述新增", None))
        self.listing("members", "成员管理", rows, now)

    def check_rename(self, target):
        core = self.d.core
        if target is None or target in core.enrolled:
            return
        if core.db.execute(
            "SELECT 1 FROM messages WHERE scene=? AND recipient=? AND completed IS NULL LIMIT 1",
            (core.scene, target),
        ).fetchone():
            raise ValueError("有待收留言，请本人先登记再改名")

    def verify_short_name(self, selected, spoken, now):
        try:
            name = member_names.parse_name(spoken)
        except ValueError as exc:
            self.notice(str(exc), now)
            return
        self.capture(Capture("verify", selected.value, selected.owner, name))

    def confirm_name(self, actor, target, spoken, now, *, voice):
        """核对本次采样和实际点选的目标，显示草稿，直到本人再次点击确认。"""
        d = self.d
        try:
            draft = member_names.prepare(d.cfg, actor, target, spoken, d.core.enrolled)
            self.check_rename(target)
        except ValueError as exc:
            self.notice(str(exc), now)
            return
        self.owner = actor
        self.voice_count = d.count
        self.voice_until = now + 18 if voice else None
        self.name_draft = draft
        self.go("name_confirm", now, "核对新成员姓名" if target is None else "核对更改后的姓名", [
            ("name_label", draft["name"]), ("save_name", "确认保存"),
            ("redo_name", "重新说"), ("back", "取消"),
        ])
        self.observe(now)

    def name_action(self, key, now):
        self.observe(now)
        draft = self.name_draft
        if not draft or not self.owner or draft["actor"] != self.owner:
            self.reset()
            return
        if key == "redo_name":
            self.capture(Capture("member_name", draft["target"] or "", self.owner))
        elif key == "save_name":
            try:
                self.check_rename(draft["target"])
                cfg = member_names.commit(self.d.cfg, draft, self.d.core.enrolled)
            except ValueError as exc:
                self.notice(str(exc), now)
                return
            self.control("names", cfg, draft["target"] is None)

    def timers(self, now):
        d = self.d
        actor = d.wake_member(now)
        if actor not in d.core.enrolled:
            self.notice("请本人单独面对镜头再取消", now)
            return
        self.owner = actor
        choices = []
        for item in d.core.own_timers(actor, now):
            stamp = datetime.fromtimestamp(item["due"], d.core.tz) if item["due"] else None
            label = stamp.strftime("%H:%M") if stamp else "出门"
            full = stamp.strftime("%m/%d %H:%M") if stamp else "下次出门"
            choices.append(
                (label + " " + _short(item["body"], 4), (item["id"], full, item["body"]))
            )
        self.listing("cancel", "选择要取消的提醒", choices, now)

    def control(self, *command):
        self.reset()
        self.d.control = command
        self.d.exit_tap = True

    def select_row(self, key, now):
        if key == "next":
            self.index = self.index + 3 if self.index + 3 < len(self.rows) else 0
            self.paginate()
            return
        value = self.rows[int(key)][1]
        if self.page == "members":
            if value is None:
                if self.owner in self.d.core.enrolled:
                    self.capture(Capture("member_name", "", self.owner))
                return
            if value in self.d.core.enrolled and value != self.owner:
                self.notice("已登记的成员请本人操作", now)
                return
            self.selected = value
            options = [("face", "录入人脸"), ("voice", "录入声纹")]
            templates = getattr(self.d.vision, "templates", None)
            if value == self.owner and isinstance(templates, dict) and value in templates:
                options[0] = ("face", "重录人脸")
                if self.d.vision.can_supplement(value):
                    options.insert(0, ("supplement", "补录人脸"))
            if self.owner in self.d.core.enrolled:
                options.append(("rename", "口述改名"))
            self.go(
                "methods",
                now,
                self.d.core.names[value],
                options,
            )
        elif self.page == "send":
            self.capture(Capture("message", value, self.owner))
        elif self.page == "cancel":
            self.selected, stamp, body = value
            self.go(
                "confirm",
                now,
                stamp,
                [
                    ("summary", _short(body, 9)),
                    ("approve", "确认取消提醒"),
                    ("keep", "保留提醒"),
                ],
            )
        elif value is None:
            self.capture(Capture("find" if self.page == "recent" else "lookup", self.page))
        elif self.page == "recent":
            self.direct(now, "recall", item=value)
        else:
            self.direct(now, "lookup", kind=self.page, item=value)

    def activate(self, key, now):
        d = self.d
        if self.page == "heard" and key != "talk":
            if key == "heard":
                if now < d.voice_window and d.core.confirm_heard(d.receipt, now):
                    d.receipt = None
                    d.voice_window = d.last_interruption = 0
                    d.clear_preview()
                    d.refresh_mail(now)
                    self.notice("已标为听完，其他留言仍保留", now)
                else:
                    d.notice, d.hold = "请本人单独正对镜头，再点一次", now + 2
            else:
                d.voice_window = 0 if key == "again" else now + 18
                d.receipt = None
                self.reset()
        elif self.page == "face_help" and key == "supplement":
            self.gate("supplement", now)
        elif key in ("back", "keep", "summary"):
            self.back(now)
        elif key == "talk":
            self.capture(None)
        elif self.rows:
            self.select_row(key, now)
        elif self.page == "name_confirm":
            self.name_action(key, now)
        elif self.page == "methods":
            if self.selected in d.core.enrolled and self.selected != self.owner:
                self.notice("请本人核验后重新录入", now)
            elif key == "rename":
                try:
                    self.check_rename(self.selected)
                except ValueError as exc:
                    self.notice(str(exc), now)
                    return
                self.capture(Capture("member_name", self.selected, self.owner))
            else:
                self.control("enroll", key, self.selected, self.owner)
        elif self.page == "scenes":
            if key == d.core.scene:
                self.notice("已经在这个场景啦", now)
            else:
                self.control("switch", key)
        elif self.page == "volume" and key in LEVELS:
            try:
                _store_volume(self.volume_file, int(key))
            except OSError:
                self.notice("音量未保存，请检查存储", now)
                return
            d.audio.level = int(key) / 100
            self.notice("播报音量已设为 " + key + "%", now)
        elif self.page == "quit" and key == "exit":
            self.control("exit")
        elif key == "cancel":
            self.timers(now)
        elif self.page == "confirm" and key == "approve":
            ok = d.core.cancel_own_timer(self.owner, self.selected, now)
            if ok:
                d.drop_departure(self.selected)
            if ok and d.timer and self.selected == d.timer[0]:
                d.timer_cancel.set()
                d.timer = d.timer_cloud = d.timer_line = d.timer_wav = None
                if d.mode == "listen":
                    d.stop.set()
            self.notice("已取消这条提醒" if ok else "提醒已变化，本次未取消", now)
        elif key in MANAGEMENT or key == "send":
            self.gate(key, now)
        elif key in PAGES:
            self.go(key, now)
        elif key in PRIVATE_ACTIONS:
            if d.wake_member(now) in d.core.enrolled:
                self.direct(now, key)
            else:
                self.gate(key, now)
        elif key == "weather":
            self.direct(now, "weather")
        elif key == "wifi":
            self.direct(now, "lookup", kind="wifi", item=WIFI_ITEM)
        elif key in ("fact", "price", "recent"):
            if key == "recent":
                entries = list(
                    dict.fromkeys(
                        row[0]
                        for row in d.core.db.execute(
                            "SELECT item,body FROM memos WHERE scene=? ORDER BY created DESC,id DESC LIMIT 20",
                            (d.core.scene,),
                        )
                        if not knowledge.contains_secret(row[0] + " " + row[1])
                    )
                )
                title = "最近的物品"
            else:
                entries = knowledge.catalog(d.core.db, d.core.scene, key)
                title = "商品价格" if key == "price" else "日常资料"
            listing = [("说出名称", None)] + [(entry, entry) for entry in entries]
            self.listing(key, title, listing, now)
        elif key in ("60", "300", "return"):
            self.capture(Capture("delay", key))
        elif key in ("custom", "family", "note", "publish", "remember", "find"):
            self.capture(Capture(key))
