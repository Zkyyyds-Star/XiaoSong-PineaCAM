"""小松的单线程业务层。时间一律由调用方传入，单位为 Unix 秒。"""

from __future__ import annotations

import math
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import delivery, knowledge, personal, stores
from .items import ItemMatcher
from .public_info import answer_lookup, answer_published
from .replies import Request
from .voice_words import EXTRA
from .wording import address, addressed, departure, sentence, timed

_SCHEMA = """
CREATE TABLE IF NOT EXISTS scenes(
    scene TEXT PRIMARY KEY, name TEXT NOT NULL, timezone TEXT NOT NULL, city TEXT
);
CREATE TABLE IF NOT EXISTS members(
    scene TEXT NOT NULL REFERENCES scenes(scene), member_id TEXT NOT NULL,
    name TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY(scene,member_id)
);
CREATE TABLE IF NOT EXISTS face_templates(
    scene TEXT NOT NULL, member_id TEXT NOT NULL, reference TEXT NOT NULL,
    version TEXT NOT NULL, PRIMARY KEY(scene,member_id),
    FOREIGN KEY(scene,member_id) REFERENCES members(scene,member_id)
);
CREATE TABLE IF NOT EXISTS aliases(
    scene TEXT NOT NULL, speaker TEXT NOT NULL, alias TEXT NOT NULL,
    target TEXT NOT NULL, PRIMARY KEY(scene,speaker,alias,target),
    FOREIGN KEY(scene,target) REFERENCES members(scene,member_id)
);
CREATE TABLE IF NOT EXISTS reminders(
    id INTEGER PRIMARY KEY, scene TEXT NOT NULL REFERENCES scenes(scene),
    creator TEXT, recipient TEXT, body TEXT NOT NULL, created REAL NOT NULL,
    due REAL, expiry REAL, rain_slot TEXT, completed REAL,
    state TEXT NOT NULL CHECK(state IN ('leave','return','timer','ready','done','expired')),
    notified INTEGER NOT NULL DEFAULT 0, UNIQUE(scene,rain_slot),
    FOREIGN KEY(scene,creator) REFERENCES members(scene,member_id),
    FOREIGN KEY(scene,recipient) REFERENCES members(scene,member_id)
);
CREATE INDEX IF NOT EXISTS reminder_queue ON reminders(scene,state,due,recipient);
CREATE TABLE IF NOT EXISTS messages(
    id INTEGER PRIMARY KEY, scene TEXT NOT NULL, sender TEXT NOT NULL,
    recipient TEXT NOT NULL, body TEXT NOT NULL, created REAL NOT NULL,
    notified INTEGER NOT NULL DEFAULT 0, completed REAL,
    FOREIGN KEY(scene,sender) REFERENCES members(scene,member_id),
    FOREIGN KEY(scene,recipient) REFERENCES members(scene,member_id)
);
CREATE INDEX IF NOT EXISTS unread ON messages(scene,recipient,completed,created);
CREATE TABLE IF NOT EXISTS events(
    scene TEXT NOT NULL REFERENCES scenes(scene), request_id TEXT NOT NULL,
    actor TEXT, action TEXT NOT NULL, item_id INTEGER NOT NULL, created REAL NOT NULL,
    PRIMARY KEY(scene,request_id)
);
"""


_GUEST = "@guest"  # 不可登记、无别名、无模板的停用外键，兼容旧库的非空 author 字段。


def shared(intent):
    """公开查询和直接计时不要求登录。写入资料、备忘和留言要确认成员。"""
    action = intent.get("action")
    return action in ("recall", "lookup", "weather") or (
        action == "remind" and intent.get("when") != "return"
    )


def _key(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", value).casefold().split()).strip(
        "，。！？,.!?"
    )


def _text(value, limit=500) -> str:
    if not isinstance(value, str) or not 0 < len(value.strip()) <= limit or "\0" in value:
        return ""
    return value.strip()


def _timestamp(value) -> bool:
    return type(value) in (float, int) and 0 <= value <= 253402214399 and math.isfinite(value)


def _answer(text, ok=True, **extra):
    return dict(ok=ok, text=text, **extra)


def _timezone(name):
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        # Windows 系统默认可能没有 IANA tzdata。演示使用现代中国标准时间。
        if name in ("Asia/Shanghai", "Asia/Chongqing", "Asia/Hong_Kong"):
            return timezone(timedelta(hours=8))
        if name == "UTC":
            return timezone.utc
        raise


@dataclass(frozen=True)
class _Playing:
    """一条播放凭据只在本次进程有效。进程退出或播放中断不会提前写已读。"""

    token: str
    table: str
    ids: tuple[int, ...]
    recipient: str | None
    notice: bool
    voice_only: bool = False
    expiry: float | None = None
    audience: frozenset = frozenset()
    departure_started: Event | None = None

    @property
    def speaking_departure(self):
        return self.departure_started is not None and self.departure_started.is_set()


