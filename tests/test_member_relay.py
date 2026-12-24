"""模拟家庭成员的识别结果，使用真实场景、会话和隔离的 SQLite 库。"""

from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from xiaosong.core import Core
from xiaosong.session import Session
from xiaosong.settings import load
from xiaosong.touch import Touch


MEMBERS = ("lin", "min", "an")
# 发件人、收件人、发件人口述的称呼、对收件人应使用的发件人称呼。
ROUTES = (
    ("lin", "min", "姐姐", "弟弟"),
    ("min", "lin", "弟弟", "姐姐"),
    ("an", "min", "妈妈", "小安"),
    ("min", "an", "安安", "妈妈"),
    ("lin", "an", "小安", "小林"),
    ("an", "lin", "林林", "小安"),
)


class MemberRelayTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.dict("os.environ", XIAOSONG_DATA_DIR=tmp.name):
            self.cfg = load()
        self.cfg["cloud"].update(enabled=False, primary_intent=False, replies=False)
        self.cfg["weather"]["enabled"] = False
        self.now = 1_800_000_000.0
        self.core = None
        self.reopen(*MEMBERS)
        self.addCleanup(lambda: self.core.close())

    def reopen(self, *enrolled):
        if self.core:
            self.core.close()
        self.core = Core(self.cfg, enrolled=enrolled)
        self.dialog = Session(self.cfg, self.core)
        self.frames()

    def frames(self, *members):
        self.count = len(members)
        for _ in range(3):
            self.now += 0.5
            self.core.observe(list(members), self.count, self.now)

    def say(self, words, speaker=None, turn=None):
        turn = turn or self.dialog.begin(self.core.actor, self.now)
        intent = self.dialog.interpret(turn, words)
        return self.dialog.submit_verified(turn, intent, self.now, speaker, self.count)

    def unread(self):
        return [tuple(row) for row in self.core.db.execute(
            "SELECT sender,recipient,body FROM messages WHERE completed IS NULL ORDER BY id"
        )]

    def test_every_direction_spoken_with_face_or_voice_then_opposite_auth_to_read(self):
        for sender, target, alias, source in ROUTES:
            for voice in (False, True):
                with self.subTest(sender=sender, target=target, voice=voice):
                    if voice:
                        self.frames()
                    else:
                        self.frames(sender)
                    body = "下午记得拿快递"
                    answer = self.say(f"给{alias}留言，{body}", sender if voice else None)
                    self.assertTrue(answer["ok"], answer)
                    self.assertFalse(answer.get("waiting_enrollment"))
                    self.assertEqual(self.unread(), [(sender, target, body)])
                    self.assertEqual(set(self.core.wake_inbox(self.now)), {target})
                    # 第三位成员既听不到自动转达，主动问也拿不到正文。
                    other, = set(MEMBERS) - {sender, target}
                    self.frames(other)
                    self.assertIsNone(self.core.next_delivery(self.now))
                    self.assertNotIn(body, self.say("我有留言吗")["text"])
                    if voice:
                        self.frames(target)
                        item = self.core.next_delivery(self.now)
                        token, facts = item["id"], item["reply"].context
                    else:
                        self.frames()
                        item = self.say("我有留言吗", target)
                        self.assertTrue(item["voice_only"])
                        token, facts = item["delivery_id"], item["facts"]
                    self.assertEqual(item["recipient"], target)
                    self.assertEqual(facts["留言"], [{"来自": source, "原话": body}])
                    self.core.finish(token, True, self.now)
                    self.assertFalse(self.unread())
                    self.frames(target)
                    self.assertIsNone(self.core.next_delivery(self.now))

    def test_touch_selection_binds_recipient_even_when_body_mentions_another_member(self):
        for sender, target, _, _ in ROUTES:
            with self.subTest(sender=sender, target=target):
                self.frames(sender)
                device = SimpleNamespace(
                    cfg=self.cfg, core=self.core, dialog=self.dialog, audio=SimpleNamespace(),
                    count=1, face_in_frame=sender, wake_member=lambda now: self.core.actor,
                    mode="idle",
                )
                ui = Touch(device)
                ui.activate("mail", self.now)
                ui.activate("send", self.now)
                self.assertEqual(ui.page, "send")
                self.assertEqual(len(ui.rows), 2)
                selected, = [str(i) for i, (label, _) in enumerate(ui.rows)
                             if self.core.names[target] in label]
                ui.activate(selected, self.now)
                capture = device.queued_plan
                self.assertEqual(capture.owner, sender)
                turn = self.dialog.begin(sender, self.now)
                other, = set(MEMBERS) - {sender, target}
                body = f"请转告{self.core.names[other]}带伞"
                intent = capture.interpret(self.dialog, turn, body, None)
                result = self.dialog.submit_verified(turn, intent, self.now, count=1)
                self.assertTrue(result["ok"], result)
                self.assertEqual(self.unread(), [(sender, target, body)])
                self.frames(target)
                self.core.finish(self.core.next_delivery(self.now)["id"], True, self.now)

    def test_notice_interruption_switch_and_stale_receipt_do_not_mark_read(self):
        self.frames("lin")
        self.assertTrue(self.say("给姐姐留言，快递在门口")["ok"])
        self.frames("an", "min")
        notice = self.core.next_delivery(self.now)
        self.assertTrue(notice["notice"])
        self.assertNotIn("快递", str(notice))
        self.core.finish(notice["id"], True, self.now)
        self.assertFalse(self.say("我有留言吗", "min")["ok"])
        self.frames("min")
        first = self.core.next_delivery(self.now)
        receipt = self.core.message_receipt(first["id"], self.now)
        self.assertIsNotNone(receipt)
        self.frames("an")
        self.assertFalse(self.core.delivery_valid(first["id"], self.now))
        self.assertFalse(self.core.confirm_heard(receipt, self.now))
        self.core.finish(first["id"], True, self.now)
        self.assertIsNone(self.core.next_delivery(self.now))
        self.frames("min")
        retry = self.core.next_delivery(self.now)
        self.core.finish(retry["id"], False, self.now)
        self.assertEqual(self.unread(), [("lin", "min", "快递在门口")])
        last = self.core.next_delivery(self.now)
        self.assertIn("快递在门口", last["text"])
        self.core.finish(last["id"], True, self.now)
        self.assertFalse(self.unread())

    def test_conflicting_identity_or_spoken_name_never_authorizes_a_write(self):
        self.frames("lin")
        self.assertFalse(self.say("给姐姐留言，早点回家", "an")["ok"])
        turn = self.dialog.begin("lin", self.now)
        self.frames("an")
        self.assertFalse(self.say("给妈妈留言，早点回家", "an", turn)["ok"])
        self.frames()
        self.assertFalse(self.say("给姐姐留言，早点回家")["ok"])
        fake = dict(action="message", recipient="姐姐", text="回家", actor="lin",
                    sender="lin", verified_speaker="lin")
        self.assertFalse(self.core.execute("fake", "lin", fake, self.now)["ok"])
        self.assertFalse(self.unread())

    def test_configured_member_without_enrollment_cannot_claim_sender_identity(self):
        self.reopen("lin")
        self.frames("min")
        self.assertFalse(self.say("给弟弟留言，帮我开门")["ok"])
        self.frames()
        intent = dict(action="message", recipient="弟弟", text="帮我开门")
        self.assertFalse(self.core.execute(
            "voice", "min", intent, self.now, verified_speaker="min"
        )["ok"])
        self.assertFalse(self.unread())
        self.assertEqual(self.core.db.execute("SELECT count(*) FROM events").fetchone()[0], 0)

    def test_voice_only_sender_gets_private_waiting_status_without_names_or_body(self):
        self.reopen("lin")
        result = self.say("给敏敏留言，帮我拿快递", "lin")
        self.assertTrue(result["ok"], result)
        self.assertIs(result.get("waiting_enrollment"), True)
        for text in ("小林", "姐姐", "敏敏", "王敏", "快递"):
            self.assertNotIn(text, str(result))
        self.assertEqual(self.unread(), [("lin", "min", "帮我拿快递")])
        self.reopen("lin", "min")
        item = self.say("我有留言吗", "min")
        self.assertTrue(item["voice_only"])
        self.assertIn("快递", item["text"])
        self.core.finish(item["delivery_id"], True, self.now)
        self.assertFalse(self.unread())

    def test_waiting_recipient_cannot_read_by_face_or_voice_until_registered(self):
        self.reopen("lin")
        self.frames("lin")
        answer = self.say("给姐姐留言，钥匙在门口")
        self.assertTrue(answer["ok"], answer)
        self.assertIs(answer.get("waiting_enrollment"), True)
        self.assertEqual(self.unread(), [("lin", "min", "钥匙在门口")])
        self.assertFalse(self.core.wake_inbox(self.now))
        self.frames("min")
        self.assertIsNone(self.core.next_delivery(self.now))
        self.assertFalse(self.say("我有留言吗")["ok"])
        self.frames()
        voice = self.core.execute(
            "claim", "min", {"action": "inbox"}, self.now,
            verified_speaker="min", voice_only=True,
        )
        self.assertFalse(voice["ok"])
        self.assertNotIn("钥匙", str(voice))
        self.reopen("lin", "an")
        self.frames("an")
        self.assertIsNone(self.core.next_delivery(self.now))
        self.reopen(*MEMBERS)
        self.assertEqual(set(self.core.wake_inbox(self.now)), {"min"})
        self.frames("min")
        item = self.core.next_delivery(self.now)
        self.assertIn("钥匙在门口", item["text"])
        self.core.finish(item["id"], True, self.now)
        self.reopen(*MEMBERS)
        self.frames("min")
        self.assertIsNone(self.core.next_delivery(self.now))
        self.assertFalse(self.unread())

    def test_relationship_alias_is_scoped_to_sender_and_expired_draft_cannot_resume(self):
        # “妈妈”只登记在小安名下。不能沿用小安的关系把小林的留言投给王敏。
        self.frames("lin")
        result = self.say("给妈妈留言，记得取车")
        self.assertEqual(result.get("clarify"), "recipient")
        draft = self.dialog.begin("lin", self.now)
        self.now += 46
        self.frames("lin")
        self.assertFalse(self.say("王敏", turn=draft)["ok"])
        self.assertFalse(self.unread())
        self.assertIsNone(self.dialog.pending)

    def test_ambiguous_alias_includes_waiting_member_and_clarification_stays_with_sender(self):
        for member in self.cfg["members"][1:]:
            member["aliases"].append("小宝")
        self.reopen("lin", "min")
        self.frames("lin")
        first = self.say("给小宝留言，拿好雨伞")
        self.assertEqual(first.get("clarify"), "recipient")
        self.assertFalse(self.unread())
        turn = self.dialog.begin("lin", self.now)
        self.frames("min")
        self.assertFalse(self.say("小安", "min", turn)["ok"])
        self.assertFalse(self.unread())
        self.frames("lin")
        self.assertEqual(self.say("给小宝留言，带水杯").get("clarify"), "recipient")
        response = self.say("安安")
        self.assertIs(response.get("waiting_enrollment"), True)
        self.assertEqual(self.unread(), [("lin", "an", "带水杯")])

    def test_later_enrollment_does_not_expand_existing_family_broadcast(self):
        self.reopen("lin")
        self.frames("lin")
        self.assertFalse(self.say("告诉大家，记得关窗")["ok"])
        self.reopen("lin", "min")
        self.frames("lin")
        self.assertTrue(self.say("告诉大家，记得关窗")["ok"])
        self.reopen(*MEMBERS)
        self.assertEqual(self.unread(), [("lin", "min", "记得关窗")])
        self.frames("an")
        self.assertIsNone(self.core.next_delivery(self.now))
