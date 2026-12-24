"""只使用内置虚构样例验证 MAP 和语音，不开麦克风、相机或扬声器。"""

import io
import sys
import time
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xiaosong.cloud import GENERIC, MapClient
from xiaosong.settings import load


def main():
    import numpy as np

    m = MapClient(load())
    start = time.monotonic()
    result = m.extract("给姐姐留言，钥匙在鞋柜里")
    print("XS chat", result, round(time.monotonic() - start, 2))
    start = time.monotonic()
    wav = m.generic_wav(GENERIC[0])
    with wave.open(io.BytesIO(wav), "rb") as f:
        assert f.getsampwidth() == 2 and f.getnchannels() == 1
        x = np.frombuffer(f.readframes(f.getnframes()), dtype="<i2")
        rate = f.getframerate()
        print("XS VoxCPM2", len(x), rate, round(time.monotonic() - start, 2))
        pcm = (
            np.interp(np.arange(0, len(x), rate / 16000), np.arange(len(x)), x)
            .astype("<i2")
            .tobytes()
        )
    # 只测试固定的合成指令，不打开麦克风，不发送个人录音。
    from maix import nn

    from xiaosong.audio import TTS_MODEL

    voice = nn.MeloTTS(model=TTS_MODEL, speed=1.05, language="zh")
    samples = np.frombuffer(
        voice.infer("下次出门提醒我带充电器。", output_pcm=True), dtype="<i2"
    )
    pcm = (
        np.interp(
            np.arange(0, len(samples), voice.samplerate() / 16000),
            np.arange(len(samples)),
            samples,
        )
        .astype("<i2")
        .tobytes()
    )
    del voice
    start = time.monotonic()
    transcript = m.transcribe(pcm)
    print("XS realtime", transcript, round(time.monotonic() - start, 2))
    from xiaosong.intent import Interpreter

    action = Interpreter(load()).parse(transcript, time.time())
    assert (
        action["action"] == "remind"
        and action["when"] == "return"
        and "充电器" in action["text"]
    )
    print("XS PASS simulated voice command")


if __name__ == "__main__":
    main()
