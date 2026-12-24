"""板端图形与点击约定，不需要 MaixPy 或摄像头。"""

import unittest
from pathlib import Path
from unittest.mock import patch

from tools.install_board import updated_index
from xiaosong.starui import FONT, Screen, _pose, hit, hits, scale
from xiaosong.touch import HOME, PAGES


class StarTests(unittest.TestCase):
    def test_all_centers_and_scaling(self):
        for w, h in [(640, 480), (320, 240), (800, 480), (480, 640)]:
            z, left, top = scale(w, h)
            for name, (_, items) in [("home", ("", HOME)), *PAGES.items()]:
                for k, (a, b, c, d) in hits(name, items):
                    self.assertEqual(
                        k, hit(w, h, name, left + z * (a + c) / 2, top + z * (b + d) / 2, items)
                    )
                self.assertIsNone(hit(w, h, name, 3, 3, items))

    def test_no_exit_corner(self):
        self.assertIsNone(hit(640, 480, "home", 597, 33, HOME))
        self.assertIsNone(hit(640, 480, "home", 455, 160, HOME))
        self.assertIsNone(hit(640, 480, "home", 286, 423, HOME))

    def test_pose(self):
        for a, b in [
            ("新留言", "mail"),
            ("正在理解", "think"),
            ("请说", "listen"),
            ("低电量", "sleep"),
        ]:
            self.assertEqual(_pose(a), b)

    def test_bump_launcher_version(self):
        original = b"[other]\nversion=1.2.3\n[xiaosong]\nversion=0.5.1\nexec=main.py\n[other2]\nversion=0.5.1\n"
        update = updated_index(original, b"0.6.0")
        self.assertEqual(update, original.replace(b"0.5.1", b"0.6.0", 1))
        self.assertEqual(updated_index(update, b"0.6.0"), update)
        self.assertIsNone(updated_index(b"[other]", b"0.6.0"))
        with self.assertRaises(ValueError):
            updated_index(b"[xiaosong]\n", b"0.6.0")

    def test_render_and_forget(self):
        fonts = [
            FONT,
            "C:/Windows/Fonts/msyh.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
        font = next((x for x in fonts if Path(x).exists()), None)
        if not font:
            self.skipTest("no test font")
        s = Screen(font=font)
        s.status(9, False)
        with patch("xiaosong.starui._wifi", return_value=False):
            base = s.menu("home", "", HOME, now=0)
            self.assertEqual(base.size, (640, 480))
            before = s._home.tobytes()
            for page in ("mail", "new", "query", "more"):
                self.assertNotEqual(
                    s.menu(page, *PAGES[page], now=0.1).tobytes(), base.tobytes()
                )
            s.menu("send", "样例姓名", [("1", "样例姓名")], private=True, now=0.1)
            s.message("新留言", ["一条私人测试消息" * 16], now=0.5)
            self.assertEqual(before, s._home.tobytes())
            self.assertNotIn("样例姓名", str(vars(s)))
            self.assertNotIn("一条私人测试消息", str(vars(s)))
            self.assertEqual(base.tobytes(), s.menu("home", "", HOME, now=0).tobytes())
