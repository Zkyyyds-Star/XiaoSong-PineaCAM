"""姓名变更和真实留言业务联测。只模拟身份核验结果，名单与三份数据库全在临时目录。"""

from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from xiaosong import member_names
from xiaosong.core import Core
from xiaosong.session import Session
from xiaosong.settings import load


class NameDeliveryTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        with patch.dict("os.environ", XIAOSONG_DATA_DIR=temp.name):
            self.base = load()
        self.base["cloud"].update(enabled=False, primary_intent=False, replies=False)
        self.base["weather"]["enabled"] = False
        self.now = 1_800_000_000.0
        self.core = None
        self.restart("lin", "min", "an")
        self.addCleanup(lambda: self.core.close())

    def restart(self, *enrolled):
        if self.core:
            self.core.close()
        self.cfg = member_names.apply_saved(self.base)
        self.core = Core(self.cfg, enrolled=enrolled)
        self.session = Session(self.cfg, self.core)
        self.face(None)

    def face(self, actor):
        frame = [actor] if actor else []
        for _ in range(3):
            self.now += 0.5
            self.core.observe(frame, len(frame), self.now)

    def confirm(self, actor, target, spoken):
        self.face(actor)
        enrolled = self.core.enrolled
        draft = member_names.prepare(self.cfg, self.core.actor, target, spoken, enrolled)
        saved = member_names.commit(self.cfg, draft, enrolled)
        self.restart(*enrolled)
        self.assertEqual(self.cfg, saved)
        member, = [m for m in self.cfg["members"] if m["name"] == draft["name"]]
        return member["id"]

    def speak(self, actor, words, *, voice=False):
        self.face(None if voice else actor)
        turn = self.session.begin(self.core.actor, self.now)
        intent = self.session.interpret(turn, words)
        return self.session.submit_verified(
            turn, intent, self.now, speaker=actor if voice else None, count=0 if voice else 1
        )

    def unread(self):
        return [tuple(row) for row in self.core.db.execute(
            "SELECT sender,recipient,body FROM messages WHERE completed IS NULL ORDER BY id"
        )]

    def test_create_name_leave_message_then_enroll_and_read_once(self):
        self.restart("lin")
        key = self.confirm("lin", None, "他叫阿杰")
        self.assertNotIn(key, self.core.enrolled)
        answer = self.speak("lin", "给阿杰留言，书在桌上")
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(self.unread(), [("lin", key, "书在桌上")])
        with self.subTest(stage="waiting"):
            self.assertIs(answer.get("waiting_enrollment"), True)
            self.assertFalse(self.core.wake_inbox(self.now))
        with self.subTest(stage="not_yet_verified"):
            unverified = self.speak(key, "我有留言吗", voice=True)
            self.assertFalse(unverified["ok"])
            self.assertNotIn("书在桌上", str(unverified))
        # 模拟独立录入流程已成功。新成员无需重发或重新绑定旧消息。
        self.restart("lin", key)
        self.assertEqual(set(self.core.wake_inbox(self.now)), {key})
        self.face("lin")
        self.assertIsNone(self.core.next_delivery(self.now))
        self.face(key)
        item = self.core.next_delivery(self.now)
        self.assertEqual(item["recipient"], key)
        self.assertIn("书在桌上", item["text"])
        self.core.finish(item["id"], True, self.now)
        self.restart("lin", key)
        self.face(key)
        self.assertIsNone(self.core.next_delivery(self.now))
        self.assertFalse(self.unread())

    def test_self_rename_keeps_old_mail_aliases_and_both_relationships(self):
        self.assertTrue(self.speak("lin", "给王敏留言，明早去拿快递")["ok"])
        self.assertEqual(self.confirm("min", "min", "我的名字叫李晴"), "min")
        self.assertEqual(self.unread(), [("lin", "min", "明早去拿快递")])
        self.assertEqual(self.core._resolve("lin", "王敏"), [])
        self.assertEqual(self.core._resolve("lin", "李晴"), ["min"])
        self.assertEqual(self.core._resolve("min", "弟弟"), ["lin"])
        # 原称呼由发送人视角决定。未明确保留的旧显示名不能当作别名继续投递。
        for actor, label, body in (
            ("lin", "李晴", "门口有包裹"),
            ("lin", "小敏", "别忘带伞"),
            ("lin", "敏敏", "水果在冰箱"),
            ("lin", "姐姐", "客厅有新书"),
            ("an", "妈妈", "杯子在餐桌上"),
        ):
            with self.subTest(actor=actor, label=label):
                answer = self.speak(actor, f"给{label}留言，{body}")
                self.assertTrue(answer["ok"], answer)
                self.assertFalse(answer.get("waiting_enrollment"))
                self.assertEqual(self.unread()[-1], (actor, "min", body))
        old = self.speak("lin", "给王敏留言，旧称呼不能投递")
        self.assertEqual(old.get("clarify"), "recipient")
        self.assertEqual(len(self.unread()), 6)
        self.restart("lin", "min", "an")
        reply = self.speak("min", "我有留言吗", voice=True)
        self.assertEqual(reply["recipient"], "min")
        self.assertEqual(reply["facts"]["留言"][0], {"来自": "弟弟", "原话": "明早去拿快递"})
        self.assertEqual([s["原话"] for s in reply["facts"]["留言"]], [r[2] for r in self.unread()])
        self.core.finish(reply["delivery_id"], True, self.now)
        self.assertFalse(self.unread())

    def test_another_person_cannot_redirect_waiting_mail_by_renaming_a_member(self):
        self.restart("lin")
        self.assertTrue(self.speak("lin", "给姐姐留言，记得关窗")["ok"])
        draft = member_names.prepare(self.cfg, "lin", "min", "改成小雨", self.core.enrolled)
        self.restart("lin", "min")
        with self.assertRaises(ValueError):
            member_names.commit(self.cfg, draft, self.core.enrolled)
        with self.assertRaises(ValueError):
            member_names.prepare(self.cfg, "lin", "min", "改成小雨", self.core.enrolled)
        self.restart("lin", "min")
        self.assertEqual(self.core.names["min"], "王敏")
        self.assertFalse(self.core._resolve("lin", "小雨"))
        self.assertEqual(self.unread(), [("lin", "min", "记得关窗")])
        self.face("min")
        item = self.core.next_delivery(self.now)
        self.assertIn("记得关窗", item["text"])
        self.core.finish(item["id"], True, self.now)
        self.assertFalse(self.unread())

    def test_retired_name_cannot_be_reassigned_and_mail_stays_with_each_member_id(self):
        first = self.confirm("lin", None, "小夏")
        self.restart("lin", first)
        self.assertTrue(self.speak("lin", "给小夏留言，带上钥匙")["ok"])
        self.assertEqual(self.confirm(first, first, "请叫我阿夏"), first)
        self.assertFalse(self.core._resolve("lin", "小夏"))
        with self.assertRaises(ValueError):
            member_names.prepare(self.cfg, "lin", None, "小夏", self.core.enrolled)
        self.assertEqual(self.unread(), [("lin", first, "带上钥匙")])
        second = self.confirm("lin", None, "小冬")
        self.assertNotEqual(first, second)
        self.restart("lin", first, second)
        with self.assertRaises(ValueError):
            member_names.prepare(self.cfg, second, second, "我叫小夏", self.core.enrolled)
        self.assertFalse(self.core._resolve("lin", "小夏"))
        self.assertEqual(self.core._resolve("lin", "阿夏"), [first])
        self.assertTrue(self.speak("lin", "给小冬留言，带上雨伞")["ok"])
        self.assertEqual(self.unread(), [("lin", first, "带上钥匙"), ("lin", second, "带上雨伞")])
        for owner, expected, excluded in ((second, "雨伞", "钥匙"), (first, "钥匙", "雨伞")):
            result = self.speak(owner, "我有留言吗", voice=True)
            self.assertEqual(result["recipient"], owner)
            self.assertIn(expected, result["text"])
            self.assertNotIn(excluded, result["text"])
            self.core.finish(result["delivery_id"], True, self.now)
        self.assertFalse(self.unread())
