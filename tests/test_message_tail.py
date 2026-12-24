"""留言漏尾字的同段复核。音频与听写用替身，交付和落库走真实会话与隔离 SQLite。"""

from unittest import TestCase
from unittest.mock import Mock

from tests import test_runtime as fakes
from xiaosong import delivery
from xiaosong.audio import AudioError
from xiaosong.touch import Touch


PREFIX = "帮我给姐姐留言，"
PARTIAL = "出门记得带"
FULL = PARTIAL + "伞"


class MessageTailTests(TestCase):
    def setUp(self):
        self.h = h = fakes.RuntimeTests()
        h.setUp()
        self.addCleanup(h.doCleanups)
        self.d = h.device
        self.pcm = b"one-command-only"
        h.audio.wait_command.return_value = self.pcm

    def messages(self):
        return [tuple(row) for row in self.h.core.db.execute(
            "SELECT sender, recipient, body FROM messages ORDER BY id"
        )]

    def submit(self, local, *, touch=False, online=True):
        h = self.h
        if touch:
            self.d.audio.capture = Mock(return_value=self.pcm)
            self.d.menu = ui = Touch(self.d)
            ui.gate("send", h.now)
            self.assertEqual(ui.page, "send")
            index = next(
                i for i, (_, name) in enumerate(ui.rows)
                if h.core._resolve("lin", name) == ["min"]
            )
            ui.select_row(str(index), h.now)
            self.assertEqual(self.d.queued_plan.owner, "lin")
        h.client.realtime = online
        if isinstance(local, Exception):
            h.audio.transcribe.side_effect = local
        else:
            h.audio.transcribe.return_value = local
        h.begin_audio(PARTIAL if touch else PREFIX + PARTIAL)
        h.resolve()
        self.assertEqual(self.d.mode, "play")
        if online:
            h.client.transcribe.assert_called_once_with(self.pcm)
        else:
            h.client.transcribe.assert_not_called()
        h.audio.transcribe.assert_called_once_with(self.pcm)
        if touch:
            h.audio.capture.assert_called_once()
            h.audio.wait_command.assert_not_called()
        else:
            h.audio.wait_command.assert_called_once()
        return self.d.active

    def assert_rejected(self, local, **options):
        answer = self.submit(local, **options)
        self.assertFalse(answer["ok"])
        self.h.client.extract.assert_not_called()
        self.assertEqual(self.messages(), [])
        self.assertEqual(self.h.count_saved(), 0)

    def test_fragment_and_valid_object_before_verb(self):
        for body in (PARTIAL, PARTIAL + "……", "别忘了带上。", "出门记得 带，"):
            self.assertTrue(delivery.unfinished_message(body), body)
        for body in (FULL, "钥匙我来带", "雨伞不用带", "包我自己拿。"):
            self.assertFalse(delivery.unfinished_message(body), body)

    def test_local_confirmation_completes_the_original_cloud_sentence_once(self):
        self.assertTrue(self.submit(PREFIX + FULL)["ok"])
        self.assertEqual(self.messages(), [("lin", "min", FULL)])
        self.assertEqual(self.h.count_saved(), 1)

    def test_punctuation_difference_is_not_a_content_change(self):
        self.assertTrue(self.submit("帮我给姐姐留言：出门记得带伞。")["ok"])
        self.assertEqual(self.messages(), [("lin", "min", FULL)])

    def test_changed_recipient_is_never_accepted(self):
        self.assert_rejected("帮我给小安留言，出门记得带伞")

    def test_changed_body_or_negation_is_never_accepted(self):
        self.assert_rejected(PREFIX + "出门不用带伞")

    def test_partial_confirmation_is_not_an_answer(self):
        self.assert_rejected(PREFIX + PARTIAL + "上")

    def test_no_new_text_is_not_an_answer(self):
        self.assert_rejected(PREFIX + PARTIAL + "。")

    def test_local_audio_failure_cannot_save_a_fragment(self):
        self.assert_rejected(AudioError("模拟听写失败"))

    def test_empty_local_result_cannot_save_a_fragment(self):
        self.assert_rejected("")

    def test_offline_fragment_is_not_transcribed_twice(self):
        self.assert_rejected(PREFIX + PARTIAL, online=False)

    def test_touch_confirmation_keeps_the_selected_recipient(self):
        self.assertTrue(self.submit(FULL, touch=True)["ok"])
        self.assertEqual(self.messages(), [("lin", "min", FULL)])

    def test_touch_rejects_conflicting_body(self):
        self.assert_rejected("出门不用带伞", touch=True)

    def test_core_rejects_direct_fragment_even_if_parser_is_bypassed(self):
        answer = self.h.core.execute(
            "short", "lin", dict(action="message", recipient="姐姐", text=PARTIAL), self.h.now
        )
        self.assertFalse(answer["ok"])
        self.assertEqual(answer["text"], delivery.INCOMPLETE)
        self.assertTrue(answer["local_only"])
        self.assertEqual(self.messages(), [])
        self.assertEqual(self.h.count_saved(), 0)

    def test_complete_messages_ending_in_dai_still_save_without_recheck(self):
        for body in ("钥匙我来带", "雨伞不用带"):
            with self.subTest(body=body):
                turn = self.d.dialog.begin("lin", self.h.now)
                self.h.client.transcribe.return_value = PREFIX + body
                intent = self.d.parse_pcm(turn, self.pcm)
                answer = self.d.dialog.submit_verified(
                    turn, intent, self.h.now, speaker=None, count=1
                )
                self.assertTrue(answer["ok"])
        self.h.audio.transcribe.assert_not_called()
        self.assertEqual(self.messages(), [("lin", "min", "钥匙我来带"), ("lin", "min", "雨伞不用带")])
