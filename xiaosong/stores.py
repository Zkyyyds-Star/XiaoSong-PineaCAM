"""私人、公开资料和物品三库共用一个连接与事务。首次启动原地迁移旧单库。"""

from __future__ import annotations

import os
import sqlite3
import stat
from pathlib import Path
from uuid import uuid4

# 跨库不能声明到 main.members 的外键。每个连接都在迁移后创建临时触发器。
_TABLES = {
    "public": ("public_knowledge", "id,scene,author,kind,item_key,item,body,updated"),
    "items": ("memos", "id,scene,author,item_key,item,body,created"),
}
_CREATE = {
    "public": """
        CREATE TABLE public.public_knowledge(
            id INTEGER PRIMARY KEY, scene TEXT NOT NULL, author TEXT NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('wifi','price','fact')),
            item_key TEXT NOT NULL, item TEXT NOT NULL, body TEXT NOT NULL, updated REAL NOT NULL,
            UNIQUE(scene,kind,item_key),
            CHECK(kind <> 'wifi' OR (item_key='wifi' AND item='访客WiFi密码'))
        )
    """,
    "items": """
        CREATE TABLE items.memos(
            id INTEGER PRIMARY KEY, scene TEXT NOT NULL, author TEXT NOT NULL,
            item_key TEXT NOT NULL, item TEXT NOT NULL, body TEXT NOT NULL, created REAL NOT NULL
        )
    """,
}
_INCOMPLETE = "数据库缺失或不属于同一套数据，请检查并一同恢复三个数据库文件。"


def _file(path, *, create):
    if create:
        try:
            path.touch(mode=0o600, exist_ok=False)
        except FileExistsError:
            pass
    try:
        status = path.lstat()
    except FileNotFoundError:
        raise sqlite3.DatabaseError(_INCOMPLETE) from None
    if not stat.S_ISREG(status.st_mode) or status.st_nlink != 1:
        raise sqlite3.DatabaseError("请使用独立的本地数据库文件。")
    if os.name == "posix" and stat.S_IMODE(status.st_mode) != 0o600:
        path.chmod(0o600)
    # 已完成迁移的库只能打开既有文件。路径中的空格、问号等由 as_uri 转义。
    return path.absolute().as_uri() + "?mode=rw"


def _present(db, name):
    return db.execute(
        "SELECT 1 FROM main.sqlite_master WHERE name=? COLLATE NOCASE", (name,)
    ).fetchone()


def _identity(db, role, group):
    if group:
        db.execute(f"""CREATE TABLE {role}.store_identity(
            id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL,
            group_id TEXT NOT NULL, role TEXT NOT NULL
        )""")
        db.execute(f"INSERT INTO {role}.store_identity VALUES(1,1,?,?)", (group, role))
        return group
    row = db.execute(
        f"SELECT version,group_id,role FROM {role}.store_identity WHERE id=1"
    ).fetchone()
    if not row or row[0] != 1 or not row[1] or row[2] != role:
        raise sqlite3.DatabaseError(_INCOMPLETE)
    return row[1]


def _columns(db, role, table, expected):
    columns = [row[1] for row in db.execute(f"PRAGMA {role}.table_info({table})")]
    if columns != expected.split(","):
        raise sqlite3.DatabaseError("数据表格式不符，已停止分库以保护原记录。")


def _migrate(db):
    if any(db.execute(f"SELECT 1 FROM {role}.sqlite_master").fetchone() for role in _TABLES):
        raise sqlite3.DatabaseError(_INCOMPLETE)
    group = uuid4().hex
    _identity(db, "main", group)
    for role, (table, columns) in _TABLES.items():
        _identity(db, role, group)
        db.execute(_CREATE[role])
        if not _present(db, table):
            continue
        _columns(db, "main", table, columns)
        # 停用成员与旧的 @guest 均可保留历史归属，但不能迁移找不到成员的脏行。
        if db.execute(f"""
            SELECT 1 FROM main.{table} t WHERE NOT EXISTS(
                SELECT 1 FROM main.members m WHERE m.scene=t.scene AND m.member_id=t.author
            ) LIMIT 1""").fetchone():
            raise sqlite3.IntegrityError("旧记录的成员信息不完整，已停止分库。")
        db.execute(f"INSERT INTO {role}.{table}({columns}) SELECT {columns} FROM main.{table}")
        db.execute(f"DROP TABLE main.{table}")
    db.execute("CREATE INDEX items.memo_lookup ON memos(scene,item_key,created DESC,id DESC)")


