"""声纹和人脸只在当前会话绑定。测试以本地编号代替实际生物特征。"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from xiaosong.core import Core
from xiaosong.session import Session, resolve_actor
from xiaosong.settings import load


class IdentityTests(unittest.TestCase):
    def setUp(self):
        data = TemporaryDirectory()
        self.addCleanup(data.cleanup)
        cfg = load(Path(__file__).resolve().parents[1] / "config" / "home.json")
        cfg["data_dir"] = data.name
        cfg["members"][1]["aliases"].append("同名")
        cfg["members"][2]["aliases"].append("同名")
        self.core = Core(cfg)
        self.addCleanup(self.core.close)
        self.session = Session(cfg, self.core)
        self.now = 1_800_000_000.0

    def frames(self, *members, count=None, seconds=1):
        self.count = count if count is not None else len(members)
        for _ in range(2 * seconds + 1):
            self.now += 0.5
            self.core.observe(list(members), self.count, self.now)

    def submit(self, words, speaker=None, *, turn=None):
        turn = turn or self.session.begin(self.core.actor, self.now)
        intent = self.session.interpret(turn, words)
        return self.session.submit_verified(turn, intent, self.now, speaker, self.count)

    def writes(self):
        return self.core.db.execute("SELECT count(*) FROM events").fetchone()[0]

    def assert_public(self, answer):
        self.assertTrue(answer["ok"], answer)
        for field in ("recipient", "voice_only", "delivery_id"):
            self.assertNotIn(field, answer)

    def test_resolve_actor(self):
        for face, speaker, count, changed, expected in [
            ("lin", None, 1, False, ("lin", "face")),
            (None, "min", 0, False, ("min", "voice")),
            (None, "min", 1, False, ("min", "voice")),
            ("lin", "lin", 1, False, ("lin", "both")),
            (None, "lin", 3, False, ("lin", "voice")),
            ("lin", None, 2, False, (None, "multiple")),
            (None, None, 1, False, (None, "unknown")),
            ("lin", "min", 1, False, (None, "conflict")),
            ("lin", "min", 2, False, (None, "conflict")),
            (None, "lin", 0, True, (None, "conflict")),
            ("lin", "lin", 1, True, (None, "conflict")),
            ("lin", "lin", -1, False, (None, "invalid_frame")),
        ]:
            with self.subTest(face=face, speaker=speaker, count=count, changed=changed):
                self.assertEqual(resolve_actor(face, speaker, count, changed), expected)

    def test_voice_only_writes_do_not_create_a_persistent_identity(self):
        self.frames()
        private = self.submit("小松，给姐姐留言，钥匙在鞋柜里", speaker="lin")
        self.assertTrue(private["ok"], private)
        self.assertEqual(set(private), {"ok", "text"})
        for forbidden in ("林", "敏", "柜", "钥匙", "姐姐"):
            self.assertNotIn(forbidden, private["text"])
        self.assertIsNone(self.core.actor)
        for phrase in [
            "小松，明天下午三点提醒我去见朋友",
            "小松，笔记本放在桌子上了",
        ]:
            result = self.submit(phrase, speaker="lin")
            self.assert_public(result)
            self.assertIsNone(self.core.actor)
        self.assertFalse(self.submit("小松，下次出门提醒我拿钥匙")["ok"])
        self.assertEqual(self.writes(), 3)
        self.frames("min")
        item = self.core.next_delivery(self.now)
        self.assertIn("小林给你留言", item["text"])
        self.assertIn("鞋柜", item["text"])
        self.core.finish(item["id"], True, self.now)
        self.assertIn("桌子", self.submit("小松，电脑在哪")["text"])

    def test_personal_schedule_still_requires_solo_but_memo_query_is_public(self):
        self.frames()
        self.assertTrue(self.submit("给姐姐留言，钥匙在柜子里", "lin")["ok"])
        self.assert_public(self.submit("笔记本放在桌上了", "lin"))
        for count in (0, 1, 2):
            self.frames(count=count)
            before = self.core.db.total_changes
            self.assertFalse(self.submit("笔记本放在门口了")["ok"])
            self.assertEqual(self.core.db.total_changes, before)
            response = self.submit("小松，我的安排", "min")
            self.assertFalse(response["ok"])
            self.assertIn("单独面对镜头", response["text"])
            self.assertNotIn("柜子", response["text"])
            self.assertNotIn("delivery_id", response)
            memo = self.submit("小松，电脑在哪")
            self.assert_public(memo)
            self.assertIn("桌上", memo["text"])
            self.assertNotIn("柜子", str(memo))
            self.assertFalse(self.submit("小松，我有新留言吗")["ok"])
        self.frames("min")
        answer = self.submit("小松，我有新留言吗", "min")
        self.assertEqual(answer["recipient"], "min")
        self.assertIn("柜子", answer["text"])
        self.core.finish(answer["delivery_id"], True, self.now)
        self.assertIsNone(self.core.next_delivery(self.now))

    def ask_by_voice(self, words, speaker="min", **changes):
        turn = self.session.begin(self.core.actor, self.now)
        turn["solo_continuous"] = True
        turn.update(changes)
        return self.submit(words, speaker, turn=turn)

    def test_voice_grants_only_one_requested_response_and_never_auto_plays(self):
        self.frames(count=1)
        self.assertTrue(self.submit("给姐姐留言，钥匙在柜子里", "lin")["ok"])
        self.assertTrue(self.submit("给姐姐留言，快递在门口", "lin")["ok"])
        self.assertIsNone(self.core.next_delivery(self.now))
        response = self.ask_by_voice("小松，我有新留言吗")
        self.assertTrue(response["voice_only"])
        self.assertEqual(response["recipient"], "min")
        self.assertIn("柜子", response["text"])
        self.assertIn("快递", response["text"])
        token = response["delivery_id"]
        self.frames(count=1, seconds=4)
        self.assertTrue(self.core.voice_allowed("min", self.now, token))
        self.assertFalse(self.core.voice_allowed("lin", self.now, token))
        self.assertIsNone(self.core.actor)
        self.core.finish(token, True, self.now)
        self.assertFalse(self.core.voice_allowed("min", self.now, token))
        self.assertFalse(self.ask_by_voice("小松，我有新留言吗", speaker=None)["ok"])
        self.assertIsNone(self.core.next_delivery(self.now))
        self.frames("min")
        self.assertIsNone(self.core.next_delivery(self.now))
        self.assertNotIn("柜子", self.submit("小松，我有新留言吗")["text"])

    def test_voice_preview_and_memo_do_not_consume_future_reminder(self):
        self.frames(count=1)
        self.submit("十秒后提醒我拿充电器", "min")
        self.submit("笔记本放在桌子上了", "lin")
        memo = self.ask_by_voice("小松，电脑在哪")
        self.assert_public(memo)
        self.assertIn("桌子", memo["text"])
        answer = self.ask_by_voice("小松，我的安排")
        self.assertIn("充电器", answer["text"])
        self.assertEqual(answer["recipient"], "min")
        self.assertTrue(answer["voice_only"])
        self.core.finish(answer["delivery_id"], True, self.now)
        self.frames(count=1, seconds=11)
        due = self.core.next_delivery(self.now)
        self.assertIn("充电器", due["text"])
        self.assertIsNone(due["recipient"])
        self.core.finish(due["id"], True, self.now)
        self.frames("min")
        self.assertIsNone(self.core.next_delivery(self.now))

    def test_off_camera_inbox_survives_zero_one_transitions_only_for_this_turn(self):
        self.frames(count=0)
        self.assertTrue(self.submit("给姐姐留言，钥匙在柜子里", "lin")["ok"])
        self.assertIsNone(self.core.next_delivery(self.now))
        answer = self.ask_by_voice("我有新留言吗", solo_continuous=False)
        self.assertIn("柜子", answer["text"])
        self.assertTrue(answer["voice_only"])
        self.assertEqual(answer["recipient"], "min")
        token = answer["delivery_id"]
        for count in (0, 1, 0, 1, 0):
            self.frames(count=count)
            self.assertTrue(self.core.voice_allowed("min", self.now, token))
            self.assertFalse(self.core.voice_allowed("lin", self.now, token))
            self.assertIsNone(self.core.actor)
        self.core.finish(token, True, self.now)
        self.assertFalse(self.core.voice_allowed("min", self.now, token))
        self.assertFalse(self.submit("我有新留言吗")["ok"])
        self.frames("min")
        self.assertIsNone(self.core.next_delivery(self.now))
        self.assertNotIn("柜子", self.submit("我有新留言吗")["text"])

    def test_interrupted_voice_playback_cannot_be_confirmed_after_reentry(self):
        self.frames(count=1)
        self.submit("给姐姐留言，钥匙在柜子里", "lin")
        for ids, count in [([], 2), ([], -1), (["lin"], 1)]:
            with self.subTest(ids=ids, count=count):
                answer = self.ask_by_voice("我有新留言吗")
                self.assertIn("柜子", answer["text"])
                token = answer["delivery_id"]
                self.frames(*ids, count=count, seconds=0)
                self.assertFalse(self.core.voice_allowed("min", self.now, token))
                self.frames(count=1)
                self.assertFalse(self.core.voice_allowed("min", self.now, token))
                self.core.finish(token, True, self.now)
        self.frames("min")
        self.assertIn("柜子", self.core.next_delivery(self.now)["text"])

    def test_stale_frame_invalidates_voice_delivery_even_if_user_returns(self):
        self.frames(count=1)
        self.submit("给姐姐留言，快递到了", "lin")
        issued = self.ask_by_voice("我有新留言吗")["delivery_id"]
        self.now += 5
        self.assertFalse(self.core.voice_allowed("min", self.now, issued))
        self.frames(count=1)
        self.core.finish(issued, True, self.now)
        self.assertIn("快递到了", self.ask_by_voice("我有新留言吗")["text"])

    def test_speaker_query_blocks_company_camera_failure_or_identity_conflict(self):
        self.frames(count=1)
        self.submit("给姐姐留言，快递到了", "lin")
        for changes in [
            {"camera_failed": True},
            {"multiple": True},
            {"seen": "lin"},
            {"changed": True},
        ]:
            result = self.ask_by_voice("我有新留言吗", **changes)
            self.assertFalse(result["ok"])
            self.assertNotIn("快递", result["text"])
        for count in (2, -1):
            self.frames(count=count)
            self.assertFalse(self.ask_by_voice("我有新留言吗")["ok"])
        self.frames("an", seconds=0)  # 新人还未稳定，已经足以阻止读出王敏的留言
        self.assertFalse(self.ask_by_voice("我有新留言吗")["ok"])
        self.frames("min")
        self.assertIn("快递到了", self.core.next_delivery(self.now)["text"])

    def test_group_can_submit_with_voice_but_not_anonymous_or_face_only(self):
        self.frames("lin", "min")
        self.assertFalse(self.submit("给姐姐留言，外套在门口")["ok"])
        self.assertTrue(self.submit("给姐姐留言，外套在门口", "lin")["ok"])
        self.assertTrue(self.submit("明早八点提醒我吃早餐", "lin")["ok"])
        self.assertTrue(self.submit("文件放在桌子上了", "lin")["ok"])
        self.assertEqual(self.writes(), 3)
        item = self.core.next_delivery(self.now)
        self.assertTrue(item["notice"])
        self.assertNotIn("外套", item["text"])
        self.core.finish(item["id"], True, self.now)
        self.frames("min")
        self.assertIn("外套", self.core.next_delivery(self.now)["text"])

    def test_conflict_or_unknown_cannot_send_messages_or_store_items_and_notes(self):
        before = self.core.db.total_changes
        for command in ("给姐姐留言，下午回家", "笔记本放在柜子里了", "记住演示资料，已打印"):
            with self.subTest(command=command):
                self.frames("lin")
                self.assertFalse(self.submit(command, "min")["ok"])
                turn = self.session.begin("lin", self.now)
                turn["changed"] = True
                self.assertFalse(self.submit(command, "lin", turn=turn)["ok"])
                turn = self.session.begin("lin", self.now)
                self.frames("min")
                self.assertFalse(self.submit(command, "min", turn=turn)["ok"])
                self.frames(count=-1)
                self.assertFalse(self.submit(command, "lin")["ok"])
                self.frames()
                self.assertFalse(self.submit(command, "unknown")["ok"])
                self.assertFalse(self.submit(command)["ok"])
                self.assertIsNone(self.session.pending)
                self.assertEqual(self.core.db.total_changes, before)
        self.assertEqual(self.writes(), 0)
        self.assertIn("没记", self.submit("笔记本在哪")["text"])

    def test_memo_authorization_cannot_come_from_model_or_stale_face(self):
        self.frames()
        before = self.core.db.total_changes
        command = dict(
            action="remember", item="演示资料", text="已打印", verified_speaker="lin"
        )
        self.assertFalse(self.core.execute("1", "lin", command, self.now)["ok"])
        self.assertFalse(
            self.core.execute("2", "lin", command, self.now, verified_speaker="an")["ok"]
        )
        self.frames("min")
        self.assertFalse(
            self.core.execute("3", "lin", command, self.now, verified_speaker="lin")["ok"]
        )
        self.frames("lin")
        self.now += self.core.timeout + 1
        self.assertFalse(self.core.execute("4", "lin", command, self.now)["ok"])
        self.assertEqual(self.core.db.total_changes, before)

    def test_voice_cannot_obtain_authority_from_intent_or_read_via_core(self):
        self.frames()
        malicious = dict(
            action="message", recipient="姐姐", text="位置", verified_speaker="lin"
        )
        self.assertFalse(self.core.execute("1", "lin", malicious, self.now)["ok"])
        self.assertFalse(
            self.core.execute("2", "lin", malicious, self.now, verified_speaker="an")["ok"]
        )
        query = dict(action="inbox")
        self.assertFalse(
            self.core.execute("3", "lin", query, self.now, verified_speaker="lin")["ok"]
        )
        self.frames("min")
        self.assertFalse(
            self.core.execute("4", "lin", malicious, self.now, verified_speaker="lin")["ok"]
        )
        self.assertEqual(self.writes(), 0)

    def test_no_names_or_draft_on_ambiguous_voice_only_message(self):
        self.frames()
        result = self.submit("给同名留言，今晚开会", "lin")
        self.assertFalse(result["ok"])
        self.assertNotIn("王敏", result["text"])
        self.assertNotIn("小安", result["text"])
        self.assertIsNone(self.session.pending)
        self.assertEqual(self.writes(), 0)

    def test_face_only_and_matching_voice_keep_normal_clarification(self):
        self.frames("lin")
        self.assertEqual(self.submit("给同名留言，今晚开会")["clarify"], "recipient")
        reply = self.submit("王敏", "lin")
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["recipient"], "lin")
        self.frames("min")
        self.assertIn("开会", self.submit("我有新留言吗")["text"])

    def test_return_reminder_set_off_camera_fires_on_first_verified_return(self):
        self.frames(seconds=4)
        self.assertTrue(self.submit("下次出门提醒我带充电器", "lin")["ok"])
        self.assertIsNone(self.core.next_delivery(self.now))
        self.frames("min")
        self.assertIsNone(self.core.next_delivery(self.now))
        self.frames("lin")
        msg = self.core.next_delivery(self.now)
        self.assertIn("充电器", msg["text"])
        self.core.finish(msg["id"], True, self.now)
        self.assertIsNone(self.core.next_delivery(self.now))

    def test_voice_request_retries_only_commit_once(self):
        self.frames()
        turn = self.session.begin(None, self.now)
        for _ in range(2):
            reply = self.submit("笔记本放在柜子里了", "lin", turn=turn)
            self.assertTrue(reply["ok"])
        self.assertEqual(self.writes(), 1)


if __name__ == "__main__":
    unittest.main()
