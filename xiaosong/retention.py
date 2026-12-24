"""在业务连接上分批清理已失效的信息。仅返回各类数量，不记录原文或身份。"""

from datetime import datetime, timedelta, time
from itertools import islice
import sqlite3

from .note_dates import planned_day


_WEEK = 7 * 24 * 60 * 60
_ACTIONS = {
    "reminders": ("remind", "rain", "family_again"),
    "messages": ("message", "family"),
    "personal_notes": ("note",),
}


def _candidates(db, scene, now, tz):
    if not isinstance(scene, str) or not scene or tz is None:
        raise ValueError("需要场景和本地时区。")
    if type(now) not in (int, float) or not 0 <= now <= 253402214399:
        raise ValueError("请检查设备时间。")
    cutoff = now - _WEEK
    # 例：1 月 1 日的计划，1 月 2 日零时开始保留 30 天，2 月 1 日零时才可清理。
    before = datetime.fromtimestamp(now, tz).date() - timedelta(days=30)
    midnight = datetime.combine(before, time.min, tz).timestamp()
    # 关机后补扫时，过期的家庭广播可能还没有被业务轮询从 timer 转为 expired。
    # 单独设置的计时没有此规则。撤销、雨情变化也会产生 expired，不推定为已完成。
    yield "reminders", (
        row[0] for row in db.execute(
            """SELECT r.id FROM main.reminders r
               LEFT JOIN main.family_broadcast b ON b.reminder_id=r.id
               WHERE r.scene=? AND r.created BETWEEN 0 AND ? AND (
                   (r.state='done' AND r.completed BETWEEN r.created AND ?)
                   OR (r.completed IS NULL AND b.reminder_id IS NOT NULL
                       AND r.state IN ('timer','ready','expired')
                       AND r.due BETWEEN r.created AND r.expiry AND r.expiry<=?)
               )""",
            (scene, cutoff, cutoff, cutoff),
        )
    )
    # 逐个收件人判定。仅 notified 的无期限留言仍属未读。
    yield "messages", (
        row[0] for row in db.execute(
            """SELECT m.id FROM main.messages m
               LEFT JOIN main.family_delivery d ON d.message_id=m.id
               WHERE m.scene=? AND m.created BETWEEN 0 AND ? AND (
                   m.completed BETWEEN m.created AND ?
                   OR (m.completed IS NULL AND d.available>=m.created
                       AND d.available<d.expiry AND d.expiry<=?)
               )""",
            (scene, cutoff, cutoff, cutoff),
        )
    )
    yield "personal_notes", (
        row_id for row_id, body, created in db.execute(
            """SELECT id,body,created FROM main.personal_notes
               WHERE scene=? AND created>=0 AND created<?""",
            (scene, midnight),
        )
        if (day := planned_day(body, created, tz)) is not None and day < before
    )


def preview(db, scene, now, tz):
    """只读统计全部候选。可直接传入主库的 mode=ro 连接，无需加载其他数据库。"""
    return {table: sum(1 for _ in rows) for table, rows in _candidates(db, scene, now, tz)}


def _remove(db, table, scene, ids):
    marks = ",".join("?" for _ in ids)
    actions = _ACTIONS[table]
    types = ",".join("?" for _ in actions)
    # 旧请求仍然防重。取消正整数编号的关联，避免 SQLite 再次分配该编号时指向新内容。
    # 不同表可能有完全相同的编号，故还需限定动作及场景。
    db.execute(
        f"""UPDATE main.events SET item_id=0
            WHERE scene=? AND action IN ({types}) AND item_id IN ({marks})""",
        (scene, *actions, *ids),
    )
    # 从父表删除。外键同步删除投递期限或广播索引，避免过期信变成普通未读信。
    result = db.execute(
        f"DELETE FROM main.{table} WHERE scene=? AND id IN ({marks})", (scene, *ids)
    )
    if result.rowcount != len(ids):
        raise sqlite3.IntegrityError("待清理的记录已变化。")


def cleanup(db, scene, now, tz, *, limit=64):
    """由主线程在校时后、空闲时调用。整批提交或回滚，达到上限时可稍后续扫。"""
    if type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError("每批可清理 1 至 500 条。")
    if db.in_transaction:
        raise sqlite3.OperationalError("请等待当前业务事务完成。")
    if db.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise sqlite3.IntegrityError("清理需要启用外键。")
    counts = dict.fromkeys(_ACTIONS, 0)
    timeout = db.execute("PRAGMA busy_timeout").fetchone()[0]
    try:
        # 后台维护遇到锁应让出主线程，不占用正常问答与摄像头的时间。
        db.execute("PRAGMA busy_timeout=0")
        with db:
            db.execute("BEGIN")
            for table, rows in _candidates(db, scene, now, tz):
                ids = list(islice(rows, limit))
                rows.close()
                if ids:
                    _remove(db, table, scene, ids)
                    counts[table] = len(ids)
                    limit -= len(ids)
                    if not limit:
                        break
    finally:
        db.execute(f"PRAGMA busy_timeout={timeout}")
    return counts
