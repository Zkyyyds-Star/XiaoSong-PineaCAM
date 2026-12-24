"""用正式绘制代码和虚构数据导出培训截图。无需相机、网络、成员信息或数据库。"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from xiaosong.starui import FONT, Screen  # noqa: E402
from xiaosong.touch import HOME, PAGES  # noqa: E402


def export(out, *, number=False):
    out.mkdir(parents=True, exist_ok=True)
    kwargs = (
        {}
        if Path(FONT).exists()
        else {"font": "C:/Windows/Fonts/msyh.ttc", "bold": "C:/Windows/Fonts/msyhbd.ttc"}
    )
    s = Screen(**kwargs)
    s.status(95, False)
    s.clock = "08:30"
    s.online = True
    s.last_poll = 0

    def page(key):
        return s.menu(key, *PAGES[key], now=1)

    def msg(title, *lines):
        return s.message("小松 · " + title, lines, now=1)

    for i, (name, picture) in enumerate(
        (
            ("首页", s.menu("home", "家庭", HOME, now=1)),
            ("留言", page("mail")),
            ("收信", msg("新留言", "你有一条新留言", "提示不会把留言标成已读")),
            ("提醒", page("remind")),
            ("时间", page("new")),
            ("查询", page("query")),
            ("资料", page("facts")),
            ("更多", page("more")),
            ("倾听", msg("请说", "正在收音，说完请稍停顿", "本次指令可发送至云端")),
            ("思考", msg("正在理解", "正在识别你的指令", "请稍等，我会告诉你结果")),
            ("电量", msg("低电量", "小松有点困了", "请帮我充充电吧")),
            ("备忘", page("notes_menu")),
            ("物品", page("objects")),
        ),
        start=1,
    ):
        if name == "电量":
            s.status(10, False)
            picture = msg("低电量", "小松有点困了", "请帮我充充电吧")
        picture.save(out / (f"{i:02}.png" if number else f"{i:02}-{name}.png"))
    print("STAR_SCREENS 13")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "星光界面")
    parser.add_argument("--number", action="store_true")
    args = parser.parse_args()
    export(args.out, number=args.number)
