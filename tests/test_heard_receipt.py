"""“我听到了”只确认中断前实际转达的单条留言，全程使用虚构成员与临时数据库。"""

from tempfile import TemporaryDirectory
from unittest import TestCase

from xiaosong.core import Core


class HeardReceiptTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = {
            "scene": "home",
            "data_dir": tmp.name,
            "members": [
                {"id": "a", "name": "甲"},
                {"id": "b", "name": "乙"},
                {"id": "c", "name": "丙"},
            ],
        }
        self.c = Core(self.cfg)
        self.addCleanup(self.c.close)
        self.t = 1_800_000_000.0

    def send(self, key="first", **fields):
        cmd = dict(action="message", recipient="乙", text="出门带伞")
        cmd.update(fields)
        answer = self.c.execute(key, "a", cmd, self.t, verified_speaker="a")
        self.assertTrue(answer["ok"], answer)

    def face(self, member="b", count=1):
        self.c.observe([member], count, self.t)
        self.t += 1
        self.c.observe([member], count, self.t)

    def start(self, **fields):
        self.send(**fields)
        self.face()
        token = self.c.next_delivery(self.t)["id"]
        receipt = self.c.message_receipt(token, self.t)
        self.assertIsNotNone(receipt)
        self.assertEqual(receipt[0], "b")
        return token, receipt

    def interrupted(self, **fields):
        token, receipt = self.start(**fields)
        self.c.finish(token, False, self.t)
        return receipt

    def read_rows(self):
        return [tuple(r) for r in self.c.db.execute(
            "SELECT recipient,id FROM messages WHERE completed IS NOT NULL ORDER BY id"
        )]

    def test_explicit_confirmation_is_one_shot_and_bound_to_original(self):
        token, receipt = self.start()
        self.assertFalse(self.c.confirm_heard(receipt, self.t))
        self.c.finish(token, False, self.t)
        self.c.observe([], 0, self.t)
        self.send("later", text="再带钥匙")
        self.send("other", recipient="丙")
        self.face()
        self.assertFalse(self.c.confirm_heard(("b", receipt[1] + 1), self.t))
        self.assertFalse(self.c.confirm_heard(("b", receipt[1]), self.t))
        self.assertEqual(self.read_rows(), [])
        self.assertTrue(self.c.confirm_heard(receipt, self.t))
        self.assertFalse(self.c.confirm_heard(receipt, self.t))
        self.assertEqual(self.read_rows(), [receipt])
        self.assertIn("再带钥匙", self.c.next_delivery(self.t)["text"])

    def test_invalid_token_stale_frame_and_successful_finish(self):
        token, receipt = self.start()
        for value in (None, "wrong", ""):
            self.assertIsNone(self.c.message_receipt(value, self.t))
        self.assertIsNone(self.c.message_receipt(token, self.t + 2))
        self.c.finish(token, True, self.t)
        self.assertIsNone(self.c.message_receipt(token, self.t))
        self.assertFalse(self.c.confirm_heard(receipt, self.t))
        self.assertEqual(self.read_rows(), [receipt])

    def test_must_have_a_fresh_stable_solo_face_when_confirming(self):
        token, receipt = self.start()
        self.c.observe([], 0, self.t)
        self.assertFalse(self.c.confirm_heard(receipt, self.t))
        self.face("c")
        self.assertFalse(self.c.confirm_heard(receipt, self.t))
        self.face("b", count=2)
        self.assertFalse(self.c.confirm_heard(receipt, self.t))
        self.c.observe(["b"], 1, self.t)
        self.assertFalse(self.c.confirm_heard(receipt, self.t))
        self.face()
        for bad in (None, True, float("nan"), self.t - 1, self.t + 2):
            self.assertFalse(self.c.confirm_heard(receipt, bad))
        self.assertFalse(self.c.confirm_heard(None, self.t))
        self.assertEqual(self.read_rows(), [])
        self.assertTrue(self.c.confirm_heard(receipt, self.t))

    def test_generic_notice_is_not_a_message_receipt(self):
        self.send()
        self.face(count=2)
        item = self.c.next_delivery(self.t)
        self.assertTrue(item["notice"])
        self.assertIsNone(self.c.message_receipt(item["id"], self.t))
        self.assertEqual(self.read_rows(), [])

    def test_timer_is_not_a_message_receipt(self):
        self.send(action="remind", when=self.t + 1)
        self.face()
        item = self.c.next_delivery(self.t)
        self.assertIn("timer_id", item)
        self.assertIsNone(self.c.message_receipt(item["id"], self.t))

    def test_no_receipt_for_personal_note_empty_response_or_multi_message_answer(self):
        self.c.observe([], 0, self.t)
        for key, action in (("note", "notes"), ("empty", "inbox"), ("many", "inbox")):
            if key == "many":
                self.send()
                self.send("second")
            answer = self.c.execute(
                key, "b", {"action": action}, self.t, verified_speaker="b", voice_only=True
            )
            token = answer["delivery_id"]
            self.assertIsNone(self.c.message_receipt(token, self.t))
            self.c.finish(token, False, self.t)
        self.assertEqual(self.read_rows(), [])

    def test_voice_inbox_still_requires_a_face_for_the_button(self):
        self.send()
        self.c.observe([], 0, self.t)
        answer = self.c.execute(
            "inbox", "b", {"action": "inbox"}, self.t, verified_speaker="b", voice_only=True
        )
        token = answer["delivery_id"]
        receipt = self.c.message_receipt(token, self.t)
        self.c.finish(token, False, self.t)
        self.assertFalse(self.c.confirm_heard(receipt, self.t))
        self.face()
        self.assertTrue(self.c.confirm_heard(receipt, self.t))

    def test_family_only_marks_this_recipient_and_checks_expiry(self):
        receipt = self.interrupted(action="family", expiry=self.t + 8)
        self.assertTrue(self.c.confirm_heard(receipt, self.t))
        self.face("c")
        token = self.c.next_delivery(self.t)["id"]
        other = self.c.message_receipt(token, self.t)
        self.c.finish(token, False, self.t)
        self.t += 5
        self.face("c")
        self.assertFalse(self.c.confirm_heard(other, self.t))
        self.assertEqual(self.read_rows(), [receipt])

    def test_unavailable_family_item_cannot_be_acknowledged(self):
        receipt = self.interrupted(action="family")
        with self.c.db:
            self.c.db.execute(
                "UPDATE family_delivery SET available=? WHERE message_id=?",
                (self.t + 20, receipt[1]),
            )
        self.assertFalse(self.c.confirm_heard(receipt, self.t))
        self.assertEqual(self.read_rows(), [])

    def test_scene_change_replay_and_newer_playback_fail_closed(self):
        receipt = self.interrupted()
        office = Core(dict(self.cfg, scene="office"))
        self.addCleanup(office.close)
        office.observe(["b"], 1, self.t - 1)
        office.observe(["b"], 1, self.t)
        self.assertFalse(office.confirm_heard(receipt, self.t))
        token = self.c.next_delivery(self.t)["id"]
        next_receipt = self.c.message_receipt(token, self.t)
        self.c.finish(token, False, self.t)
        self.assertFalse(self.c.confirm_heard(receipt, self.t))
        self.assertTrue(self.c.confirm_heard(next_receipt, self.t))
