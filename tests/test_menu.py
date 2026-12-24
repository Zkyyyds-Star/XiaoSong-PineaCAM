"""触屏入口测试。使用虚构点击与临时目录，绝不打开真实设备。"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from xiaosong import menu


def tap(x, y):
    return [(x, y, True), (x, y, False)]


class MenuTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.maix, self.runtime = Mock(), Mock()
        self.speaker = Mock()
        self.speaker.voice_path.side_effect = lambda cfg, key: (
            Path(cfg["data_dir"]) / f"{cfg['scene']}_{key}.voice"
        )
        self.maix.app.need_exit.return_value = False
        self.disp = self.maix.display.Display.return_value
        self.touch = self.maix.touchscreen.TouchScreen.return_value
        self.disp.width.return_value, self.disp.height.return_value = 640, 480
        self.disp.show.return_value = self.maix.image.load_font.return_value = 0
        self.maix.image.fonts.return_value = []
        self.runtime.run.return_value = 12
        for change in (
            patch.dict(os.environ, {"XIAOSONG_DATA_DIR": temp.name}),
            patch.dict(
                sys.modules,
                {
                    "maix": self.maix,
                    "xiaosong.runtime": self.runtime,
                    "xiaosong.speaker": self.speaker,
                },
            ),
            patch("xiaosong.menu.time.sleep"),
            patch("xiaosong.menu.Vision"),
        ):
            change.start()
            self.addCleanup(change.stop)
        self.vision = menu.Vision.return_value

    def test_scene_switch_back_and_exit_never_open_sensors(self):
        self.touch.read.side_effect = tap(404, 173) + tap(80, 286) + tap(63, 414) + tap(550, 43)
        self.assertEqual(menu.main(), 0)
        menu.Vision.assert_not_called()
        self.runtime.run.assert_not_called()
        self.disp.close.assert_called_once()
        self.touch.close.assert_called_once()

    def test_first_start_opens_list_and_allows_public_mode(self):
        self.touch.read.side_effect = tap(278, 420) + tap(480, 412)
        self.assertEqual(menu.main(), 12)
        self.assertEqual(self.disp.show.call_count, 2)
        self.assertEqual(self.runtime.run.call_args.args[0]["scene"], "home")
        menu.Vision.assert_not_called()

    def test_enroll_in_office_before_launch_releases_display(self):
        def enroll(member):
            self.assertEqual(member, "min")
            self.disp.close.assert_called_once()
            self.touch.close.assert_called_once()
            cfg = menu.Vision.call_args.args[0]
            path = menu.template_path(cfg, member)
            path.parent.mkdir(parents=True)
            path.write_text("{}", encoding="utf-8")
            return True

        self.vision.enroll.side_effect = enroll
        self.touch.read.side_effect = (
            tap(395, 174)
            + tap(130, 270)
            + tap(96, 245)
            + tap(154, 225)
            + tap(80, 413)
            + tap(265, 416)
        )
        self.assertEqual(menu.main(), 12)
        self.vision.close.assert_called_once()
        self.speaker.enroll_voice.assert_not_called()
        cfg = self.runtime.run.call_args.args[0]
        self.assertEqual(cfg["scene"], "office")
        self.assertEqual(menu._registered(cfg), {"min": {"face"}})
        self.assertFalse(menu._registered(dict(cfg, scene="home")))

    def test_voice_alone_unlocks_start_and_shows_progress(self):
        def enroll(cfg, member):
            self.assertEqual((cfg["scene"], member), ("home", "an"))
            self.disp.close.assert_called_once()
            self.touch.close.assert_called_once()
            self.speaker.voice_path(cfg, member).touch()
            return True

        self.speaker.enroll_voice.side_effect = enroll
        self.touch.read.side_effect = (
            tap(278, 420) + tap(120, 325) + tap(423, 205) + tap(69, 417) + tap(280, 416)
        )
        self.assertEqual(menu.main(), 12)
        self.speaker.enroll_voice.assert_called_once()
        menu.Vision.assert_not_called()
        cfg = self.runtime.run.call_args.args[0]
        self.assertEqual(menu._registered(cfg), {"an": {"voice"}})
        labels = self.maix.image.Image.return_value.draw_string.call_args_list
        self.assertTrue(any("小安" in c.args[2] and "an" in c.args[2] for c in labels))
        self.assertIn("声纹已录", [c.args[2] for c in labels])
        self.assertIn("人脸未录", [c.args[2] for c in labels])

    def test_two_templates_count_as_one_member(self):
        cfg = menu.load()
        path = menu.template_path(cfg, "min")
        path.parent.mkdir(parents=True)
        path.touch()
        self.speaker.voice_path(cfg, "min").touch()
        self.assertEqual(menu._registered(cfg), {"min": {"face", "voice"}})
        self.assertFalse(menu._registered(dict(cfg, scene="office")))

    def test_return_from_methods_never_starts_enrollment(self):
        self.touch.read.side_effect = (
            tap(125, 282) + tap(120, 168) + tap(320, 419) + tap(72, 426) + tap(550, 45)
        )
        self.assertEqual(menu.main(), 0)
        menu.Vision.assert_not_called()
        self.speaker.enroll_voice.assert_not_called()
        self.runtime.run.assert_not_called()

    def test_voice_error_or_cancellation_returns_to_list(self):
        self.speaker.enroll_voice.side_effect = [False, ValueError(), OSError()]
        self.touch.read.side_effect = (
            tap(98, 282) + (tap(92, 167) + tap(460, 207)) * 3 + tap(550, 53)
        )
        self.assertEqual(menu.main(), 0)
        self.assertEqual(self.speaker.enroll_voice.call_count, 3)
        menu.Vision.assert_not_called()
        self.runtime.run.assert_not_called()

    def test_drag_between_buttons_does_not_fire_on_release(self):
        self.touch.read.side_effect = [
            (80, 287, True),
            (91, 412, True),
            (91, 412, False),
        ] + tap(533, 37)
        self.assertEqual(menu.main(), 0)
        self.disp.show.assert_called_once()

    def test_cancel_or_error_returns_to_list_and_closes_camera(self):
        self.vision.enroll.side_effect = [False, ValueError(), RuntimeError()]
        self.touch.read.side_effect = (
            tap(125, 282) + (tap(124, 164) + tap(154, 225)) * 3 + tap(533, 37)
        )
        self.assertEqual(menu.main(), 0)
        self.assertEqual(self.vision.close.call_count, 3)
        self.runtime.run.assert_not_called()

    def test_exit_uses_real_display_size(self):
        self.disp.width.return_value, self.disp.height.return_value = 320, 240
        self.touch.read.side_effect = tap(270, 24)
        self.assertEqual(menu.main(), 0)
        self.maix.image.Image.assert_called_once_with(320, 240)


if __name__ == "__main__":
    unittest.main()
