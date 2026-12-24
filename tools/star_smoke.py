"""松果板专用，独占屏幕并播放两句公共示范音。关闭小松与桌面后执行。无录音、摄像、数据库或网络请求。"""

import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import sleep, time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xiaosong.audio import Audio
from xiaosong.starlight import fixed_clip
from xiaosong.starui import Screen, hits, scale
from xiaosong.touch import Touch
from xiaosong.vision import Vision


def main():
    from contextlib import closing

    from maix import display, image, touchscreen

    with (
        closing(display.Display()) as disp,
        closing(touchscreen.TouchScreen()) as panel,
        TemporaryDirectory() as tmp,
    ):
        panel.clear()
        print("DISPLAY", disp.width(), disp.height(), "TOUCH", len(panel.read()) == 3)
        view = object.__new__(Vision)
        view._width, view._height = disp.width(), disp.height()
        view._star = Screen(view._width, view._height)
        view._image, view._disp = image, disp
        view._solo = None
        view._paint_token = None
        view._paint_at = 0.0
        snd = Audio({})
        device = SimpleNamespace(
            cfg={"scene_name": "家庭", "city": "西安市", "data_dir": tmp},
            core=SimpleNamespace(scene="home"),
            battery=SimpleNamespace(latest=None),
            vision=view,
            mode="idle",
            turn=None,
            pending=None,
            manual=False,
            direct=None,
            awake=Event(),
            ringing=None,
            cue=Event(),
            audio=snd,
            touched=False,
        )
        menu = Touch(device)
        try:
            menu.show(time())
            f, left, t = scale(view._width, view._height)
            for want, expect in [
                ("mail", "mail"),
                ("back", "home"),
                ("query", "query"),
                ("facts", "facts"),
                ("back", "query"),
                ("back", "home"),
                ("remind", "remind"),
                ("new", "new"),
                ("back", "remind"),
                ("back", "home"),
                ("more", "more"),
                ("back", "home"),
            ]:
                a, b, c, d = dict(hits(menu.page, menu.items))[want]
                for down in (True, False):
                    menu.handle(
                        round(left + f * (a + c) / 2), round(t + f * (b + d) / 2), down, time()
                    )
                    device.touched = down
                    menu.show(time())
                assert menu.page == expect, (want, menu.page, expect)
                sleep(0.13)
            print("XS_TAP_SIM 12/12")
            snd.level = 0.50
            for i, title, text in [
                (0, "新留言", "你有一条新留言"),
                (4, "我在", "我在呢，请说"),
            ]:
                view.render("小松 · " + title, [text, "测试播报，无需回答"])
                assert snd.play_wav(fixed_clip(i), Event())
                print("XS_AUDIO_COMPLETE", i)
            menu.show(time())
            print("XS_STAR_SMOKE_PASS")
        finally:
            snd.close()


if __name__ == "__main__":
    main()
