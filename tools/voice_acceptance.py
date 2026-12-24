"""只用项目附带的合成语音及固定示例，走实际云端听写和语音回复。无需摄像头和麦克风。"""

from __future__ import annotations

import argparse
import io
import sys
import tempfile
import time
import wave
from datetime import datetime
from pathlib import Path
from threading import Event

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xiaosong.replies import render
from xiaosong.runtime import Device, _dictation
from xiaosong.settings import ROOT, load

CASES = {
    "family": [
        ("min", "告诉大家，今晚七点吃饭，下午六点半再提醒大家一次。", "family", ""),
        ("lin", None, "message", "姐姐"),
        ("an", None, "message", "妈妈"),
        (None, None, "public", "大家"),
    ],
    "direct": [("min", "sister3.wav", "message", ""), ("lin", None, "message", "姐姐")],
    "item": [
        ("an", "memo.wav", "remember", "书桌"),
        (None, "query.wav", "recall", "书桌"),
        ("lin", "我刚把笔记本挪到沙发上了。", "remember", "沙发"),
        (None, "手提电脑在哪里？", "recall", "沙发"),
    ],
    "private": [
        ("lin", "给我自己记一条，周末去修车。", "note", ""),
        ("lin", "我最近记了什么？", "notes", "修车"),
    ],
    "facts": [
        ("min", "我们家平时晚上七点开饭。", "publish", ""),
        (None, "咱们家一般几点吃饭？", "lookup", "开饭"),
        ("an", "咱们店里的拿铁，一杯就卖十八块钱。", "publish", ""),
        (None, "两杯拿铁多少钱？", "lookup", "36"),
    ],
}


def audio_pcm(wav):
    import numpy as np

    with wave.open(io.BytesIO(wav), "rb") as source:
        if source.getnchannels() != 1 or source.getsampwidth() != 2:
            raise ValueError("需要单声道 16 位音频")
        samples = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2")
        data = np.interp(
            np.arange(0, len(samples), source.getframerate() / 16000),
            np.arange(len(samples)),
            samples,
        )
    return bytes(4800) + data.astype("<i2").tobytes() + bytes(32000)


def check(ok, detail):
    if not ok:
        raise AssertionError(detail)


def run(case, local_fallback=False):
    with tempfile.TemporaryDirectory() as folder:
        cfg = dict(load(), scene="voice_test", data_dir=folder, weather={"enabled": False})
        d = Device(cfg, None, None)
        try:
            now = datetime(2026, 12, 22, 9, tzinfo=d.core.tz).timestamp()
            for who, sample, expected, keyword in CASES[case]:
                started = time.monotonic()
                now += 4
                ids = [who] if who else []
                d.count = len(ids)
                if expected == "public":
                    now = datetime(2026, 12, 22, 18, 30, tzinfo=d.core.tz).timestamp()
                for offset in (-1.0, -0.5, 0):
                    d.core.observe(ids, len(ids), now + offset)
                if sample:
                    clip = (
                        (ROOT / "tools" / "fixtures" / "partners" / sample).read_bytes()
                        if sample.endswith(".wav")
                        else d.client.speech(sample)
                    )
                    transcript = _dictation(d.client.transcribe(audio_pcm(clip)))
                    print("ASR", case, who or "guest", transcript, flush=True)
                    turn = d.dialog.begin(d.core.actor, now)
                    intent = d.dialog.interpret(turn, transcript, d.client.extract)
                    check(intent["action"] == expected, "分类不符 " + intent["action"])
                    item = d.dialog.submit_verified(turn, intent, now, count=len(ids))
                    check(item.get("ok"), "未成功提交")
                    request = d.request_for(item, intent, turn)
                    if expected == "family":
                        check(
                            d.core.db.execute(
                                "SELECT COUNT(*) FROM family_delivery"
                            ).fetchone()[0]
                            == 2,
                            "收件人数量",
                        )
                        check(
                            intent.get("due")
                            == datetime(2026, 12, 22, 18, 30, tzinfo=d.core.tz).timestamp(),
                            "广播时间",
                        )
                    if expected == "message":
                        check(
                            d.core.db.execute("SELECT recipient FROM messages").fetchone()[0]
                            == "lin",
                            "收件人",
                        )
                else:
                    timer = d.core.next_timer()
                    item = d.core.next_delivery(now)
                    check(item and item.get("recipient") == who, "投递对象")
                    request = item.get("reply") if who else timer[3]
                    check(request.kind == expected, "投递类型")
                check(request is not None, "缺少待合成的回复")
                check(
                    keyword in item["text"] or keyword in request.facts(), "未命中 " + keyword
                )
                result = render(d.client, request, Event()) if request else None
                if local_fallback and (not result or not result[1]):
                    from xiaosong.audio import Audio

                    local = Audio(cfg)
                    line = result[0] if result else item["text"]
                    try:
                        result = (line, local.prepare_timer(line))
                    finally:
                        local.close()
                    print("LOCAL_TTS", case, flush=True)
                check(result and result[1] and result[1][:4] == b"RIFF", "合成失败")
                if not sample:
                    check(keyword in result[0], "称呼不符")
                print(
                    "OUT",
                    expected,
                    result[0],
                    len(result[1]),
                    round(time.monotonic() - started, 1),
                    flush=True,
                )
                token = item.get("id") or item.get("delivery_id")
                if token:
                    d.core.finish(token, True, now)
            if case in ("family", "direct"):
                check(
                    d.core.db.execute(
                        "SELECT count(*) FROM messages WHERE completed IS NULL"
                    ).fetchone()[0]
                    == 0,
                    "还有未读",
                )
                check(d.core.next_delivery(now) is None, "重复投递")
        finally:
            d.net.shutdown(wait=True)
            d.sound.shutdown(wait=True)
            d.core.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cloud",
        action="store_true",
        required=True,
        help="使用已配置的 MAP 账号，仅提交固定样例",
    )
    parser.add_argument("--case", choices=CASES, action="append")
    parser.add_argument(
        "--local-fallback",
        action="store_true",
        help="在空闲板上启用本机语音合成回退，需先退出小松",
    )
    args = parser.parse_args()
    failed = []
    for case in args.case or CASES:
        try:
            run(case, args.local_fallback)
            print("PASS", case, flush=True)
        except Exception as error:
            failed.append(case)
            print(
                "FAIL",
                case,
                type(error).__name__,
                str(error) if isinstance(error, AssertionError) else "",
                flush=True,
            )
    print("FAILED", failed, flush=True)
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
