"""用本地合成音频检查唤醒和低电量提示，全程不打开麦克风或扬声器。"""

import argparse
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xiaosong.audio import KWS_MODEL, RATE, TTS_MODEL, _check, _phrases
from xiaosong.battery import INTERVAL, STABLE, BatteryMonitor, Reading
from xiaosong.settings import load

SAMPLES = ("小松", "你好小松", "小松小松", "今天天气怎么样", "小宋")


def synthesize(tts, phrase):
    pcm = tts.infer(phrase, output_pcm=True)
    if not pcm or len(pcm) % 2:
        raise RuntimeError("MeloTTS 未返回有效的 16 位音频")
    return pcm


def check_battery(tts, folder):
    now = 0
    reading = None
    monitor = BatteryMonitor(folder, lambda: reading)
    for level, percent, expected in ((1, 20, "方便时"), (2, 8, "尽快")):
        reading = Reading(percent, "Discharging", False)
        for _ in range(STABLE):
            now += INTERVAL
            monitor.poll(now)
        item = monitor.prepare(now)
        if (
            not item
            or not item["local_only"]
            or item["battery"] != (level, False)
            or f"{percent}%" not in item["text"]
            or expected not in item["text"]
        ):
            raise RuntimeError(f"{percent}% 离线提醒未通过")
        size = sum(len(synthesize(tts, part)) for part in _phrases(item["text"]))
        if not size:
            raise RuntimeError("低电量提醒没有生成音频")
        print("XS PASS battery", item["text"], size, "bytes", flush=True)
        monitor.finish(item["battery"], True, now)  # 仅在临时目录模拟完成。


def detect(nn, path, cfg):
    phrases = [" ".join(p.split()) for p in cfg["wake_phrases"]]
    gates = [float(g) for g in cfg["wake_thresholds"]]
    settle = cfg["wake_settle_frames"]
    if not phrases or len(phrases) != len(gates) or not all(0 < g <= 1 for g in gates):
        raise ValueError("请核对唤醒词和各词阈值")
    if type(settle) is not int or settle < 0:
        raise ValueError("唤醒启动丢帧数应为非负整数")
    scores = [0.0] * len(gates)
    frame = 0

    def callback(values, count):
        if frame < settle or values is None:
            return
        for i in range(min(count, len(values), len(scores))):
            scores[i] = max(scores[i], float(values[i]))

    wake = nn.Speech(cfg.get("kws_model", KWS_MODEL))
    try:
        _check(wake.init(nn.SpeechDevice.DEVICE_PCM, str(path)), "加载合成样本")
        _check(wake.kws(phrases, gates, callback, False), "配置关键词")
        try:
            # 丢帧与 Audio._wake 一致，按 run(1) 的调用次数计。
            for frame in range(1 + path.stat().st_size // 320):
                if wake.run(1) < 1:
                    break
        finally:
            wake.dec_deinit(nn.SpeechDecoder.DECODER_KWS)
    finally:
        del wake
    hits = [p for p, s, g in zip(phrases, scores, gates) if s >= g]
    return hits, [round(s, 5) for s in scores]


def detect_window(nn, path, cfg):
    """按实机步长送入合成 PCM，检查留言待收时的识别路径。"""
    from xiaosong.wake import STRIDE, WINDOW, detector, speech_recent

    data = bytes(WINDOW) + path.read_bytes() + bytes(STRIDE)
    with detector(nn, cfg) as model:
        for end in range(WINDOW + STRIDE, len(data) + 1, STRIDE):
            b = data[end - WINDOW : end]
            if speech_recent(b) and model.detect(b):
                return True
    return False


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--config")
    cli.add_argument("--inbox", action="store_true", help="使用未读留言的本地短窗唤醒路径")
    cli.add_argument("--battery", action="store_true", help="模拟 20%% 和 8%% 离线提醒")
    cli.add_argument("--extended", action="store_true", help="多测两种语速、日常句和近音词")
    args = cli.parse_args()
    import numpy as np
    from maix import nn

    cfg = load(args.config)["audio"]
    print(
        "XS KWS config",
        cfg["wake_phrases"],
        cfg["wake_thresholds"],
        "settle",
        cfg["wake_settle_frames"],
        flush=True,
    )
    with TemporaryDirectory() as folder:
        groups = [(float(cfg.get("tts_speed", 0.9)), SAMPLES, 1)]
        if args.extended:
            variants = (
                "小松。",
                "你好小松。",
                "小松小松。",
                "你好小宋。",
                "小孙。",
                "小宋。",
                "早上好。",
                "我们晚上六点回家。",
                "小林主人。",
                "你好小熊。",
                "大家记得带伞。",
                "笔记本在沙发上。",
            )
            groups.extend((speed, variants, 2) for speed in (0.9, 1.05))
        clips = []
        for speed, samples, seconds in groups:
            tts = nn.MeloTTS(model=cfg.get("tts_model", TTS_MODEL), speed=speed, language="zh")
            for phrase in samples:
                source = np.frombuffer(synthesize(tts, phrase), dtype="<i2")
                data = (
                    np.interp(
                        np.arange(0, len(source), tts.samplerate() / RATE),
                        np.arange(len(source)),
                        source,
                    )
                    .astype("<i2")
                    .tobytes()
                )
                path = Path(folder) / f"{len(clips)}.pcm"
                path.write_bytes(bytes(seconds * 2 * RATE) + data + bytes(2 * RATE))
                clips.append((phrase, path, speed, seconds))
            if args.battery and seconds == 1:
                check_battery(tts, folder)
            del tts
        for phrase, path, speed, seconds in clips:
            if args.inbox:
                print(
                    "XS INBOX",
                    phrase,
                    "hit",
                    detect_window(nn, path, cfg),
                    "speed",
                    speed,
                    "lead",
                    seconds,
                    flush=True,
                )
                continue
            hits, scores = detect(nn, path, cfg)
            print(
                "XS KWS",
                phrase,
                f"hit={bool(hits)}",
                "scores",
                scores,
                "matched",
                hits,
                "speed",
                speed,
                "lead",
                seconds,
                flush=True,
            )


if __name__ == "__main__":
    main()