def _check(db):
    group = _identity(db, "main", None)
    for role, (table, columns) in _TABLES.items():
        # 防止旧程序重新创建同名主表后，无前缀查询静默读写了另一份数据。
        if _present(db, table) or _identity(db, role, None) != group:
            raise sqlite3.DatabaseError(_INCOMPLETE)
        _columns(db, role, table, columns)


def _protect_members(db):
    for role, (table, _) in _TABLES.items():
        for action in ("INSERT", "UPDATE"):
            db.execute(f"""
                CREATE TEMP TRIGGER check_{role}_{action} BEFORE {action} ON {role}.{table}
                WHEN NOT EXISTS(
                    SELECT 1 FROM main.members
                    WHERE scene=NEW.scene AND member_id=NEW.author AND active=1
                )
                BEGIN SELECT RAISE(ABORT,'请使用已登记的成员身份写入。'); END
            """)
    for action, change in (
        ("DELETE", ""),
        ("UPDATE", "(NEW.scene<>OLD.scene OR NEW.member_id<>OLD.member_id) AND"),
    ):
        db.execute(f"""
            CREATE TEMP TRIGGER keep_member_{action} BEFORE {action} ON main.members
            WHEN {change} (
                EXISTS(SELECT 1 FROM items.memos WHERE scene=OLD.scene AND author=OLD.member_id)
                OR EXISTS(SELECT 1 FROM public.public_knowledge WHERE scene=OLD.scene AND author=OLD.member_id)
            )
            BEGIN SELECT RAISE(ABORT,'该成员仍有关联资料，请改为停用。'); END
        """)


def connect(directory: Path, schema: str) -> sqlite3.Connection:
    """连接并核对同一组数据库。schema 是仅含主库表和索引的初始化脚本。"""
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    primary = directory / "xiaosong.sqlite3"
    children = {role: directory / f"{role}.sqlite3" for role in _TABLES}
    # 主库始终先创建。并发首次启动时，检查分库之后再看主库是否存在。
    if any(path.exists() for path in children.values()) and not primary.exists():
        raise sqlite3.DatabaseError(_INCOMPLETE)
    db = sqlite3.connect(_file(primary, create=True), uri=True, timeout=10)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        # 多文件提交需要回滚日志。先锁主库，第二个同时启动的连接会等迁移提交。
        if db.execute("PRAGMA main.journal_mode=DELETE").fetchone()[0] != "delete":
            raise sqlite3.DatabaseError("无法启用跨库事务。")
        db.execute("PRAGMA main.synchronous=FULL")
        # executescript 会先隐式提交，故 BEGIN 必须放在脚本内。后续只使用 execute。
        db.executescript("BEGIN IMMEDIATE;\n" + schema)
        existing = bool(_present(db, "store_identity"))
        for role, path in children.items():
            uri = _file(path, create=not existing)
            db.execute(f"ATTACH DATABASE ? AS {role}", (uri,))
            if db.execute(f"PRAGMA {role}.journal_mode").fetchone()[0] != "delete":
                raise sqlite3.DatabaseError("分库需要使用回滚日志。")
        db.execute("PRAGMA secure_delete=ON")
        if not existing:
            _migrate(db)
        _check(db)
        _protect_members(db)
        db.commit()
        return db
    except BaseException:
        db.close()  # 未提交的建表、拷贝与旧表删除随连接一并回滚。
        raise
