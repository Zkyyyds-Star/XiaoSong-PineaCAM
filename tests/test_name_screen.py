"""从触屏到本地听写、现场身份复核及落盘，所有身份和音频均为模拟输入。"""

import unittest
from unittest.mock import Mock, patch
from pathlib import Path
from tests import test_touch
from xiaosong import local_voice, member_names, runtime
from xiaosong.settings import load_active


from tests.voice_assets import requires_voice_assets


class NameScreen(unittest.TestCase):
    def setUp(self):
        self.c = c = test_touch.Center()
        c.setUp()
        self.addCleanup(c.doCleanups)
        self.d, self.h, self.ui, self.core = c.d, c.h, c.ui, c.core
        self.tap = c.tap
        self.base = self.h.cfg
        self.folder = Path(self.base["data_dir"])

    def speak(self, text):
        self.h.audio.transcribe.return_value = text
        self.c.speak("不应上云", expect_play=False)
        self.h.client.transcribe.assert_not_called()
        self.h.client.extract.assert_not_called()

    def add(self, text="她叫王晓雨"):
        self.tap("more", "members", "3")
        self.assertEqual(self.d.queued_plan.kind, "member_name")
        self.speak(text)

    def unchanged(self):
        self.assertIsNone(self.d.control)
        self.assertFalse(list(self.folder.glob("member-names-*.json")))
        self.assertIsNone(self.ui.name_draft)

    def test_new_requires_confirmation_then_reloads_in_current_scene_only(self):
        self.add()
        self.assertEqual(self.ui.page, "name_confirm")
        self.assertEqual(dict(self.ui.items)["name_label"], "王晓雨")
        self.assertIsNone(self.d.control)
        self.assertFalse(list(self.folder.glob("member-names-*.json")))
        self.tap("save_name")
        action, cfg, created = self.d.control
        self.assertEqual(action, "names")
        self.assertTrue(created)
        self.assertEqual(cfg["members"][-1]["name"], "王晓雨")
        with patch.dict("os.environ", XIAOSONG_DATA_DIR=str(self.folder)):
            self.assertEqual(load_active()["members"], cfg["members"])
        self.assertEqual(member_names.apply_saved(self.base)["members"], cfg["members"])
        self.assertNotIn(cfg["members"][-1]["id"], self.core.enrolled)

    def test_rename_retry_and_keep_stable_id(self):
        self.tap("more", "members", "0", "rename")
        self.speak("我叫小卢")
        self.tap("redo_name")
        self.speak("我叫小陆")
        self.tap("save_name")
        _, changed, created = self.d.control
        self.assertFalse(created)
        self.assertEqual(changed["members"][0]["id"], "lin")
        self.assertEqual(changed["members"][0]["name"], "小陆")
        self.assertEqual(changed["relations"], self.base["relations"])

    def test_only_speaker_can_confirm_without_face(self):
        self.h.frames(count=0)
        self.d.voices = True
        self.d.command_speaker = Mock(return_value="lin")
        self.tap("more", "members")
        self.c.speak("ignored", expect_play=False)
        self.tap("0", "rename")
        self.speak("我的名字叫张晓云")
        self.assertEqual(self.d.command_speaker.call_count, 2)
        self.tap("save_name")
        self.assertEqual(self.d.control[1]["members"][0]["name"], "张晓云")

    def test_conflicting_voice_is_not_an_authorization(self):
        self.d.voices = True
        self.d.command_speaker = Mock(return_value="min")
        self.add()
        self.unchanged()

    def start_short_name(self, last_voice):
        self.h.frames(count=0)
        self.d.voices = True
        self.d.command_speaker = Mock(side_effect=["lin", None, last_voice])
        self.tap("more", "members")
        self.c.speak("ignored", expect_play=False)
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "idle")
        self.tap("3")
        self.speak("小明")
        self.assertEqual(self.d.queued_plan.kind, "verify")
        self.assertNotIn("小明", repr(self.d.queued_plan))
        self.assertIsNone(self.ui.name_draft)
        self.c.speak("ignored", expect_play=False)
        self.h.audio.transcribe.assert_called_once()
        self.h.client.transcribe.assert_not_called()

    def test_short_nickname_gets_a_separate_voice_check(self):
        self.start_short_name("lin")
        self.assertEqual(self.ui.page, "name_confirm")
        self.tap("save_name")
        self.assertEqual(self.d.control[1]["members"][-1]["name"], "小明")

    def test_other_speaker_cannot_confirm_a_short_name(self):
        self.start_short_name("min")
        self.unchanged()

    def test_unrecognized_speaker_cannot_confirm_a_short_name(self):
        self.start_short_name(None)
        self.unchanged()

    def test_cancel_resets_draft(self):
        self.add("Alexandra")
        self.tap("back")
        self.unchanged()

    def test_face_changed_before_click(self):
        self.add()
        self.h.frames("an")
        self.ui.activate("save_name", self.h.now)
        self.unchanged()

    def test_voice_timeout_before_click(self):
        self.d.voices = True
        self.d.command_speaker = Mock(return_value="lin")
        self.h.frames(count=0)
        self.tap("more", "members")
        self.c.speak("ignored", expect_play=False)
        self.tap("3")
        self.speak("她叫小雪")
        self.assertEqual(self.ui.page, "name_confirm")
        self.h.now += 20
        self.h.frames(count=0)
        self.ui.activate("save_name", self.h.now)
        self.unchanged()

    def test_duplicate_not_added(self):
        self.add("她叫姐姐")
        self.assertIn("称呼", self.d.notice)
        self.unchanged()

    def test_waiting_member_gets_local_ack_and_cannot_be_renamed(self):
        self.core.enrolled = frozenset({"lin"})
        self.h.client.replies = self.d.guided = True
        self.d.acknowledgement = Mock()
        self.h.audio.play_wav = Mock(return_value=True)
        self.tap("mail", "send")
        self.assertIn("待录", self.ui.items[0][1])
        self.tap("0")
        result = self.c.speak("出门记得带伞")
        self.assertEqual(result["_local_clip"], "waiting_enrollment")
        self.assertTrue(result["local_only"])
        self.assertNotIn("reply", result)
        self.d.acknowledgement.assert_not_called()
        self.h.resolve()
        self.h.frames("lin")
        self.tap("more", "members", "1", "rename")
        self.assertIn("待收留言", self.d.notice)
        self.unchanged()

    def test_empty_preset_rename_does_not_enroll_it(self):
        self.core.enrolled = frozenset({"lin"})
        self.tap("more", "members", "1", "rename")
        self.speak("她叫吴小霜")
        self.tap("save_name")
        self.assertEqual(self.d.control[1]["members"][1]["name"], "吴小霜")
        self.assertNotIn("min", self.core.enrolled)

    def test_runtime_reloads_aliases_on_confirm(self):
        self.add()
        self.tap("save_name")
        with patch.object(runtime, "_run_once", side_effect=[self.d.control, ("exit",)]) as once:
            runtime.run(self.base)
        self.assertEqual(once.call_args.args[0]["members"][-1]["name"], "王晓雨")

    @requires_voice_assets
    def test_local_voice_prompts_available(self):
        for key in ("member_name", "waiting_enrollment"):
            self.assertGreater(len(local_voice.word(key)), 44100)
