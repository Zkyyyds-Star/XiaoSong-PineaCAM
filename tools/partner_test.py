"""用两段已完成听写的合成口令做实机合练。临时场景与正式成员数据分离。"""

from __future__ import annotations

import os
import sys
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from xiaosong.audio import Audio
from xiaosong.intent import Unclear
from xiaosong.runtime import Device
from xiaosong.session import Session
from xiaosong.settings import ROOT, load
from xiaosong.speaker import voice_path
from xiaosong.vision import Vision

ASSETS = ROOT / "tools" / "fixtures" / "partners"
CLIPS = (
    ("memo", "an", "remember", "小安 · 记录物品"),
    ("sister3", "min", "message", "王敏 · 给弟弟留言"),
)


def practice_config(live, directory, *, weather_demo=False):
    cfg = deepcopy(live)
    cfg.update(scene="partner_demo", data_dir=str(directory))
    if not weather_demo:
        cfg["weather"]["enabled"] = False
    return cfg


def seed(dialog, directory=ASSETS, *, items_only=False):
    """测试样本的扮演者由清单指定，只有测试库接收这些虚构身份。"""
    if dialog.core.scene != "partner_demo":
        raise ValueError("请使用合练场景")
    for file, person, kind, _ in CLIPS:
        if items_only and kind != "remember":
            continue
        text = (directory / (file + ".txt")).read_text(encoding="utf8").strip()
        now = time()
        turn = dialog.begin(None, now)
        cmd = dialog.interpret(turn, text)
        if cmd["action"] != kind or (kind == "message" and cmd.get("recipient") != "弟弟"):
            raise ValueError("请检查测试口令")
        result = dialog.submit_verified(turn, cmd, now, speaker=person, count=0)
        if not result.get("ok"):
            raise ValueError("合成指令未写入测试库")
    if items_only:
        return
    row = dialog.core.db.execute(
        "SELECT sender,recipient FROM messages WHERE scene=?", ("partner_demo",)
    ).fetchone()
    if not row or tuple(row) != ("min", "lin"):
        raise ValueError("留言归属错误")


def seed_family(dialog, now):
    """仅隔离场景可模拟一位家人发布。正式收听仍由相机或本次声纹验证。"""
    if dialog.core.scene != "partner_demo":
        raise ValueError("请使用合练场景")
    turn = dialog.begin(None, now)
    intent = dialog.interpret(turn, "给全家留个话，明天出门记得带伞。")
    if intent["action"] != "family" or intent.get("due") is not None:
        raise RuntimeError("合练语句没有识别为单独转达")
    result = dialog.submit_verified(turn, intent, now, speaker="min", count=0)
    targets = dialog.core.db.execute(
        "SELECT recipient FROM messages WHERE scene='partner_demo' AND sender='min'"
    ).fetchall()
    if not result["ok"] or sorted(row[0] for row in targets) != ["an", "lin"]:
        raise RuntimeError("请检查合练收件人")


class PracticeSession(Session):
    def interpret(self, turn, text, extract=None):
        cmd = super().interpret(turn, text, extract)
        if cmd["action"] not in (
            "message",
            "family",
            "family_again",
            "note",
            "notes",
            "remind",
            "reminders",
            "inbox",
            "remember",
            "recall",
            "cancel",
            "weather",
            "publish",
            "lookup",
        ):
            raise Unclear("正在合练，可以查资料和天气，登记后能记物品或留言。")
        return cmd


