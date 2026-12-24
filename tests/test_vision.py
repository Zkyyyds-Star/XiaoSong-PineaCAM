"""PC 上模拟 MaixPy 的设备接口，只使用人工构造的二维特征和目标框。"""

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from xiaosong.core import Core
from xiaosong.vision import Vision, _unit


def face(x=10, feature=(1, 0)):
    return SimpleNamespace(x=x, y=10, w=20, h=20, feature=feature)


def body(x=0, category=0):
    return SimpleNamespace(x=x, y=5, w=60, h=140, class_id=category)


class Canvas:
    def __init__(self, width, height):
        self.text = []

    def draw_rect(self, *args):
        pass

    def draw_string(self, x, y, value, *args, **kwargs):
        self.text.append(value)


class VisionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = {
            "scene": "home",
            "data_dir": tmp.name,
            "members": [{"id": "a", "name": "甲"}, {"id": "b", "name": "乙"}],
        }
        # 用同一帧比较两个检测器的调用，不触碰真实相机、屏幕或麦克风。
        self.maix = Mock()
        self.cam = self.maix.camera.Camera.return_value
        self.disp = self.maix.display.Display.return_value
        self.disp.width.return_value, self.disp.height.return_value = 640, 480
        self.disp.show.return_value = 0
        self.maix.image.Image = Canvas
        self.maix.image.fonts.return_value = []
        self.maix.image.load_font.return_value = 0
        self.maix.app.need_exit.return_value = False
        self.face = self.maix.nn.FaceRecognizer.return_value
        self.person = self.maix.nn.YOLO11.return_value
        self.person.input_format.return_value = self.face.input_format.return_value = "rgb"
        self.face.recognize.return_value = [face()]
        self.person.detect.return_value = [body()]
        self.person.labels = ["person", "bicycle"]
        modules = patch.dict(sys.modules, {"maix": self.maix})
        modules.start()
        self.addCleanup(modules.stop)
        self.v = self.open()
        self.v.templates = {"a": [(1, 0)], "b": [(0, 1)]}

    def open(self, **kwargs):
        v = Vision(dict(self.cfg, **kwargs))
        self.addCleanup(v.close)
        return v

    @property
    def screen(self):
        return self.disp.show.call_args.args[0].text

    def test_same_frame_and_synchronous_results(self):
        self.assertEqual(self.v.observe(), (["a"], 1))
        self.assertFalse(self.maix.nn.FaceRecognizer.call_args.kwargs["dual_buff"])
        self.assertFalse(self.maix.nn.YOLO11.call_args.kwargs["dual_buff"])
        self.assertIs(
            self.face.recognize.call_args.args[0], self.person.detect.call_args.args[0]
        )
        self.assertTrue(self.face.recognize.call_args.args[4])  # 取特征，无需返回人脸图
        self.cam.clear_buff.assert_called_once()
        self.assertFalse(self.v.check_exit())

    def test_body_without_visible_face_counts_even_if_a_face_is_visible_elsewhere(self):
        self.person.detect.return_value = [body(150), body(230, 1)]
        self.assertEqual(self.v.observe(), (["a"], 2))
        self.face.recognize.return_value = []
        self.assertEqual(self.v.observe(), ([], 1))
        self.person.detect.return_value = []
        self.assertEqual(self.v.observe(), ([], 0))

    def test_unknown_faces_and_repeated_member_still_count(self):
        self.face.recognize.return_value = [face(), face(120, (-1, 0)), face(200)]
        self.person.detect.return_value = [body(), body(110), body(190)]
        self.assertEqual(self.v.observe(), (["a"], 3))
        self.face.recognize.return_value = [face(), face(120, (0, 1))]
        self.person.detect.return_value = [body()]
        self.assertEqual(self.v.observe(), (["a", "b"], 2))

    def test_coherent_enrollment_center_keeps_same_gate_and_margin(self):
        # 三个样本在同一轴附近均匀分布。单份相似度略低，中心相似度为 0.86。
        samples = [
            _unit((1, 0.35, 0, 0)),
            _unit((1, -0.175, 0.303, 0)),
            _unit((1, -0.175, -0.303, 0)),
        ]
        sample = _unit((0.72, 0, 0, 0.694))
        self.v.templates = {"a": samples}
        self.assertEqual(self.v._identify(sample), "a")
        self.v.templates["a"] = [(-1, 0, 0, 0)] * 3 + samples
        self.assertEqual(self.v._identify(sample), "a")
        self.assertEqual(self.v._identify((-1, 0, 0, 0)), "a")
        self.assertIsNone(self.v._identify(_unit((0.68, 0, 0, 0.74))))
        self.v.templates["b"] = samples
        self.assertIsNone(self.v._identify(sample))
        self.v.templates = {"a": [samples[0], samples[1], (0, 0, 1, 0)]}
        self.assertIsNone(self.v._identify(sample))

    def test_ambiguous_or_invalid_features_do_not_authorize(self):
        self.face.recognize.return_value = [face(feature=(1, 1))]
        self.assertEqual(self.v.observe(), ([], 1))
        for bad in ([], [0, 0], [float("nan")], [1, 2, 3]):
            self.face.recognize.return_value = [face(feature=bad)]
            with self.assertRaises(RuntimeError):
                self.v.observe()
            self.v.render("私人标题", ["正文"], private=True)
            self.assertNotIn("正文", self.screen)

    def test_privacy_lost_on_new_person_change_or_camera_error(self):
        for change in ("visitor", "different", "unavailable"):
            self.face.recognize.return_value = [face()]
            self.person.detect.return_value = [body()]
            self.v.observe()
            self.v.render("私人标题", ["正文"], private=True)
            self.assertIn("正文", self.screen)
            if change == "visitor":
                self.person.detect.return_value = [body(), body(120)]
                self.assertEqual(self.v.observe(), (["a"], 2))
            elif change == "different":
                self.face.recognize.return_value = [face(feature=(0, 1))]
                self.assertEqual(self.v.observe(), (["b"], 1))
            else:
                self.cam.read.return_value = None
                with self.assertRaises(RuntimeError):
                    self.v.observe()
            self.assertNotIn("私人标题", self.screen)
            self.assertNotIn("正文", self.screen)

    def test_slow_or_stale_results_are_not_private(self):
        with patch("xiaosong.vision.time.monotonic", side_effect=[0, 0.1, 1.1, 2, 4]):
            self.v.observe()
            self.v.render("私人标题", ["正文"], private=True)
            self.assertNotIn("正文", self.screen)
            with self.assertRaises(RuntimeError):
                self.v.observe()

    def test_cancel_and_duplicate_person_do_not_create_files(self):
        with patch("builtins.input", return_value=""):
            self.assertFalse(self.v.enroll("a", terminal=True))
        with patch("builtins.input", return_value="b"):
            with self.assertRaisesRegex(ValueError, "其他成员"):
                self.v.enroll("b", terminal=True)
        self.assertEqual(list(Path(self.cfg["data_dir"]).iterdir()), [])

    def test_registration_restarts_sampling_after_interruption(self):
        observations = [
            ([(1, 0)], 1, 0),
            ([(1, 0)], 2, 0.5),
            ([(1, 0)], 1, 1),
            ([(1, 0)], 1, 1.5),
            ([(1, 0)], 1, 2),
        ]
        with patch.object(self.v, "_capture", side_effect=observations) as capture:
            self.assertEqual(len(self.v._sample("a")), 3)
            self.assertEqual(capture.call_count, 5)

    def test_touch_enrollment_restart_and_isolation(self):
        self.v.templates.clear()
        self.maix.touchscreen.TouchScreen.return_value.read.side_effect = [
            (2, 2, True),
            (150, 422, True),
        ]
        with patch("xiaosong.vision.time.monotonic", side_effect=(i / 2 for i in range(60))):
            self.assertTrue(self.v.enroll("a"))
        path = self.v._path("a")
        self.assertEqual(len(json.loads(path.read_text())["samples"]), 3)
        db = sqlite3.connect(Path(self.cfg["data_dir"]) / "xiaosong.sqlite3")
        try:
            self.assertEqual(
                db.execute(
                    "SELECT scene,member_id,reference,version FROM face_templates"
                ).fetchone(),
                ("home", "a", str(path), self.v.version),
            )
        finally:
            db.close()
        self.assertEqual(self.open().observe(), (["a"], 1))
        self.assertEqual(self.open(scene="office").observe(), ([], 1))
        self.assertEqual(self.open(members=self.cfg["members"][1:]).observe(), ([], 1))
        with self.assertRaisesRegex(ValueError, "模型"):
            self.open(vision={"model_version": "other"})

    def test_replacing_template_rolls_back_on_database_failure(self):
        with (
            patch.object(self.v, "_confirm", return_value=True),
            patch.object(self.v, "_sample", return_value=[(1, 0)] * 3),
        ):
            self.assertTrue(self.v.enroll("a"))
        previous = self.v._path("a").read_bytes()
        with (
            patch.object(self.v, "_confirm", return_value=True),
            patch.object(self.v, "_sample", return_value=[_unit((2, 1))] * 3),
            patch.object(Core, "set_template", side_effect=RuntimeError("db failed")),
        ):
            with self.assertRaisesRegex(RuntimeError, "db failed"):
                self.v.enroll("a")
        self.assertEqual(previous, self.v._path("a").read_bytes())

    def test_body_detector_required_and_resources_released(self):
        self.person.labels = ["bicycle"]
        with self.assertRaisesRegex(ValueError, "person"):
            self.open()
        self.v.close()
        self.v.close()
        self.cam.close.assert_called_once()
        self.disp.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
