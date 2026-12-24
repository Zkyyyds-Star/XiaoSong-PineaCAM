"""识别到收件人时优先提示未读，仍执行原指令。使用模拟音频和隔离留言库。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from tests import test_runtime as fakes


class WakeInboxTests(TestCase):
    def setUp(self):
        self.h = fakes.RuntimeTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.d = self.h.device
        self.d.guided = True
        self.d.voices = False
        self.d.say = Mock(return_value=True)

    def seed(self, **intent):
        saved = self.h.core.execute(intent["action"], "lin", intent, self.h.now)
        self.assertTrue(saved["ok"], saved["text"])

    def post(self):
        self.seed(action="message", recipient="姐姐", text="晚饭在锅里")

    def prompts(self):
        return [call.args[0] for call in self.d.say.call_args_list]

    def check_unread(self):
        self.h.frames("min")
        item = self.h.core.next_delivery(self.h.now)
        self.assertIsNotNone(item)
        self.assertEqual(item["recipient"], "min")
        self.assertIn("晚饭在锅里", item["text"])
        return item

    def test_face_notifies_before_invitation_but_only_body_marks_read(self):
        self.post()
        self.h.frames("min")
        stop = Event()
        # 实机回调也在声音线程执行，不能从这里读取主线程的 SQLite。
        with ThreadPoolExecutor(1) as audio:
            audio.submit(self.d.on_wake, stop).result(timeout=3)
        self.assertEqual(self.prompts(), [0, 4])
        notice, invitation = self.d.say.call_args_list
        self.assertIs(notice.args[1], stop)
        self.assertNotIn("晚饭", str(notice))
        self.assertNotIn("王敏", str(notice))
        name = invitation.args[2] if len(invitation.args) > 2 else invitation.kwargs.get("name")
        self.assertEqual(name, "王敏")
        item = self.check_unread()
        self.h.core.finish(item["id"], True, self.h.now)
        self.h.now += 120  # 排除短时间防重复提示的影响。
        self.h.frames("min")
        self.d.say.reset_mock()
        self.d.on_wake(Event())
        self.assertEqual(self.prompts(), [4])

    def test_keyword_voice_is_notice_only_then_command_is_independent(self):
        self.post()
        self.h.frames(count=0)
        self.d.voices = True
        verify = Mock(return_value="min")
        self.d.on_wake(Event(), verify)
        verify.assert_called_once_with(self.d.cfg)
        self.assertEqual(self.prompts(), [0, 4])
        self.assertIsNone(self.d.say.call_args.args[2])
        self.d.awake.clear()
        self.h.begin_audio("我有留言吗")
        with patch("xiaosong.runtime.identify", return_value=None) as full:
            self.h.resolve()
            full.assert_called_once()
        self.assertNotIn("晚饭", str(self.d.active))
        self.assertEqual(self.prompts().count(0), 1)
        self.check_unread()

    def test_repeat_explicit_wake_ignores_auto_cooldown(self):
        self.post()
        self.h.frames("min")
        for _ in range(2):
            self.d.on_wake(Event())
        self.assertEqual(self.prompts(), [0, 4, 0, 4])
        self.check_unread()

    def test_multiple_unread_generic_and_future_hidden(self):
        self.post()
        self.h.core.execute(
            "second",
            "lin",
            dict(action="message", recipient="姐姐", text="明天开会"),
            self.h.now,
        )
        self.h.frames("min")
        self.d.on_wake(Event())
        self.assertEqual(self.prompts(), [28, 4])
        from xiaosong.cloud import GENERIC

        self.assertIn("多条", GENERIC[28])
        self.assertEqual(
            self.h.core.db.execute(
                "SELECT count(*) FROM messages WHERE completed IS NULL"
            ).fetchone()[0],
            2,
        )

    def test_short_wake_voice_falls_back_to_command_before_ack(self):
        self.post()
        self.h.frames(count=0)
        self.d.voices = True
        self.d.on_wake(Event(), Mock(return_value=None))
        self.d.awake.clear()
        self.h.begin_audio("我有留言吗")
        with patch("xiaosong.runtime.identify", return_value="min") as full:
            self.h.resolve()
            full.assert_called_once()
        self.assertEqual(self.prompts(), [4, 0, 6])
        self.assertTrue(self.d.active["voice_only"])
        self.assertIn("晚饭", self.d.active["text"])
        self.assertEqual(
            self.h.core.db.execute(
                "SELECT count(*) FROM messages WHERE completed IS NULL"
            ).fetchone()[0],
            1,
        )

    def test_keyword_verification_failure_keeps_command_available(self):
        self.post()
        self.h.frames(count=0)
        self.d.on_wake(Event(), Mock(side_effect=TimeoutError()))
        self.assertEqual(self.prompts(), [4])
        self.check_unread()

    def test_user_change_during_short_voice_rejects_notice(self):
        self.post()
        self.h.frames(count=0)

        def swapped(cfg):
            self.h.frames("lin", n=1)
            return "min"

        self.d.on_wake(Event(), swapped)
        self.assertEqual(self.prompts(), [4])

    def test_expiring_while_verifying_rechecks_time(self):
        self.seed(action="family", text="到点吃饭", expiry=self.h.now + 2)
        self.h.frames(count=0)

        def late(cfg):
            self.h.now += 0.8
            return "min"

        self.d.on_wake(Event(), late)
        self.assertEqual(self.prompts(), [4])

    def test_silent_after_wake_does_not_pester_or_transcribe(self):
        self.post()
        self.h.frames(count=0)
        self.d.on_wake(Event(), Mock(return_value="min"))
        self.h.audio.wait_command.return_value = None
        self.d.schedule(self.h.now)
        self.h.audio.listening.set()
        self.d.advance(self.h.now)
        self.h.audio.listening.clear()
        self.h.resolve()
        self.assertEqual(self.d.mode, "idle")
        self.assertEqual(self.prompts(), [0, 4])
        self.h.client.transcribe.assert_not_called()
        self.check_unread()

    def test_detected_noise_after_notice_never_leaves_board(self):
        self.post()
        self.h.frames(count=0)
        self.d.on_wake(Event(), Mock(return_value="min"))
        self.h.begin_audio("背景噪声")
        with patch("xiaosong.runtime.followup_speech", return_value=False):
            self.h.resolve()
        self.assertEqual(self.d.mode, "idle")
        self.assertEqual(self.prompts(), [0, 4])
        self.h.client.transcribe.assert_not_called()
        self.check_unread()

    def test_scheduled_family_notice_uses_availability_and_keeps_unread(self):
        self.seed(action="family", text="别忘了带伞", available=self.h.now + 3)
        self.h.frames("min")
        self.d.on_wake(Event())
        self.assertEqual(self.prompts(), [4])
        self.h.frames("min", n=4)
        self.d.on_wake(Event())
        self.assertEqual(self.prompts(), [4, 0, 4])
        self.assertIn("带伞", self.h.core.next_delivery(self.h.now)["text"])

    def test_empty_mailbox(self):
        self.h.frames("min")
        self.d.on_wake(Event())
        self.assertEqual(self.prompts(), [4])

    def test_expired_family_message(self):
        self.seed(action="family", text="今晚吃饭", expiry=self.h.now + 3)
        self.h.frames("min", n=7)
        self.d.on_wake(Event())
        self.assertEqual(self.prompts(), [4])
        self.assertIsNone(self.h.core.next_delivery(self.h.now))

    def test_stale_face_company_and_other_member_do_not_get_notice(self):
        self.post()
        self.h.frames("min")
        self.h.now += self.d.frame_limit + 0.1
        self.d.on_wake(Event())
        self.assertEqual(self.prompts(), [4])
        for people, count in [(("min",), 2), (("an",), 1), ((), 1), ((), 0), ((), -1)]:
            with self.subTest(people=people, count=count):
                self.h.frames(*people, count=count)
                self.d.say.reset_mock()
                self.d.on_wake(Event())
                self.assertEqual(self.prompts(), [4])
        self.check_unread()

    def test_cancelled_wake_leaves_message_unread(self):
        self.post()
        self.h.frames("min")
        stop = Event()
        stop.set()
        self.d.on_wake(stop)
        self.assertNotIn(0, self.prompts())
        self.check_unread()

    def test_voice_notice_precedes_ack_and_keeps_public_question(self):
        self.post()
        self.seed(action="remember", item="笔记本", text="在书房")
        self.h.frames(count=0)
        self.d.voices = True
        with patch("xiaosong.runtime.identify", return_value="min") as identify:
            self.h.begin_audio("笔记本放在哪里")
            self.h.resolve()
            identify.assert_called_once()
        self.assertEqual(self.prompts()[:2], [0, 6])
        self.assertEqual(self.prompts().count(0), 1)
        self.h.resolve()
        self.h.audio.speak.assert_called_once()
        line = self.h.audio.speak.call_args.args[0]
        self.assertIn("书房", line)
        self.assertNotIn("晚饭", line)
        self.assertIsNone(self.h.core.actor)
        self.check_unread()

    def test_conflicting_face_cannot_trigger_voice_notice(self):
        self.post()
        self.d.voices = True
        self.h.frames("an")
        with patch("xiaosong.runtime.identify", return_value="min"):
            self.h.begin_audio("笔记本放在哪里")
            self.h.resolve()
        self.assertNotIn(0, self.prompts())
        self.check_unread()

    def test_unrecognized_voice_cannot_trigger_notice(self):
        self.post()
        self.d.voices = True
        self.h.frames(count=0)
        with patch("xiaosong.runtime.identify", return_value=None):
            self.h.begin_audio("笔记本放在哪里")
            self.h.resolve()
        self.assertNotIn(0, self.prompts())
        self.check_unread()
