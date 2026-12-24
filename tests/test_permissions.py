"""真实运行循环与临时数据库。以模拟画面和当轮声纹结果验证公开与定向操作。"""

from unittest import TestCase
from unittest.mock import patch

from tests import test_runtime as fakes


class PermissionTests(TestCase):
    def setUp(self):
        self.h = fakes.RuntimeTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.d = self.h.device
        self.d.voices = False  # 用本轮已核验的编号代替模型，无需采集声音。
        self.core = self.h.core

    def public_result(self):
        self.h.resolve()
        answer = self.d.active
        self.assertTrue(answer["ok"], answer)
        for field in ("recipient", "voice_only", "delivery_id"):
            self.assertNotIn(field, answer)
        return answer

    def post(self):
        saved = self.core.execute(
            "send",
            "lin",
            dict(action="message", recipient="姐姐", text="晚饭在锅里"),
            self.h.now,
        )
        self.assertTrue(saved["ok"])
        self.h.frames(count=0)
        self.assertIsNone(self.core.next_delivery(self.h.now))

    def ask_off_camera(self):
        self.h.begin_audio("小松，我有新留言吗")
        self.d.turn["speaker"] = "min"
        self.assertFalse(self.d.turn["solo_continuous"])

    def test_visitors_cannot_record_items_notes_or_messages(self):
        self.h.frames(count=0)
        before = self.core.db.total_changes
        for record in (
            "笔记本放在柜子里了",
            "记住演示资料，已经打印好了",
            "给王敏留言，晚饭在锅里",
        ):
            with self.subTest(record=record):
                self.h.begin_audio(record)
                self.h.frames(count=2)
                self.h.resolve()
                self.assertFalse(self.d.active["ok"])
                self.assertIsNone(self.d.dialog.pending)
                self.assertEqual(self.core.db.total_changes, before)
                self.h.resolve()
                self.h.frames(count=0)
        self.assertEqual(self.h.count_saved(), 0)

    def test_members_record_by_voice_and_visitors_query_across_camera_changes(self):
        self.h.frames(count=0)
        self.d.voices = True
        for record, question, body in [
            ("笔记本放在柜子里了", "电脑在哪", "柜子"),
            ("记住演示资料，已经打印好了", "演示资料印好了吗", "打印"),
        ]:
            self.h.begin_audio(record)
            with patch("xiaosong.runtime.identify", return_value="lin") as identify:
                self.public_result()
                identify.assert_called_once()
            self.assertIsNone(self.core.actor)
            self.h.resolve()
            self.h.frames(count=1)
            self.h.begin_audio(question)
            self.h.frames(count=0)
            with patch("xiaosong.runtime.identify") as identify:
                self.assertIn(body, self.public_result()["text"])
                identify.assert_not_called()
            self.h.frames("an")
            self.assertFalse(self.d.stop.is_set())
            self.h.resolve()
            self.h.frames(count=0)
        self.assertEqual(self.h.count_saved(), 2)
        authors = [row[0] for row in self.core.db.execute("SELECT author FROM memos")]
        self.assertEqual(authors, ["lin", "lin"])
        self.assertIsNone(self.core.actor)

    def test_face_only_member_can_write_without_binding_private_playback(self):
        self.h.begin_audio("钥匙放在抽屉里了")
        self.public_result()
        self.assertEqual(self.core.db.execute("SELECT author FROM memos").fetchone()[0], "lin")
        self.h.frames(count=0)
        self.assertFalse(self.d.stop.is_set())
        self.h.resolve()
        self.h.frames(count=0)
        self.h.begin_audio("钥匙放在鞋柜里了")
        before = self.core.db.total_changes
        self.h.resolve()
        self.assertFalse(self.d.active["ok"])
        self.assertEqual(self.core.db.total_changes, before)
        self.h.resolve()
        self.h.frames(count=0)
        self.h.begin_audio("钥匙在哪里")
        self.assertIn("抽屉", self.public_result()["text"])

    def test_write_during_member_change_does_not_attribute_it_to_either(self):
        before = self.core.db.total_changes
        self.h.begin_audio("钥匙放在抽屉里了")
        self.h.frames("min")
        self.assertTrue(self.d.turn["changed"])
        self.h.resolve()
        answer = self.d.active
        self.assertFalse(answer["ok"])
        self.assertNotIn("小林", str(answer))
        self.assertNotIn("王敏", str(answer))
        self.assertEqual(self.core.db.total_changes, before)
        self.assertEqual(self.h.count_saved(), 0)

    def test_anonymous_personal_and_group_timers_ring_without_a_face(self):
        self.h.frames(count=0)
        self.d.voices = True
        for addressee in ("我", "大家"):
            self.h.begin_audio(f"十秒后提醒{addressee}开会")
            with patch("xiaosong.runtime.identify") as identify:
                self.public_result()
                identify.assert_not_called()
            self.assertEqual(self.core.next_timer()[1], self.h.now + 10)
            self.h.resolve()
            self.h.frames(count=0, n=20)
            self.d.schedule(self.h.now)
            self.assertIn("开会", self.d.active["text"])
            self.assertIsNone(self.d.active["recipient"])
            self.assertNotIn("小林", self.d.active["text"])
            self.h.resolve()
            self.assertIsNone(self.core.next_timer())
            self.h.frames(count=0)
        self.assertEqual(self.h.count_saved(), 2)
        for row in self.core.db.execute("SELECT creator, recipient FROM reminders"):
            self.assertNotIn(row[0], self.core.names)
            self.assertNotIn(row[1], self.core.names)

    def test_voice_inbox_allows_empty_frame_then_one_then_empty(self):
        self.post()
        self.ask_off_camera()
        self.h.frames(count=1)
        self.h.frames(count=0)
        self.h.resolve()
        self.assertEqual(self.d.active["recipient"], "min")
        self.assertTrue(self.d.active["voice_only"])
        self.assertIn("晚饭", self.d.active["text"])
        for count in (1, 0):
            self.h.frames(count=count)
            self.assertTrue(self.d.allowed(self.d.active))
            self.assertFalse(self.d.stop.is_set())
        self.h.resolve()
        self.assertIsNotNone(
            self.core.db.execute("SELECT completed FROM messages").fetchone()[0]
        )
        self.assertIsNone(self.core.actor)
        self.h.frames(count=0)
        self.h.begin_audio("小松，我有新留言吗")
        self.h.resolve()
        self.assertFalse(self.d.active["ok"])
        self.assertNotIn("晚饭", str(self.d.active))

    def test_voice_inbox_disallows_transient_company_conflict_and_camera_failure(self):
        self.post()
        for kind in ("company", "conflict", "camera_error", "expired"):
            with self.subTest(kind=kind):
                self.ask_off_camera()
                if kind == "company":
                    self.h.frames(count=2, n=1)
                elif kind == "conflict":
                    self.h.frames("an", n=1)
                elif kind == "camera_error":
                    self.h.frames(count=-1, n=1)
                else:
                    self.h.now += self.d.frame_limit + 1
                self.h.frames(count=0)
                self.h.resolve()
                self.assertFalse(self.d.active["ok"])
                self.assertNotIn("晚饭", str(self.d.active))
                self.assertNotIn("delivery_id", self.d.active)
                self.h.resolve()
                self.h.frames(count=0)
        self.h.frames("min")
        self.assertIn("晚饭", self.core.next_delivery(self.h.now)["text"])

    def test_shared_query_never_consumes_pending_private_message(self):
        self.post()
        saved = self.core.execute(
            "memo",
            "lin",
            dict(action="remember", item="钥匙", text="在鞋柜"),
            self.h.now,
            verified_speaker="lin",
        )
        self.assertTrue(saved["ok"])
        self.h.begin_audio("钥匙在哪里")
        answer = self.public_result()
        self.assertIn("鞋柜", answer["text"])
        self.assertNotIn("晚饭", str(answer))
        self.h.resolve()
        self.h.frames("min")
        self.assertIn("晚饭", self.core.next_delivery(self.h.now)["text"])