class Partners(Device):
    def __init__(
        self,
        live,
        directory,
        vision,
        audio,
        *,
        items_only=False,
        weather_demo=False,
        family_demo=False,
        wake_demo=False,
    ):
        cfg = practice_config(live, directory, weather_demo=weather_demo)
        super().__init__(cfg, vision, audio)
        self.dialog = PracticeSession(cfg, self.core)
        # 真实镜头及声纹仍用原登记，不复制、替换或写入任何模板。
        self.cfg = live
        self.cache = Path(live["data_dir"]) / "prompts"
        self.voices = live["speaker"]["enabled"] and any(
            voice_path(live, m["id"]).is_file() for m in live["members"]
        )
        self.family_demo = family_demo
        self.wake_demo = wake_demo
        self.weather_demo = weather_demo
        self.items_only = items_only or weather_demo
        self.practice_title = "小安正在准备" if items_only else "两位伙伴正在准备"
        self.received = self.items_only
        self.asked = self.placed = self.sent = False
        self.last_status = None
        if family_demo:
            seed_family(self.dialog, time())
        elif not weather_demo:
            seed(self.dialog, items_only=items_only)

    def prepare(self):
        # 在合成参与者开口前预热备用语音，避免第一次收信时边等模型边维持人脸。
        try:
            self.audio.prewarm()
        except Exception:
            print("PARTNER backup not ready", flush=True)
        if self.wake_demo and self.family_demo:
            self.audio.speak("唤醒合练开始。等屏幕显示可以唤醒，喊我两次。", self.stop)
            print("FAMILY ready", flush=True)
            return
        if self.family_demo:
            self.audio.speak(
                "小林主人，请看镜头听留言。也可以轻按屏幕，等我说完请说，再问我有留言吗。",
                self.stop,
            )
            print("FAMILY ready", flush=True)
            return
        if self.weather_demo:
            return
        for file, _, kind, title in CLIPS:
            if self.items_only and kind != "remember":
                continue
            if self.stop.is_set():
                return
            self.practice_title = title
            self.audio.play_wav((ASSETS / (file + ".wav")).read_bytes(), self.stop)
            self.stop.wait(0.4)
        self.practice_title = "可以用声纹或人脸领取"
        print("PARTNER fixtures ready", flush=True)

    def request_for(self, answer, intent, turn):
        if answer.get("ok"):
            answer["practice_action"] = intent["action"]
            answer["found_memo"] = bool(answer.get("facts", {}).get("最新记录"))
            print(
                "PARTNER action",
                intent["action"],
                "voice_only" if answer.get("voice_only") else "accepted",
                flush=True,
            )
        return super().request_for(answer, intent, turn)

    def auto_delivery(self, now):
        if self.wake_demo and self.family_demo:
            return self.core.next_delivery(now, timers_only=True)
        return super().auto_delivery(now)

    def prepare_message(self, item, now):
        before = self.preview
        waiting = super().prepare_message(item, now)
        if waiting and self.preview is not before:
            print("FAMILY preparing", flush=True)
        if not waiting and self.preview and item.get("recipient"):
            print("FAMILY authorized", bool(item.get("line_wav")), flush=True)
        return waiting

    def on_wake(self, stop, verify_wake=None):
        print("PARTNER wake", bool(verify_wake), flush=True)
        super().on_wake(stop, verify_wake)

    def notify_unread(self, member, stop, turn=None):
        result = super().notify_unread(member, stop, turn)
        print("PARTNER priority", "command" if turn else "wake", bool(result), flush=True)
        return result

    def complete(self, item, done, now):
        if not done and item.get("recipient"):
            print(
                "PARTNER interrupted",
                self.mode,
                "people",
                self.count,
                "matched",
                self.face_in_frame == item["recipient"],
                flush=True,
            )
        if "arrival" in item:
            print("FAMILY notice", bool(done), flush=True)
        super().complete(item, done, now)
        if item.get("id") or item.get("delivery_id"):
            print(
                "PARTNER delivery", bool(done), "notice", bool(item.get("notice")), flush=True
            )
        if not done:
            return
        self.received = self.items_only or bool(
            self.core.db.execute(
                "SELECT completed IS NOT NULL FROM messages WHERE scene='partner_demo' AND sender='min' AND recipient='lin' ORDER BY id LIMIT 1"
            ).fetchone()[0]
        )
        action = item.get("practice_action")
        if action == "recall" and item.get("found_memo"):
            self.asked = True
        if action == "remember":
            self.placed = True
        if action == "message":
            self.sent = True

    def show(self, now, count):
        status = (
            self.mode,
            count == 1,
            self.core.actor == "lin",
            self.received,
            self.asked,
            self.placed,
            self.sent,
        )
        if self.last_status != status and (
            self.last_status is None
            or self.last_status[0] != self.mode
            or now - getattr(self, "logged", 0) > 3
        ):
            self.logged = now
            print("PARTNER", *status, flush=True)
            self.last_status = status
        if (
            self.family_demo
            and self.mode == "listen"
            and not self.received
            and now - getattr(self, "last_guide", 0) >= 2
        ):
            self.last_guide = now
            guide = self.camera_hint(count)
            if guide != getattr(self, "last_hint", None):
                self.last_hint = guide
                print("FAMILY guide", guide, flush=True)
        if self.mode == "warm" and self.family_demo:
            self.screen(
                "小松 · 全家留言合练",
                [
                    "演示库 · 姐姐给家人留了一句话",
                    "看镜头或用登记的声音领取",
                    "合练记录不会保存到正式库",
                ],
            )
        elif self.mode == "warm" and self.weather_demo:
            self.screen("小松 · 天气合练", ["正在准备语音", "天气查询对所有人开放"])
        elif self.mode == "warm" and self.items_only:
            self.screen(
                "小松 · 物品合练",
                [
                    self.practice_title,
                    "小安先记录，你可以换个说法来问",
                    "物品可公开查询，登记成员可修改",
                ],
            )
        elif self.mode == "warm" and not self.received:
            self.screen(
                "小松 · 语音合练",
                [self.practice_title, "识别到小林后自动读留言", "合练内容与正式记录分开"],
            )
        elif (
            self.mode == "listen"
            and self.ready.is_set()
            and not self.stop.is_set()
            and not self.awake.is_set()
            and not self.manual
            and not self.pending
            and not self.preview
            and now >= self.voice_window
            and not self.dialog.wifi_pending()
            and not self.turn
            and not self.cue.is_set()
            and not self.audio.listening.is_set()
        ):
            if self.family_demo:
                self.screen(
                    "小松 · 可以唤醒" if self.wake_demo else "小松 · 全家留言合练",
                    [
                        "已听完 · 还可以自己留言" if self.received else self.camera_hint(count),
                        "喊“小松小松”或轻按屏幕",
                        "听完“请说”，马上问我",
                        "帮我看看谁给我留言了" if not self.received else "一分钟后提醒大家休息",
                        "测试记录仅在本次合练有效",
                    ],
                )
                return
            if self.weather_demo:
                self.screen(
                    "小松 · 可以唤醒",
                    [
                        self.cfg.get("city", "") + "天气 · 无需登记",
                        "喊“小松小松”或按屏一秒",
                        "听到“请说”再问我",
                        "现在气温多少度？明天穿什么？",
                        "出门需要带伞吗？",
                        "合练中，退出后恢复正式小松",
                    ],
                )
                return
            if not self.received:
                hint = ["可以用声纹或人脸领取", "语音问：我有留言吗？", "也可正对镜头自动收信"]
            elif not self.asked:
                hint = ["物品查询，无需登记", "你可以换个说法问", "手提电脑放在哪里了？"]
            elif not self.placed:
                hint = ["轮到小林更新位置", "你可以说", "我把笔记本放在沙发上了"]
            elif self.items_only:
                hint = ["位置已更新", "再问问我：笔电在哪？", "退出后恢复正式小松"]
            elif not self.sent:
                hint = ["轮到小林给姐姐留言", "你可以说", "给姐姐留言，牛奶在冰箱里"]
            else:
                hint = ["合练完成，已存入测试库", "还可以再问笔记本在哪", "退出后恢复正式小松"]
            self.screen(
                "小松 · 合练", hint + ["喊你好小松或轻按屏幕", "提示后再说，使用测试内容"]
            )
        else:
            super().show(now, count)


def main():
    os.umask(0o077)
    live = load()
    with TemporaryDirectory(prefix="xs-partners-") as data:
        camera = Vision(live)
        try:
            Partners(
                live,
                data,
                camera,
                Audio(live),
                family_demo="--family" in sys.argv[1:],
                wake_demo="--wake" in sys.argv[1:],
                items_only="--items" in sys.argv[1:],
                weather_demo="--weather" in sys.argv[1:],
            ).run()
        finally:
            camera.close()


if __name__ == "__main__":
    main()
