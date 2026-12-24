"""电脑上的纯文本仿真，与实机共用业务层，不访问任何设备、摄像头或云端。"""

import argparse
from datetime import datetime
from tempfile import TemporaryDirectory

from .core import Core
from .intent import Unclear
from .session import Session
from .settings import load


class Simulator:
    def __init__(self, cfg):
        self.core = Core(cfg)
        self.dialog = Session(cfg, self.core)
        self.now = datetime(2026, 12, 22, 9, 0, 0, tzinfo=self.core.tz).timestamp()
        self.on_screen = []
        self.history = []

    def step(self, seconds):
        if not 0 <= seconds <= 86400:
            raise ValueError("请输入 0 到 86400 秒")
        end = self.now + seconds
        while True:
            self.core.observe(self.on_screen, len(self.on_screen), self.now)
            if self.dialog.pending and self.dialog.pending["actor"] != self.core.actor:
                self.dialog.pending = None
            if self.now >= end:
                break
            self.now = min(end, self.now + min(0.5, self.core.timeout / 2))
        self.drain()

    def drain(self):
        for _ in range(100):
            item = self.core.next_delivery(self.now)
            if not item:
                return
            self.history.append("自动  " + item["text"])
            self.core.finish(item["id"], True, self.now)

    def command(self, line):
        count = len(self.history)
        if line.startswith("/人"):
            ids = line[2:].strip().split()
            if any(m not in self.core.names and m != "访客" for m in ids):
                raise ValueError("请输入登记编号或访客")
            self.on_screen = ids
            self.step(1.1)
        elif line == "/离开":
            self.on_screen = []
            self.step(4)
        elif line.startswith("/等 "):
            self.step(int(line.split()[-1]))
        elif line == "/下雨":
            self.dialog.update_weather(
                {
                    "rain": True,
                    "slot": str(int(self.now // 10800)),
                    "text": "测试天气，出门请带伞。",
                    "summary": "测试天气，未来三小时有雨。",
                    "expires_at": self.now + 3600,
                },
                self.now,
            )
            self.drain()
        else:
            t = self.dialog.begin(self.core.actor, self.now)
            try:
                req = self.dialog.interpret(t, line)
                ans = self.dialog.submit(t, req, self.now)
                self.history.append("小松  " + ans["text"])
                if ans.get("delivery_id"):
                    self.core.finish(ans["delivery_id"], True, self.now)
            except Unclear as e:
                self.history.append("小松  " + str(e))
            self.drain()
        return self.history[count:]


HOME = [
    "/人 lin",
    "小松，下次出门提醒我带充电器",
    "小松，我出门要带什么",
    "小松，给姐姐留言，钥匙在鞋柜里",
    "小松，笔记本放桌子上了",
    "/离开",
    "/人 min 访客",
    "/人 min",
    "小松，电脑在哪",
    "小松，笔记本放回柜子里了",
    "/人 lin",
    "小松，笔记本在哪",
    "小松，十秒后提醒我开会",
    "/等 11",
    "小松，一分钟后提醒大家休息",
    "/等 61",
    "/下雨",
    "小松，天气怎么样",
]
OFFICE = [
    "/人 lin",
    "小松，给小王留言，三点在会议室见",
    "小松，王工",
    "/离开",
    "/人 min wei",
    "/人 min",
    "小松，记住演示资料，已经打印好了",
    "/人 wei",
    "小松，演示资料印好了吗",
    "小松，三十秒后提醒大家开会",
    "/等 31",
    "/人 访客",
    "小松，演示资料印好了吗",
]


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--config")
    args.add_argument("--replay", action="store_true")
    opt = args.parse_args()
    with TemporaryDirectory(prefix="xiaosong-demo-") as folder:
        cfg = load(opt.config)
        cfg["data_dir"] = folder
        sim = Simulator(cfg)
        print(
            "小松 · " + cfg.get("scene_name", cfg["scene"]) + " | 本地仿真，本次记录退出即清除"
        )
        print("成员", sim.core.names)
        print("/人 lin  ·  /人 min 访客  ·  /离开  ·  /等 10  ·  /下雨  ·  /退出")
        try:

            def lines():
                while True:
                    try:
                        yield input("> ").strip()
                    except (KeyboardInterrupt, EOFError):
                        return

            for line in (HOME if cfg["scene"] == "home" else OFFICE) if opt.replay else lines():
                if line == "/退出":
                    break
                if opt.replay:
                    print("> " + line)
                try:
                    for item in sim.command(line):
                        print("  " + item)
                except ValueError as e:
                    if opt.replay:
                        raise
                    print(e)
        finally:
            sim.core.close()


if __name__ == "__main__":
    main()
