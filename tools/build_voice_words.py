"""在板上用原有 VoxCPM2 参考音生成固定词表，不读成员信息或业务数据库。"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import sys
import time
import wave

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xiaosong.cloud import MapClient
from xiaosong.settings import load
from xiaosong.starlight import voice_reference, REFERENCE_SHA256, tune_wav
from xiaosong.voice_words import PHRASES, SCRIPT, WORDS

RATE = 44100


def last_word(x):
    # 单字裸读时可能只有底噪。用固定前导形成自然停顿，要求两段都清晰可分。
    width = RATE // 100
    blocks = x[: len(x) // width * width].reshape(-1, width)
    energy = np.sqrt(np.mean(blocks**2, axis=1))
    voiced = np.flatnonzero(energy > max(110, energy.max() * 0.018))
    splits = np.flatnonzero(np.diff(voiced) >= 16)
    if len(splits) != 1:
        raise ValueError("未找到独立的词段")
    gap = splits[0]
    left, right = voiced[gap], voiced[gap + 1]
    if left - voiced[0] < 24 or voiced[-1] - right < 10:
        raise ValueError("词段过短")
    return x[(left + right) // 2 * width:]


def normalize(raw, index, carrier=False):
    with wave.open(io.BytesIO(raw)) as src:
        if src.getnchannels() != 1 or src.getsampwidth() != 2:
            raise ValueError("音频格式无效")
        x = np.frombuffer(src.readframes(src.getnframes()), dtype="<i2").astype(float)
        sr = src.getframerate()
    if sr != RATE:
        x = np.interp(np.arange(0, len(x), sr / RATE), np.arange(len(x)), x)
    if carrier:
        x = last_word(x)
    peak = np.max(np.abs(x))
    if peak < 700:
        raise ValueError("音量过低")
    # 只剪去首尾静音，保留辅音余量，绝不依据基频变速。
    active = np.flatnonzero(np.abs(x) > max(60, peak * 0.008))
    x = x[max(0, active[0] - 2205):active[-1] + 3528]
    duration = len(x) / RATE
    token = len(PHRASES) <= index < len(PHRASES) + len(WORDS)
    limit = 0.94 + 0.36 * (len(SCRIPT[index])-2) if token else 9
    if not 0.14 < duration < limit:
        raise ValueError("音长异常 %.2f" % duration)
    gain = min(28400 / peak, 3250 / max(1, np.sqrt(np.mean(x**2))))
    out = io.BytesIO()
    with wave.open(out, "wb") as dest:
        dest.setparams((1, 2, RATE, 0, "NONE", ""))
        dest.writeframes((x * gain).astype("<i2").tobytes())
    return tune_wav(out.getvalue(), text=SCRIPT[index])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--only", type=int, nargs="+")
    args = parser.parse_args()
    root = args.output.resolve()
    if not voice_reference() or root == Path(__file__).resolve().parents[1] / "assets" / "words":
        raise ValueError("必须使用已验证的参考音和独立审核目录")
    root.mkdir(exist_ok=True, parents=True)
    client = MapClient(load())
    entries = []
    errors = 0
    for i, line in enumerate(SCRIPT):
        file = root / f"w{i:02d}.wav"
        if (args.only and i in args.only) or (not args.only and not file.exists()):
            for attempt in range(3):
                if attempt:
                    time.sleep(2 * attempt)
                try:
                    token = len(PHRASES) <= i < len(PHRASES) + len(WORDS)
                    carrier = token and (len(line) == 2 or attempt < 2)
                    prefix = ("请听，", "数字，", "请听好，") if line == "一。" else ("请听，", "请注意，", "请听好，")
                    fixed = (prefix[attempt] if carrier else "") + line
                    clip = normalize(client._synthesize(fixed, timeout=16, star=True), i, carrier)
                    file.write_bytes(clip)
                    print(i, line, round((len(clip)-44)/88200, 2), flush=True)
                    errors = 0
                    break
                except Exception as exc:
                    print(i, type(exc).__name__, str(exc)[:30] if type(exc) is ValueError else "", flush=True)
            else:
                errors += 1
                if errors >= 3:
                    raise SystemExit("连续失败，暂停")
            time.sleep(0.45)
        if file.is_file():
            raw = file.read_bytes()
            try:
                tune_wav(raw, text=line)
            except ValueError:
                print(i, "现有词段未通过检查", flush=True)
                continue
            entries.append(dict(index=i, text=line, sha256=hashlib.sha256(raw).hexdigest()))
    if len(entries) != len(SCRIPT):
        raise SystemExit(f"不完整 {len(entries)}/{len(SCRIPT)}")
    manifest = json.dumps(dict(reference=REFERENCE_SHA256, clips=entries), ensure_ascii=False, indent=2)
    (root / "manifest.json").write_bytes(manifest.encode("utf8"))
    print("verified count", len(entries), hashlib.sha256(manifest.encode("utf8")).hexdigest())


if __name__ == "__main__":
    main()