class Core:
    def __init__(self, settings: dict, *, enrolled=None):
        self.scene = settings["scene"]
        zone = settings.get("timezone", "Asia/Shanghai")
        self.tz = _timezone(zone)
        self.stable = float(settings.get("stable_seconds", 0.8))
        self.leave = float(settings.get("leave_seconds", 3.0))
        self.timeout = float(settings.get("frame_timeout", 1.5))
        if (
            not all(math.isfinite(v) for v in (self.stable, self.leave, self.timeout))
            or min(self.stable, self.leave) < 0
            or self.timeout <= 0
        ):
            raise ValueError("请检查在场、离开和画面超时设置")
        self.items = ItemMatcher(settings.get("item_aliases", {}))
        self.names = {}
        self.addresses = {member["id"]: address(member) for member in settings["members"]}
        self.actor = None
        self._frame = None
        self._solo = None
        self._since = 0.0
        self._count = 0
        self._seen = {}
        self._absent = {}
        self._visible = set()
        self._playing = None
        self._heard_receipt = None

        directory = Path(settings["data_dir"])
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = stores.connect(directory, _SCHEMA + personal.SCHEMA + delivery.SCHEMA)
        try:
            self._configure(settings, zone)
            # 实机传入启用且已录入的成员编号。离线仿真的角色由场景清单提供。
            self.enrolled = frozenset(
                self.names if enrolled is None else set(self.names).intersection(enrolled)
            )
        except Exception:
            self.db.close()
            raise

    def _configure(self, settings, zone):
        # 配置删除的成员停用，旧记录仍绑定最初的成员编号。
        with self.db:
            self.db.execute(
                """
                INSERT INTO scenes VALUES(?,?,?,?) ON CONFLICT(scene) DO UPDATE SET
                name=excluded.name,timezone=excluded.timezone,city=excluded.city
            """,
                (
                    self.scene,
                    settings.get("scene_name", self.scene),
                    zone,
                    settings.get("city", ""),
                ),
            )
            self.db.execute("UPDATE members SET active=0 WHERE scene=?", (self.scene,))
            self.db.execute("DELETE FROM aliases WHERE scene=?", (self.scene,))
            aliases = set()
            for entry in settings["members"]:
                key, name = _text(entry["id"], 96), _text(entry["name"], 64)
                if not key or key in self.names or not name:
                    raise ValueError("成员需具备唯一编号和显示名")
                self.names[key] = name
                self.db.execute(
                    """
                    INSERT INTO members(scene,member_id,name) VALUES(?,?,?)
                    ON CONFLICT(scene,member_id) DO UPDATE SET name=excluded.name,active=1
                """,
                    (self.scene, key, name),
                )
                for label in [name, *entry.get("aliases", [])]:
                    aliases.add((self.scene, "", _key(label), key))
            for r in settings.get("relations", []):
                if r["speaker"] not in self.names or r["target"] not in self.names:
                    raise ValueError("请检查称呼表中的成员编号")
                aliases.add((self.scene, r["speaker"], _key(r["alias"]), r["target"]))
            self.db.executemany("INSERT INTO aliases VALUES(?,?,?,?)", sorted(aliases))

    def set_template(self, member_id: str, reference: str, version: str):
        if member_id not in self.names or not reference or not version:
            raise ValueError("模板需绑定当前场景的有效成员")
        with self.db:
            self.db.execute(
                """
                INSERT INTO face_templates VALUES(?,?,?,?)
                ON CONFLICT(scene,member_id) DO UPDATE SET
                reference=excluded.reference,version=excluded.version
            """,
                (self.scene, member_id, reference, version),
            )

    def close(self):
        self.db.close()

    def _reset_camera(self):
        self._frame = self.actor = self._solo = None
        self._visible.clear()
        self._seen.clear()
        self._absent.clear()
        self._count = 0
        if self._playing and self._playing.recipient is not None and not self._playing.speaking_departure:
            self._playing = None

    def _check_frame(self, now):
        if self._frame is not None and not 0 <= now - self._frame <= self.timeout:
            self._reset_camera()

    def voice_allowed(
        self, member_id: str, now: float, delivery_id: str | None = None, *, inbox=False
    ) -> bool:
        """仅复核当次声纹回答的播报条件。首帧看到另一位成员即停，不等人脸稳定。"""
        self._check_frame(now)
        active = self._playing
        if delivery_id is not None:
            inbox = bool(active and active.table in ("messages", "personal_notes"))
        if (
            self._frame is None
            or not (self._count == 1 or (inbox and self._count == 0))
            or member_id not in self.enrolled
            or self._solo not in (None, member_id)
        ):
            return False
        if delivery_id is None:
            return True
        return bool(
            active
            and active.voice_only
            and active.recipient == member_id
            and active.token == delivery_id
        )

    def delivery_valid(self, token, now):
        """在排队、云端改写、扬声器开始及播放中复核同一凭据。"""
        return bool(
            self._playing
            and self._playing.token == token
            and self._playable(self._playing, now)
        )

    def _playable(self, playing: _Playing, now: float) -> bool:
        if playing.expiry is not None and now >= playing.expiry:
            return False
        if playing.speaking_departure:
            return True
        if playing.notice:
            return self._count > 1 and playing.audience.issubset(self._visible)
        if not playing.recipient:
            return True
        if playing.voice_only:
            return self.voice_allowed(playing.recipient, now, playing.token)
        return self.actor == playing.recipient

    def observe(self, ids: list[str], count: int, now: float):
        """每个新画面调用。count 包括访客，负数表示无效帧。"""
        self._check_frame(now)
        if count < 0 or not _timestamp(now):
            self._reset_camera()
            return
        self._frame = now
        self._count = max(count, len(ids))
        recognized = set(ids).intersection(self.enrolled)
        solo = next(iter(recognized)) if self._count == len(recognized) == 1 else None
        if solo != self._solo:
            self._solo, self._since = solo, now
        self.actor = solo if now >= self._since + self.stable else None
        previous_visible, self._visible = self._visible, set()
        for member in self.names:
            if member in recognized:
                self._absent.pop(member, None)
                seen = self._seen.setdefault(member, now)
                if now >= seen + self.stable:
                    self._visible.add(member)
            else:
                self._seen.pop(member, None)
                # 有身份不明的人留在镜头中，无法确认其不是低头或被遮挡的本人。
                if self._count != len(recognized):
                    self._absent.pop(member, None)
                else:
                    self._absent.setdefault(member, now)

        # 只在进出状态切换时更新持久化，避免逐帧写闪存。
        for member, first in list(self._absent.items()):
            if first is not None and now >= first + self.leave:
                self._advance(member, "leave", "return")
                self._absent[member] = None
        for member in self._visible - previous_visible:
            self._advance(member, "return", "ready")
        if self._playing and not self._playable(self._playing, now):
            self._playing = None

    def _advance(self, member, previous, state):
        with self.db:
            self.db.execute(
                "UPDATE reminders SET state=? WHERE scene=? AND recipient=? AND state=?",
                (state, self.scene, member, previous),
            )

    def _tick(self, now):
        self._check_frame(now)
        # 查询先于写事务，空闲帧不会获取 SQLite 写锁。
        row = self.db.execute(
            """
            SELECT 1 FROM reminders WHERE scene=? AND
            ((state='timer' AND due<=?) OR (state='ready' AND expiry<=?)) LIMIT 1
        """,
            (self.scene, now, now),
        ).fetchone()
        if row:
            with self.db:
                self.db.execute(
                    """
                    UPDATE reminders SET state='ready' WHERE scene=? AND state='timer' AND due<=?
                """,
                    (self.scene, now),
                )
                self.db.execute(
                    """
                    UPDATE reminders SET state='expired' WHERE scene=? AND state='ready' AND expiry<=?
                """,
                    (self.scene, now),
                )

    def _item_key(self, value):
        return self.items.key(value)

    def _matches(self, item, hints=(), *, writing=False):
        # 旧记录不迁移、不删除。读取时按现有规则合并同名键，同秒写入取最后一条。
        rows = self.db.execute(
            """SELECT id,item_key,item,body FROM memos WHERE scene=?
               ORDER BY created DESC,id DESC""",
            (self.scene,),
        )
        latest = {}
        for row in rows:
            if knowledge.contains_secret(row["item"] + " " + row["body"]):
                continue
            latest.setdefault(self._item_key(row["item_key"]), row)
        keys, ask = self.items.find(
            item, latest, hints if isinstance(hints, (list, tuple)) else (), writing=writing
        )
        return [(key, latest[key]) for key in keys], ask

    @staticmethod
    def _which(matches):
        choices = [row["item"] for _, row in matches[:3]]
        if len(choices) == 1:
            text = f"你说的是{choices[0]}吗？"
        else:
            text = "你说的是哪一个？" + "、".join(choices) + "。"
        return _answer(text, False, clarify="item", choices=choices)

    def _recall(self, item, hints=()):
        if knowledge.contains_secret(item):
            return _answer("只能查询专门公开的访客无线网密码。", False, local_only=True)
        if not self._item_key(item):
            return _answer("要查哪一件物品或备忘？", False, clarify="item")
        matches, ask = self._matches(item, hints)
        if not matches:
            info = answer_lookup(self.db, self.scene, dict(kind="fact", item=item))
            if info.get("ok") or info.get("choices"):
                return info
            return _answer(
                f"我还没记过{item}的位置或备忘。", facts={"未找到的物品或主题": item}
            )
        if ask:
            return self._which(matches)
        row = self.db.execute(
            "SELECT item,body,created FROM memos WHERE scene=? AND id=?",
            (self.scene, matches[0][1]["id"]),
        ).fetchone()
        stamp = self._date(row["created"])
        return _answer(
            f"{row['item']}最近一次记录在{stamp}，{row['body']}。",
            facts={"物品或主题": row["item"], "最新记录": row["body"]},
        )

    def _date(self, stamp, *, reminder=False):
        moment = datetime.fromtimestamp(stamp, self.tz)
        fmt = "%m月%d日%H点%M分"
        if reminder and moment.second:
            fmt += "%S秒"
        return moment.strftime(fmt)

    def _resolve(self, speaker, alias):
        if not _key(alias):
            return []
        rows = self.db.execute(
            """
            SELECT DISTINCT target FROM aliases WHERE scene=? AND alias=? AND speaker IN ('',?)
        """,
            (self.scene, _key(alias), speaker),
        )
        return sorted(row["target"] for row in rows)

    def label_for(self, listener, person, fallback):
        """从听者视角选称呼。没有单义的关系称呼时使用登记名。"""
        rows = self.db.execute(
            "SELECT alias FROM aliases WHERE scene=? AND speaker=? AND target=? ORDER BY alias",
            (self.scene, listener, person),
        )
        labels = [r["alias"] for r in rows if self._resolve(listener, r["alias"]) == [person]]
        return labels[0] if len(labels) == 1 else fallback

    def message_facts(self, listener, rows):
        return {
            "留言": [
                {
                    "来自": self.label_for(listener, row["sender"], row["name"]),
                    "原话": row["body"],
                }
                for row in rows
            ]
        }

    def clear_rain(self):
        """得到新的无雨预报后撤销尚未播出的旧提示，不影响普通公共通知。"""
        with self.db:
            self.db.execute(
                """
                UPDATE reminders SET state='expired'
                WHERE scene=? AND rain_slot IS NOT NULL AND state='ready'
            """,
                (self.scene,),
            )

    def execute(
        self,
        request_id: str,
        actor: str | None,
        intent: dict,
        now: float,
        *,
        verified_speaker: str | None = None,
        voice_only: bool = False,
    ) -> dict:
        """声纹编号只由本地调用者单独传入。不能从模型返回的 intent 中取得。"""
        if not _timestamp(now) or not _text(request_id, 256) or not isinstance(intent, dict):
            return _answer("请求无效，请重新说一遍。", False)
        self._tick(now)
        action = intent.get("action")
        if voice_only:
            if (
                voice_only is not True
                or actor != verified_speaker
                or action not in ("inbox", "notes", "reminders")
                or not self.voice_allowed(actor, now, inbox=action in ("inbox", "notes"))
            ):
                return _answer("请本人单独面对镜头，再次唤醒后查询。", False)
            if self._playing:
                return _answer("请等上一条播报结束。", False)
        elif shared(intent):
            # 可选署名只来自本机已核验的身份。无身份时按场景匿名处理。
            if (
                actor not in self.enrolled
                or actor not in (self.actor, verified_speaker)
                or (verified_speaker is not None and verified_speaker != actor)
            ):
                actor = None
        elif action == "rain":
            if actor or verified_speaker:
                return _answer("天气提示只接受本地天气模块的请求。", False)
            actor = None
        elif not actor or actor not in self.enrolled:
            return _answer("请使用已登记的身份。", False)
        elif verified_speaker is not None and verified_speaker != actor:
            return _answer("本轮身份不一致，请重新唤醒。", False)
        elif actor != self.actor and not (
            self.actor is None
            and actor == verified_speaker
            and action
            in ("message", "family", "family_again", "remind", "remember", "publish", "note")
        ):
            return _answer("请一位已登记的成员单独面对镜头。", False)

        if action == "lookup":
            return answer_lookup(self.db, self.scene, intent)
        if action in ("recall", "inbox", "notes", "reminders"):
            if action == "recall":
                result = self._recall(
                    _text(intent.get("item"), 100), intent.get("synonyms", ())
                )
            elif action == "notes":
                if self._playing:
                    return _answer("请等上一条播报结束。", False)
                try:
                    result = _answer(
                        personal.read(
                            self.db, self.scene, actor, intent.get("item", ""), now=now, tz=self.tz
                        ),
                        recipient=actor,
                    )
                except ValueError as error:
                    return _answer(str(error), False)
            else:
                result = self._query(actor, action, now, voice_only=voice_only)
            if voice_only:
                # 预览、空结果和备忘查询没有要改写的行，也发一份本轮播放凭据。
                # 这样人数发生变化后，即使画面重回单人，旧回答也不能再次播放。
                if "delivery_id" not in result:
                    preview = self._reserve(
                        {"inbox": "messages", "notes": "personal_notes"}.get(action, ""),
                        (),
                        result["text"],
                        actor,
                        voice_only=True,
                    )
                    result["delivery_id"] = preview["id"]
                result.update(voice_only=True, recipient=actor)
            return result
        if action not in (
            "message",
            "family",
            "family_again",
            "remind",
            "remember",
            "publish",
            "note",
            "rain",
        ):
            return _answer("还不能处理这个请求。", False)

        with self.db:
            old = self.db.execute(
                """
                SELECT actor,action,item_id FROM events WHERE scene=? AND request_id=?
            """,
                (self.scene, request_id),
            ).fetchone()
            if old:
                if old["actor"] != actor or old["action"] != action:
                    return _answer("请求编号冲突，请重新唤醒。", False)
                if action != "rain":
                    return _answer("这次请求已经处理过了。")

            body = _text(intent.get("text"))
            if not body:
                return _answer("请说清要记录的内容，最多五百字。", False)

            if actor is None and action == "remind":
                self.db.execute(
                    "INSERT OR IGNORE INTO members(scene,member_id,name,active) VALUES(?,?,?,0)",
                    (self.scene, _GUEST, "访客"),
                )

            if action == "note":
                try:
                    saved = personal.save(self.db, self.scene, actor, body, now)
                except ValueError as error:
                    return _answer(str(error), False)
                self.db.execute(
                    "INSERT INTO events VALUES(?,?,?,?,?,?)",
                    (self.scene, request_id, actor, action, saved, now),
                )
                return _answer("记到你的个人备忘里了，只有你能查。")
            if action == "publish":
                kind, item = intent.get("kind"), _text(intent.get("item"), 100)
                try:
                    published_id = knowledge.publish(
                        self.db, self.scene, actor, kind, item, intent.get("text"), now
                    )
                except ValueError as error:
                    return _answer(str(error), False, local_only=True)
                self.db.execute(
                    "INSERT INTO events VALUES(?,?,?,?,?,?)",
                    (self.scene, request_id, actor, action, published_id, now),
                )
                return answer_published(kind, item, body)
            if action == "family_again":
                from .family import additional_time

                row = delivery.prior(
                    self.db, self.scene, actor, _text(intent.get("source"), 256), now
                )
                if not row or actor not in self.enrolled:
                    return _answer("请重新说一下要提醒大家的时间和事情。", False)
                try:
                    due = additional_time(
                        body, row["body"], row["created"], row["available"], now, self.tz
                    )
                except ValueError:
                    due = None
                if (
                    not _timestamp(due)
                    or due <= now
                    or due < row["available"]
                    or (row["expiry"] is not None and due >= row["expiry"])
                ):
                    return _answer("请说留言有效期内的一个未来时间。", False)
                saved = delivery.broadcast(
                    self.db,
                    row["batch"],
                    self.scene,
                    actor,
                    row["body"],
                    row["created"],
                    due,
                    row["expiry"],
                    self.tz,
                )
                self.db.execute(
                    "INSERT INTO events VALUES(?,?,?,?,?,?)",
                    (self.scene, request_id, actor, action, saved, now),
                )
                return _answer(f"好的，{self._date(due, reminder=True)}再提醒大家一次。")
            if action == "family":
                if self.scene == "office":
                    return _answer(
                        "这是办公室场景。给家人留言请切换到家庭场景，或指定一位同事。", False
                    )
                if actor not in self.enrolled:
                    return _answer("请先登记人脸或声音。", False)
                if knowledge.contains_secret(body):
                    return _answer("这类信息不能转给全家，请另说一条。", False, local_only=True)
                targets = sorted(self.enrolled - {actor})
                if not targets:
                    return _answer("还没有其他登记成员，请先录入家人的人脸或声音。", False)
                due, expiry = intent.get("due"), intent.get("expiry")
                start = intent.get("available")
                if start is None:
                    start = now
                if (
                    not _timestamp(start)
                    or (
                        expiry is not None
                        and (not _timestamp(expiry) or expiry <= max(start, now))
                    )
                    or (
                        due is not None
                        and (
                            not _timestamp(due)
                            or due <= now
                            or due < start
                            or (expiry is not None and due >= expiry)
                        )
                    )
                ):
                    return _answer(
                        "这个时间已经过去或与留言期限冲突，请重新说一下时间和内容。", False
                    )
                saved = delivery.save(
                    self.db,
                    self.scene,
                    actor,
                    targets,
                    body,
                    now,
                    max(start, now),
                    expiry,
                    due,
                    self.tz,
                )
                self.db.execute(
                    "INSERT INTO events VALUES(?,?,?,?,?,?)",
                    (self.scene, request_id, actor, action, saved, now),
                )
                later = self._date(start, reminder=True) + "起" if start > now else ""
                additional = (
                    f"，{self._date(due, reminder=True)}再提醒大家一次"
                    if due is not None
                    else ""
                )
                return _answer(f"记好了，{later}我会分别转告其他家人{additional}。")
            if action == "message":
                if delivery.unfinished_message(body):
                    return _answer(delivery.INCOMPLETE, False, local_only=True)
                target = self._resolve(actor, _text(intent.get("recipient"), 64))
                if not target:
                    return _answer("没找到收件人，请说登记的名字。", False, clarify="recipient")
                if len(target) > 1:
                    names = "、".join(self.names[key] for key in target[:3])
                    return _answer(
                        f"有多位成员符合，{names}。请说一个能区分的称呼。",
                        False,
                        clarify="recipient",
                    )
                cur = self.db.execute(
                    """
                    INSERT INTO messages(scene,sender,recipient,body,created) VALUES(?,?,?,?,?)
                """,
                    (self.scene, actor, target[0], body, now),
                )
                response = f"已给{self.names[target[0]]}留下消息。"
            elif action == "remember":
                item = _text(intent.get("item"), 100)
                if knowledge.contains_secret(item + " " + body):
                    return _answer(
                        "请单独说设置访客无线网密码。其他密码请勿存入公开备忘。",
                        False,
                        local_only=True,
                    )
                key = self._item_key(item)
                if not key:
                    return _answer("要记录什么物品或主题？", False, clarify="item")
                if not intent.get("new_item"):
                    matches, ask = self._matches(item, intent.get("synonyms", ()), writing=True)
                    if ask:
                        return self._which(matches)
                    if matches:
                        key, previous = matches[0]
                        item = previous["item"]
                cur = self.db.execute(
                    """
                    INSERT INTO memos(scene,author,item_key,item,body,created) VALUES(?,?,?,?,?,?)
                """,
                    (self.scene, actor, key, item, body, now),
                )
                response = "已保存到共享备忘。"
            elif action == "rain":
                slot = _text(intent.get("slot"), 128)
                expiry = intent.get("expires_at", now + 10800)
                if not slot or not _timestamp(expiry) or expiry <= now:
                    return _answer("天气预报无效或已经过期。", False)
                previous = self.db.execute(
                    """
                    SELECT id FROM reminders WHERE scene=? AND rain_slot=?
                """,
                    (self.scene, slot),
                ).fetchone()
                if old and (not previous or old["item_id"] != previous["id"]):
                    return _answer("天气提示时段冲突。", False)
                if previous:
                    # 同一时段可以刷新未送达的预报，有效期不同于防重复播报的时段。
                    self.db.execute(
                        """
                        UPDATE reminders SET expiry=?,body=?,state='ready'
                        WHERE scene=? AND id=? AND completed IS NULL
                    """,
                        (expiry, body, self.scene, previous["id"]),
                    )
                    return _answer("这个时段已经安排了天气提示。")
                cur = self.db.execute(
                    """
                    INSERT INTO reminders(scene,body,created,expiry,rain_slot,state)
                    VALUES(?,?,?,?,?,'ready')
                """,
                    (self.scene, body, now, expiry, slot),
                )
                response = "天气提示已加入队列。"
            else:
                public, due = intent.get("public", False), intent.get("when")
                if type(public) is not bool:
                    return _answer("请说明要提醒自己还是大家。", False)
                if due == "return" and not public:
                    # 声纹下单时可能已离开镜头。若此前已确认离开，下一次出现就可触发。
                    away = actor in self._absent and self._absent[actor] is None
                    state, due = ("return" if away else "leave"), None
                    response = "记下了，下次出门时提醒你。"
                elif _timestamp(due) and due > now:
                    state = "timer"
                    response = f"记下了，{self._date(due, reminder=True)}提醒{'大家' if public else '你'}。"
                else:
                    return _answer("请说一个未来的具体时间。", False, clarify="time")
                cur = self.db.execute(
                    """
                    INSERT INTO reminders(scene,creator,recipient,body,created,due,state)
                    VALUES(?,?,?,?,?,?,?)
                """,
                    (
                        self.scene,
                        actor,
                        None if public else (actor or _GUEST),
                        body,
                        now,
                        due,
                        state,
                    ),
                )
            self.db.execute(
                "INSERT INTO events VALUES(?,?,?,?,?,?)",
                (self.scene, request_id, actor, action, cur.lastrowid, now),
            )
        if action == "message":
            if target[0] not in self.enrolled:
                return _answer(EXTRA["waiting_enrollment"], waiting_enrollment=True,
                               local_only=True)
            return _answer(
                response,
                facts={
                    "收件人": self.label_for(actor, target[0], self.names[target[0]]),
                    "状态": "已保存，尚未转达",
                },
            )
        if action == "remember":
            return _answer(
                response, facts={"物品或主题": item, "内容": body, "状态": "已存入共享备忘"}
            )
        return _answer(response)

    def wake_inbox(self, now):
        """主线程只发布当前可领取的数量与最早截止时间，唤醒线程不接触数据库。"""
        rows = self.db.execute(
            """SELECT m.recipient,COUNT(*),MIN(d.expiry)
               FROM messages m JOIN members u ON u.scene=m.scene AND u.member_id=m.sender
               LEFT JOIN family_delivery d ON d.message_id=m.id
               WHERE m.scene=? AND m.completed IS NULL
               AND (d.available IS NULL OR d.available<=?)
               AND (d.expiry IS NULL OR d.expiry>?)
               GROUP BY m.recipient""",
            (self.scene, now, now),
        )
        return {
            member: (count, expiry) for member, count, expiry in rows if member in self.enrolled
        }

    def _unread(self, recipient, now=None):
        if now is None:
            now = self._frame if self._frame is not None else datetime.now(self.tz).timestamp()
        return delivery.unread(self.db, self.scene, recipient, now, self.tz)

    def _message(self, row, listener):
        if row["batch"]:
            source = self.label_for(listener, row["sender"], row["name"])
            return f"{source}说，{sentence(row['body'])}"
        return f"{row['name']}给你留言，{sentence(row['body'])}"

    def _query(self, actor, action, now, *, voice_only=False):
        if self._playing:
            return _answer("请等上一条播报结束。", False)
        if action == "inbox":
            rows = self._unread(actor, now)
            if not rows:
                return _answer("暂时没有新留言。")
            text = "".join(self._message(row, actor) for row in rows)
            table, ids = "messages", tuple(row["id"] for row in rows)
        else:
            rows = self.db.execute(
                """
                SELECT id,state,due,body FROM reminders WHERE scene=? AND recipient=?
                AND state IN ('leave','return','timer','ready') ORDER BY created,id
            """,
                (self.scene, actor),
            ).fetchall()
            if not rows:
                return _answer("暂时没有待办提醒，可以安心忙自己的事啦。")
            parts = []
            for row in rows:
                when = (
                    self._date(row["due"], reminder=True)
                    if row["due"] is not None
                    else "下次出门"
                )
                parts.append(f"{when}，{row['body']}。")
            text = "".join(parts)
            table = "reminders"
            # 提前查看不会取消提醒，仅对本轮开始前已到期的记录签发凭据。
            ids = tuple(row["id"] for row in rows if row["state"] == "ready")
        if not ids:
            return _answer(text)
        playback = self._reserve(
            table,
            ids,
            text,
            actor,
            voice_only=voice_only,
            expiry=delivery.expires(rows) if action == "inbox" else None,
        )
        result = _answer(text, delivery_id=playback["id"])
        if action == "inbox":
            result["facts"] = self.message_facts(actor, rows)
        return result

    def _reserve(
        self, table, ids, text, recipient=None, notice=False, *, voice_only=False, expiry=None,
        auto_departure=False,
    ):
        token = uuid4().hex
        audience = frozenset(self._visible) if notice else frozenset()
        self._playing = _Playing(
            token, table, ids, recipient, notice, voice_only, expiry, audience,
            Event() if auto_departure else None,
        )
        result = dict(
            id=token, text=text, recipient=None if notice else recipient, notice=notice
        )
        if expiry is not None:
            result["expiry"] = expiry
        return result

    def departure_signal(self, token, now):
        """只有单条自动出门提醒可在扬声器接收首帧后继续。查询、到信提示都不适用。"""
        self._check_frame(now)
        if self.delivery_valid(token, now):
            return self._playing.departure_started
        return None

    def message_receipt(self, token, now):
        """仅为正在转达的一条有效留言正文签发内存回执。调用方在正文开始时保留它。"""
        p = self._playing
        if (
            not _timestamp(now)
            or self._frame is None
            or not 0 <= now - self._frame <= self.timeout
            or not p
            or p.table != "messages"
            or p.notice
            or p.recipient not in self.enrolled
            or len(p.ids) != 1
            or not self.delivery_valid(token, now)
        ):
            return None
        row = self.db.execute(
            """SELECT m.created FROM messages m
               LEFT JOIN family_delivery d ON d.message_id=m.id
               WHERE m.scene=? AND m.id=? AND m.recipient=? AND m.completed IS NULL
               AND m.created<=? AND (d.available IS NULL OR d.available<=?)
               AND (d.expiry IS NULL OR d.expiry>?)""",
            (self.scene, p.ids[0], p.recipient, now, now, now),
        ).fetchone()
        if row is None:
            return None
        receipt = (p.recipient, p.ids[0])
        self._heard_receipt = (receipt, self.scene, row[0], now)
        return receipt

    def confirm_heard(self, receipt, now):
        """仅本人明确点按时调用。只接受本实例签发的原回执，不从当前收件箱挑选。"""
        issued = self._heard_receipt
        if not issued or receipt is not issued[0] or not _timestamp(now):
            return False
        (_, scene, created, started), (actor, row_id) = issued, receipt
        if (
            self._playing
            or scene != self.scene
            or now < started
            or self._frame is None
            or not 0 <= now - self._frame <= self.timeout
            or self.actor != actor
            or actor not in self.enrolled
        ):
            return False
        with self.db:
            updated = self.db.execute(
                """UPDATE messages SET completed=?
                   WHERE scene=? AND id=? AND recipient=? AND created=? AND completed IS NULL
                   AND NOT EXISTS (
                       SELECT 1 FROM family_delivery d WHERE d.message_id=messages.id
                       AND (d.available>? OR d.expiry<=?)
                   )""",
                (now, scene, row_id, actor, created, now, now),
            )
        self._heard_receipt = None
        return updated.rowcount == 1

    def own_timers(self, actor, now):
        """仅向当前场景中单独通过人脸核验的本人展示可取消项。"""
        self._check_frame(now)
        if actor not in self.enrolled or self.actor != actor:
            return []
        return self.db.execute(
            """SELECT id,body,due FROM reminders
               WHERE scene=? AND creator=? AND recipient=? AND
                     (state IN ('leave','return') OR (state='timer' AND due>?))
               ORDER BY due IS NULL,due,id""",
            (self.scene, actor, actor, now),
        ).fetchall()

    def cancel_own_timer(self, actor, timer_id, now):
        """只撤回本人未到期提醒。保留记录和原请求的幂等凭据。"""
        self._check_frame(now)
        if actor not in self.enrolled or self.actor != actor or type(timer_id) is not int:
            return False
        with self.db:
            updated = self.db.execute(
                """UPDATE reminders SET state='expired', expiry=?
                   WHERE id=? AND scene=? AND creator=? AND recipient=? AND
                         (state IN ('leave','return') OR (state='timer' AND due>?))""",
                (now, timer_id, self.scene, actor, actor, now),
            )
        return updated.rowcount == 1

    def _departure_request(self, member, body):
        name = self.addresses[member]
        return Request("leave", departure(name, body), name, (body,))

    def new_departure(self, request_id, actor, now):
        """只预备这一轮刚提交的本人出门提醒，不读取其他历史内容或发放播放凭据。"""
        if actor not in self.enrolled:
            return None
        row = self.db.execute(
            """SELECT r.id,r.body FROM events e JOIN reminders r
               ON r.scene=e.scene AND r.id=e.item_id
               WHERE e.scene=? AND e.request_id=? AND e.action='remind' AND e.actor=?
               AND r.recipient=e.actor AND r.creator=e.actor AND r.created=?
               AND r.due IS NULL AND r.state IN ('leave','return')""",
            (self.scene, request_id, actor, now),
        ).fetchone()
        if row:
            return row["id"], self._departure_request(actor, row["body"])

    def next_timer(self):
        """仅预读最近的定时提醒。预合成时不改状态或领取凭据。"""
        # 有到点时间的提醒直接响。保留归属供本人查询，播报不依赖镜头。
        # 出门提醒的 due 为空，仍走下方的本人在场判断。
        timer = self.db.execute(
            """
            SELECT id,body,recipient,due FROM reminders WHERE scene=? AND state IN ('timer','ready')
            AND due IS NOT NULL ORDER BY due,id LIMIT 1
            """,
            (self.scene,),
        ).fetchone()
        if timer:
            owner = timer["recipient"]
            text = timed(self.addresses.get(owner), timer["body"], public=owner is None)
            name = self.addresses.get(owner, "") if owner else "大家"
            body = timer["body"]
            request = Request(
                "timer" if owner else "public",
                addressed(name, "时间到啦，" + sentence(body)),
                name,
                (body,),
            )
            return timer["id"], timer["due"], text, request
        return None

    def next_delivery(self, now: float, *, timers_only=False, defer_private=False) -> dict | None:
        """最多保留一份播放凭据，待 finish 确认。空队列不占用扬声器。"""
        self._tick(now)
        if self._playing:
            return None
        timer = self.next_timer()
        if timer and timer[1] <= now:
            expiry = self.db.execute(
                "SELECT expiry FROM reminders WHERE id=? AND scene=?", (timer[0], self.scene)
            ).fetchone()[0]
            item = self._reserve("reminders", (timer[0],), timer[2], expiry=expiry)
            item["timer_id"] = timer[0]
            return item
        if timers_only:
            return None
        public = self.db.execute(
            """
            SELECT id,body,rain_slot FROM reminders WHERE scene=? AND state='ready'
            AND recipient IS NULL AND (rain_slot IS NULL OR ? > 0)
            ORDER BY created,id LIMIT 1
        """,
            (self.scene, self._count),
        ).fetchone()
        if public:
            result = self._reserve(
                "reminders", (public["id"],), addressed("大家", public["body"])
            )
            if public["rain_slot"] is not None:
                result["weather"] = True
                result["reply"] = Request("rain", result["text"], "大家", (public["body"],))
            return result

        if self.actor and not defer_private:
            row = self.db.execute(
                """
                SELECT id,body FROM reminders WHERE scene=? AND state='ready'
                AND recipient=? ORDER BY created,id LIMIT 1
            """,
                (self.scene, self.actor),
            ).fetchone()
            if row:
                request = self._departure_request(self.actor, row["body"])
                item = self._reserve(
                    "reminders", (row["id"],), request.source, self.actor, auto_departure=True
                )
                item["reply"] = request
                item["departure_id"] = row["id"]
                return item
            messages = self._unread(self.actor, now)
            if messages:
                msg = messages[0]
                item = self._reserve(
                    "messages",
                    (msg["id"],),
                    addressed(self.addresses[self.actor], self._message(msg, self.actor)),
                    self.actor,
                    expiry=msg["expiry"],
                )
                item["reply"] = Request(
                    "message",
                    item["text"],
                    self.addresses[self.actor],
                    context=self.message_facts(self.actor, [msg]),
                )
                return item

        if self._count > 1:
            # 同一批留言可同时命中多人。泛化提示只合并当前可见者，未出现的人不受影响。
            notices = [
                row
                for member in sorted(self._visible)
                for row in self._unread(member, now)
                if not row["notified"]
            ]
            if notices:
                distinct = {r["batch"] or r["id"] for r in notices}
                prefix = "一条" if len(distinct) == 1 else "多条"
                return self._reserve(
                    "messages",
                    tuple(r["id"] for r in notices),
                    f"你有{prefix}新留言。",
                    notice=True,
                    expiry=delivery.expires(notices),
                )
            for member in sorted(self._visible):
                rows = self.db.execute(
                    "SELECT id FROM reminders WHERE scene=? AND recipient=? AND notified=0 AND state='ready'",
                    (self.scene, member),
                )
                ids = tuple(row[0] for row in rows)
                if ids:
                    prefix = "一条" if len(ids) == 1 else "多条"
                    return self._reserve(
                        "reminders", ids, f"你有{prefix}新提醒。", member, True
                    )
        return None

    def finish(self, delivery_id: str, completed: bool, now: float):
        """只确认这份凭据指向的事项。通用提示不会清除未读正文。"""
        self._check_frame(now)
        playing = self._playing
        if not playing or playing.token != delivery_id:
            return
        allowed = self._playable(playing, now)
        self._playing = None
        if completed is not True or not allowed or not playing.ids:
            return
        if playing.notice:
            update = "notified=1"
        elif playing.table == "messages":
            update = "completed=?"
        else:
            update = "state='done',completed=?"
        values = () if playing.notice else (now,)
        with self.db:
            self.db.executemany(
                f"UPDATE {playing.table} SET {update} WHERE scene=? AND id=? AND completed IS NULL",
                [(*values, self.scene, row_id) for row_id in playing.ids],
            )
