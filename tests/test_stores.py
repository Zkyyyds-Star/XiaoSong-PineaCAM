"""用临时文件模拟单库升级、分库丢失和多连接启动，不接触正式数据库。"""

import os
import sqlite3
import stat
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

from xiaosong import knowledge, personal, stores
from xiaosong.core import _SCHEMA

_MAIN = _SCHEMA + personal.SCHEMA
_OLD_ITEMS = """
CREATE TABLE memos(
    id INTEGER PRIMARY KEY, scene TEXT NOT NULL, author TEXT NOT NULL,
    item_key TEXT NOT NULL, item TEXT NOT NULL, body TEXT NOT NULL, created REAL NOT NULL,
    FOREIGN KEY(scene,author) REFERENCES members(scene,member_id)
);
CREATE INDEX memo_lookup ON memos(scene,item_key,created DESC,id DESC);
"""
_MEMBERS = """
INSERT INTO scenes VALUES('home','家庭','UTC','西安市'),('office','办公室','UTC','西安市');
INSERT INTO members VALUES('home','a','甲',1), ('home','b','乙',0),
    ('home','@guest','访客',0),('office','c','丙',1);
"""
_FILES = ("xiaosong.sqlite3", "public.sqlite3", "items.sqlite3")


def tables(db, role="main"):
    return {
        row[0]
        for row in db.execute(f"SELECT name FROM {role}.sqlite_master WHERE type='table'")
    }


class StoreTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name) / "分库测试 #1%"
        self.root.mkdir()
        self.main = self.root / _FILES[0]

    def connect(self, path=None):
        return closing(stores.connect(path or self.root, _MAIN))

    def old(self, *, public=True):
        with closing(sqlite3.connect(self.main)) as db:
            db.executescript("PRAGMA foreign_keys=ON;" + _SCHEMA + _OLD_ITEMS + _MEMBERS)
            db.executescript("""
                INSERT INTO memos VALUES(11,'home','@guest','电脑','电脑','在桌上',100),
                    (12,'home','b','电脑','电脑','在书房',101),
                    (13,'office','c','电脑','电脑','在会议室',101);
                INSERT INTO events VALUES ('home','memo','b','remember',12,101);
                INSERT INTO messages(scene,sender,recipient,body,created)
                    VALUES ('home','a','b','私人内容',100);
            """)
            if public:
                db.executescript(
                    knowledge.SCHEMA
                    + """
                    INSERT INTO public_knowledge VALUES
                        (18,'home','b','wifi','wifi','访客WiFi密码','Demo-Only',99),
                        (20,'office','c','price','拿铁','拿铁','每杯十八元',100);
                    INSERT INTO events VALUES ('office','price','c','publish',20,100);
                """
                )

    def test_three_files_legacy_ids_and_unqualified_queries_survive_reopen(self):
        self.old()
        for _ in range(2):
            with self.connect() as db:
                self.assertFalse(db.in_transaction)
                self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                self.assertIs(db.row_factory, sqlite3.Row)
                self.assertTrue(
                    {"personal_notes", "members", "messages", "events"} <= tables(db)
                )
                self.assertFalse({"memos", "public_knowledge"} & tables(db))
                self.assertEqual(tables(db, "public"), {"store_identity", "public_knowledge"})
                self.assertEqual(tables(db, "items"), {"store_identity", "memos"})
                self.assertEqual(
                    [r["id"] for r in db.execute("SELECT id FROM memos ORDER BY id")],
                    [11, 12, 13],
                )
                self.assertEqual(
                    db.execute("SELECT body FROM messages").fetchone()[0], "私人内容"
                )
                self.assertEqual(
                    db.execute(
                        "SELECT body FROM memos JOIN events ON events.item_id=memos.id WHERE request_id='memo'"
                    ).fetchone()[0],
                    "在书房",
                )
                self.assertEqual(
                    knowledge.lookup(db, "home", "wifi", "无线网密码")["text"], "Demo-Only"
                )
                self.assertEqual(
                    db.execute(
                        "SELECT body FROM public_knowledge JOIN events ON events.item_id=public_knowledge.id WHERE request_id='price'"
                    ).fetchone()[0],
                    "每杯十八元",
                )
                self.assertEqual(
                    db.execute("PRAGMA items.index_list(memos)").fetchone()["name"],
                    "memo_lookup",
                )
        for file in _FILES:
            path = self.root / file
            self.assertTrue(path.is_file())
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_old_install_without_price_table_and_fresh_scene(self):
        self.old(public=False)
        with self.connect() as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM public_knowledge").fetchone()[0], 0
            )
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memos").fetchone()[0], 3)
        with self.connect(self.root / "new") as db:
            db.executescript(_MEMBERS)
            with db:
                row = knowledge.publish(db, "home", "a", "fact", "营业时间", "周一营业", 1)
                db.execute("INSERT INTO events VALUES ('home','new','a','publish',?,1)", (row,))
                db.execute("INSERT INTO memos VALUES(1,'home','a','笔','笔','在桌上',2)")
        with self.connect(self.root / "new") as db:
            self.assertEqual(
                knowledge.lookup(db, "home", "fact", "开门时间")["text"], "周一营业"
            )
            self.assertEqual(db.execute("SELECT body FROM memos").fetchone()[0], "在桌上")

    def test_database_group_checks_apply_to_new_connections_and_all_scenes(self):
        self.old()
        for _ in range(2):
            with self.connect() as db:
                for author in ("c", "missing", "b", "@guest"):
                    with self.subTest(author=author), self.assertRaises(sqlite3.IntegrityError):
                        db.execute(
                            "INSERT INTO memos VALUES(14,'home',?,'笔','笔','书房',1)",
                            (author,),
                        )
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("UPDATE public_knowledge SET author='a' WHERE scene='office'")
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("DELETE FROM members WHERE member_id='c'")
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("UPDATE members SET member_id='new' WHERE member_id='@guest'")
                db.execute("UPDATE members SET active=0 WHERE member_id='c'")
                db.rollback()

    def test_event_conflict_rolls_back_shared_and_public_writes(self):
        self.old()
        with self.connect() as db:
            with self.assertRaises(sqlite3.IntegrityError), db:
                self.assertEqual(
                    knowledge.publish(db, "office", "c", "price", "拿铁", "每杯二十元", 103), 20
                )
                db.execute("INSERT INTO memos VALUES(14,'home','a','笔','笔','书房',103)")
                db.execute("INSERT INTO events VALUES('office','price','c','publish',20,103)")
        with self.connect() as db:
            self.assertEqual(
                knowledge.lookup(db, "office", "price", "拿铁")["text"], "每杯十八元"
            )
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memos").fetchone()[0], 3)

    def test_failure_after_public_copy_retains_both_original_tables(self):
        self.old()
        with closing(sqlite3.connect(self.main)) as db:
            db.execute("ALTER TABLE memos ADD COLUMN custom TEXT")
        with self.assertRaises(sqlite3.DatabaseError), self.connect():
            self.fail("不应忽略无法保留的列")
        with closing(sqlite3.connect(self.main)) as db:
            self.assertNotIn("store_identity", tables(db))
            self.assertNotIn("personal_notes", tables(db))
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM public_knowledge").fetchone()[0], 2
            )
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memos").fetchone()[0], 3)
        for name in _FILES[1:]:
            with closing(sqlite3.connect(self.root / name)) as db:
                self.assertEqual(tables(db), set())

    def test_orphan_history_must_be_repaired_before_migration(self):
        self.old()
        with closing(sqlite3.connect(self.main)) as db, db:
            db.execute("UPDATE memos SET author='missing' WHERE id=12")
        with self.assertRaises(sqlite3.IntegrityError), self.connect():
            self.fail("找不到成员的旧记录不能静默迁移")
        with closing(sqlite3.connect(self.main)) as db, db:
            db.execute("UPDATE memos SET author='b' WHERE id=12")
        with self.connect() as db:
            self.assertEqual(
                db.execute("SELECT author FROM memos WHERE id=12").fetchone()[0], "b"
            )

    def test_no_recreating_missing_or_empty_databases(self):
        self.old()
        with self.connect():
            pass
        for name in _FILES:
            path = self.root / name
            saved = path.with_suffix(".saved")
            path.rename(saved)
            with self.subTest(missing=name), self.assertRaises(sqlite3.DatabaseError):
                stores.connect(self.root, _MAIN).close()
            self.assertFalse(path.exists())
            path.touch()
            with self.subTest(empty=name), self.assertRaises(sqlite3.DatabaseError):
                stores.connect(self.root, _MAIN).close()
            self.assertEqual(path.stat().st_size, 0)
            saved.replace(path)
        with self.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM memos").fetchone()[0], 3)

    def test_mixed_backups_or_reintroduced_old_tables_are_not_used(self):
        self.old()
        with self.connect(), self.connect(self.root / "other"):
            pass
        public = self.root / "public.sqlite3"
        public.rename(self.root / "saved")
        (self.root / "other" / "public.sqlite3").rename(public)
        with self.assertRaises(sqlite3.DatabaseError):
            stores.connect(self.root, _MAIN).close()
        (self.root / "saved").replace(public)
        with closing(sqlite3.connect(self.main)) as db:
            db.executescript(_OLD_ITEMS)
        with self.assertRaises(sqlite3.DatabaseError):
            stores.connect(self.root, _MAIN).close()

    def test_reject_hardlinked_stores(self):
        with self.connect():
            pass
        try:
            os.link(self.root / "items.sqlite3", self.root / "unexpected-copy")
        except OSError:
            self.skipTest("该文件系统不允许创建硬链接")
        with self.assertRaises(sqlite3.DatabaseError):
            stores.connect(self.root, _MAIN).close()

    def _simultaneous_open(self, expected):
        barrier = Barrier(3)

        def read(_):
            barrier.wait(timeout=10)
            with self.connect() as db:
                return tuple(
                    db.execute(
                        "SELECT group_id, (SELECT COUNT(*) FROM memos) FROM main.store_identity"
                    ).fetchone()
                )

        with ThreadPoolExecutor(max_workers=3) as workers:
            results = list(workers.map(read, range(3)))
        self.assertEqual(len(set(results)), 1)
        self.assertEqual(results[0][1], expected)

    def test_simultaneous_creation_uses_one_group(self):
        self._simultaneous_open(0)

    def test_simultaneous_first_open_migrates_once(self):
        self.old()
        self._simultaneous_open(3)


if __name__ == "__main__":
    unittest.main()
