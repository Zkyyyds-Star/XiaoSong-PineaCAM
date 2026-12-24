"""全家留言的本地投递范围和时效。与旧单人留言共用播放确认机制。"""

from __future__ import annotations

from datetime import datetime, timedelta
import re
from uuid import uuid4

from .note_dates import for_listener

INCOMPLETE = "留言最后几个字没听清，还没保存，请再说一遍。"


def unfinished_message(text):
    """只识别有明确缺口的句尾，不能擅自补上物品或改变否定词。"""
    if not isinstance(text, str):
        return False
    compact = re.sub(r"[\s，、,。.!！?？…；;：:]+", "", text)
    return bool(re.search(
        r"(?:记得|别忘了?|不要忘了?|千万记得|请帮我|出门(?:时|前)?记得要)"
        r"(?:一定要|要|帮我|顺便)?(?:带上?|拿上?|买一下|去买|去拿|去取|把)$",
        compact,
    ))

SCHEMA = """
CREATE TABLE IF NOT EXISTS family_delivery(
    message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    batch TEXT NOT NULL,
    available REAL NOT NULL,
    expiry REAL,
    CHECK(expiry IS NULL OR available < expiry)
);
CREATE INDEX IF NOT EXISTS by_batch ON family_delivery(batch);
CREATE TABLE IF NOT EXISTS family_broadcast(
    batch TEXT PRIMARY KEY,
    reminder_id INTEGER UNIQUE NOT NULL REFERENCES reminders(id) ON DELETE CASCADE
);
"""

def save(db, scene, sender, targets, body, now, available, expiry, due, zone):
    """调用者校验权限、日期并负责事务。任何一条失败，整批连同广播及幂等记录回滚。"""
    batch = uuid4().hex
    for member in targets:
        msg = db.execute(
            "INSERT INTO messages(scene,sender,recipient,body,created) VALUES(?,?,?,?,?)",
            (scene, sender, member, body, now),
        )
        db.execute(
            "INSERT INTO family_delivery(message_id,batch,available,expiry) VALUES(?,?,?,?)",
            (msg.lastrowid, batch, available, expiry),
        )
    if due is not None:
        broadcast(db, batch, scene, sender, body, now, due, expiry, zone)
    return msg.lastrowid


def broadcast(db, batch, scene, sender, body, now, due, expiry, zone):
    # 预约的公共广播不跨日补播。家人仍可在留言有效期内分别领取。
    end = (
        (datetime.fromtimestamp(due, zone) + timedelta(days=1))
        .replace(hour=0, minute=0, second=0, microsecond=0)
        .timestamp()
    )
    expiry = min(end, expiry) if expiry is not None else end
    rid = db.execute(
        """INSERT INTO reminders(scene,creator,body,created,due,expiry,state)
           VALUES(?,?,?,?,?,?,'timer')""",
        (scene, sender, for_listener(body, now, due, zone), now, due, expiry),
    ).lastrowid
    db.execute("INSERT INTO family_broadcast(batch,reminder_id) VALUES(?,?)", (batch, rid))
    return rid


def prior(db, scene, actor, request, now):
    # 上一轮只传请求号。当前说话人重新验明后才能取正文，无权限时也不透露是否存在。
    return db.execute(
        """SELECT m.body,m.created,d.batch,d.expiry,d.available
           FROM events e JOIN messages m ON e.scene=m.scene AND e.item_id=m.id
           JOIN family_delivery d ON d.message_id=m.id
           LEFT JOIN family_broadcast b ON b.batch=d.batch
           WHERE e.scene=? AND e.actor=? AND e.request_id=? AND e.action='family'
           AND m.sender=e.actor AND b.batch IS NULL AND m.created BETWEEN ? AND ?
           AND (d.expiry IS NULL OR d.expiry>?)""",
        (scene, actor, request, now - 90, now, now),
    ).fetchone()


def unread(db, scene, recipient, now, zone):
    rows = db.execute(
        """SELECT m.id,m.body,m.sender,m.created,m.notified,u.name,d.batch,d.expiry
           FROM messages m JOIN members u ON u.scene=m.scene AND u.member_id=m.sender
           LEFT JOIN family_delivery d ON d.message_id=m.id
           WHERE m.scene=? AND m.recipient=? AND m.completed IS NULL
           AND (d.available IS NULL OR d.available<=?) AND (d.expiry IS NULL OR d.expiry>?)
           ORDER BY m.created,m.id""",
        (scene, recipient, now, now),
    )
    result = []
    for row in rows:
        message = dict(row)
        if row["batch"]:
            message["body"] = for_listener(row["body"], row["created"], now, zone)
        result.append(message)
    return result


def expires(rows):
    return min((r["expiry"] for r in rows if r["expiry"] is not None), default=None)
