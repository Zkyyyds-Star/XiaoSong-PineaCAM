"""Render the real menu with MaixPy's image renderer, without opening the display/camera."""

import sys
from pathlib import Path

from maix import image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xiaosong.menu import _Panel
from xiaosong.settings import ROOT, load


class Canvas:
    def width(self):
        return 640

    def height(self):
        return 480


cfg = load()
panel = _Panel(Canvas(), image, cfg)
out = ROOT / ".local"
out.mkdir(exist_ok=True, mode=0o700)
panel.home(cfg, {})
panel.canvas.save(str(out / "menu.png"))
panel.members(cfg, {}, 0, "")
panel.canvas.save(str(out / "members.png"))
print("XS UI saved")
