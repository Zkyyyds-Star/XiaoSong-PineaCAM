"""仅用人工向量、模拟触屏和临时目录验证本人补录。"""

import json
import sqlite3
from unittest import TestCase
from unittest.mock import patch

from tests import test_vision as fakes
from xiaosong import menu
from xiaosong.core import Core
from xiaosong.vision import MAX_FACE_SAMPLES, Vision, _unit


OLD = (1.0, 0.0)
NEW = _unit((4, 1))
OTHER = (0.0, 1.0)
RELEASE = (0, 0, False)
CONFIRM = (210, 421, True)
CANCEL = (540, 42, True)


class FaceSupplementTests(TestCase):
    def setUp(self):
        self.h = fakes.VisionTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.v = self.h.v
        self.touch = self.h.maix.touchscreen.TouchScreen.return_value
        for change in (patch.object(Vision, "_guide"), patch("xiaosong.vision.time.sleep")):
            change.start()
            self.addCleanup(change.stop)
        self.path = self.v._path("a")
        self.v.templates.clear()
        with patch.object(self.v, "_confirm", return_value=True), patch.object(
            self.v, "_sample", return_value=[OLD] * 3
        ):
            self.assertTrue(self.v.enroll("a"))
        self.old = self.path.read_bytes()
        self.touch.read.side_effect = [RELEASE, CONFIRM, RELEASE]

    def capture(self, *frames):
        return patch.object(
            self.v, "_capture",
            side_effect=[([v], 1, i / 2) if v else ([], 2, i / 2) for i, v in enumerate(frames)],
        )

    def assert_unchanged(self):
        self.assertEqual(self.path.read_bytes(), self.old)
        self.assertEqual(self.v.templates["a"], [OLD] * 3)

    def test_held_press_drag_and_cancel_never_capture(self):
        self.touch.read.side_effect = [
            CONFIRM, RELEASE, CONFIRM, (70, 80, True), CONFIRM, RELEASE, CANCEL
        ]
        with patch.object(self.v, "_capture") as capture:
            self.assertFalse(self.v.enroll("a", supplement=True))
        capture.assert_not_called()
        self.touch.close.assert_called_once()
        self.assertIn("确认补录", self.h.screen)
        self.assertIn("保留原样本，再补录一组", self.h.screen)
        self.assert_unchanged()

    def test_append_three_keeps_original_and_reloads(self):
        with self.capture(NEW, NEW, NEW):
            self.assertTrue(self.v.enroll("a", supplement=True))
        self.h.cam.clear_buff.assert_called_once()
        stored = json.loads(self.path.read_bytes())
        self.assertEqual(set(stored), {"version", "samples"})
        self.assertEqual(stored["samples"][:3], json.loads(self.old)["samples"])
        self.assertEqual(stored["samples"][3:], [list(NEW)] * 3)
        reopened = self.h.open()
        self.assertEqual(len(reopened.templates["a"]), 6)
        self.assertEqual(reopened._identify(OLD), "a")
        self.assertEqual(reopened._identify(NEW), "a")
        self.assertEqual(self.h.open(scene="office").templates, {})

    def test_unknown_multiple_or_ambiguous_frame_restarts_group(self):
        self.v.templates["b"] = [OTHER] * 3
        ambiguous = _unit((0.72, 0.694))
        with self.capture(OLD, None, OLD, (-1, 0), OLD, ambiguous, NEW, NEW, NEW) as capture:
            self.assertTrue(self.v.enroll("a", supplement=True))
        self.assertEqual(capture.call_count, 9)
        self.assertEqual(self.v.templates["a"][3:], [NEW] * 3)

    def test_known_other_member_aborts_whole_group(self):
        self.v.templates["b"] = [OTHER] * 3
        with self.capture(NEW, NEW, OTHER), self.assertRaisesRegex(ValueError, "其他成员"):
            self.v.enroll("a", supplement=True)
        self.assert_unchanged()

    def test_switching_between_extreme_poses_restarts_group(self):
        left, right = _unit((4, 3)), _unit((4, -3))
        with self.capture(OLD, left, right, right, right) as capture:
            self.assertTrue(self.v.enroll("a", supplement=True))
        self.assertEqual(capture.call_count, 5)
        self.assertEqual(self.v.templates["a"][3:], [right] * 3)

    def test_no_first_enrollment_or_terminal_bypass(self):
        self.assertFalse(self.v.can_supplement("b"))
        for member, terminal in (("b", False), ("a", True)):
            with self.assertRaises(ValueError):
                self.v.enroll(member, terminal=terminal, supplement=True)
        self.touch.read.assert_not_called()
        self.assert_unchanged()

    def test_full_template_cannot_rotate_but_explicit_replacement_still_works(self):
        while self.v.can_supplement("a"):
            self.touch.read.side_effect = [RELEASE, CONFIRM, RELEASE]
            with self.capture(NEW, NEW, NEW):
                self.assertTrue(self.v.enroll("a", supplement=True))
            self.assertLessEqual(len(self.v.templates["a"]), MAX_FACE_SAMPLES)
        self.assertEqual(len(self.v.templates["a"]), MAX_FACE_SAMPLES)
        original = self.path.read_bytes()
        with self.assertRaises(ValueError):
            self.v.enroll("a", supplement=True)
        self.assertEqual(self.path.read_bytes(), original)
        self.touch.read.side_effect = [CONFIRM]
        with self.capture(OTHER, OTHER, OTHER):
            self.assertTrue(self.v.enroll("a"))
        self.assertEqual(self.v.templates["a"], [OTHER] * 3)

    def test_changed_file_is_not_overwritten(self):
        changed = json.dumps({"version": self.v.version, "samples": [OTHER] * 3}).encode()
        self.path.write_bytes(changed)
        with self.capture(NEW, NEW, NEW), self.assertRaisesRegex(ValueError, "原样本"):
            self.v.enroll("a", supplement=True)
        self.assertEqual(self.path.read_bytes(), changed)

    def test_storage_failure_rolls_back_template_and_memory(self):
        with (
            self.capture(NEW, NEW, NEW),
            patch.object(Core, "set_template", side_effect=sqlite3.OperationalError()),
            self.assertRaises(sqlite3.OperationalError),
        ):
            self.v.enroll("a", supplement=True)
        self.assert_unchanged()

    def test_menu_uses_supplement_only_for_explicit_action(self):
        with patch.object(menu, "Vision") as ctor:
            vision = ctor.return_value
            vision.templates = {"a": [OLD] * 3}
            self.assertIn("补录完成", menu.enroll(self.h.cfg, "supplement", "a"))
            vision.enroll.assert_called_once_with("a", supplement=True)
            vision.close.assert_called_once()
            vision.enroll.reset_mock()
            self.assertIn("先录入", menu.enroll(self.h.cfg, "supplement", "b"))
            menu.enroll(self.h.cfg, "unexpected", "a")
            vision.enroll.assert_not_called()
            menu.enroll(self.h.cfg, "face", "a")
            vision.enroll.assert_called_once_with("a")
