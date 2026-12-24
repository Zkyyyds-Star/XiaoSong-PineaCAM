"""用固定的虚构精灵参考声合成公开提示，或从本地已审核的公共 WAV 重建包。"""

import argparse
import io
import json
import sys
import time
import wave
from hashlib import sha256
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xiaosong.cloud import MapClient
from xiaosong.settings import load
from xiaosong.starlight import CUES, PACK, ROOT, cue_name, voice_reference

SAMPLES = (
    "姐姐提醒你，出门记得带伞哦。",
    "时间到啦，喝口水，歇一歇吧。",
    "大家，今晚六点开饭。比平时提前了一个小时。",
)
RATE = 44100


def pcm(raw):
    with wave.open(io.BytesIO(raw), "rb") as f:
        assert f.getsampwidth() == 2 and f.getnchannels() == 1
        src = np.frombuffer(f.readframes(f.getnframes()), dtype="<i2")
        rate = f.getframerate()
    if not 0.25 <= len(src) / rate <= 13:
        raise ValueError("请复核音长")
    out = np.interp(np.arange(0, len(src), rate / RATE), np.arange(len(src)), src)
    rms = np.sqrt(np.mean(out**2))
    peak = np.max(np.abs(out))
    if peak < 600:
        raise ValueError("信号过弱")
    gain = min(28900 / peak, max(10000 / peak, 2900 / max(1, rms)))
    return bytes(2 * 1323) + (gain * out).astype("<i2").tobytes() + bytes(2 * 6615)


def dump(path, data):
    with wave.open(str(path), "wb") as f:
        f.setparams((1, 2, RATE, 0, "NONE", ""))
        f.writeframes(data)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    arg = cli.add_mutually_exclusive_group(required=True)
    arg.add_argument(
        "--synthesize-public",
        action="store_true",
        help="调用已配置的 MAP，仅发送本脚本的公共台词和已核准的合成参考音",
    )
    arg.add_argument("--import-dir", type=Path, help="使用已生成的公开试音，离线构建")
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--samples", type=Path)
    args = cli.parse_args()
    if not voice_reference():
        raise ValueError("精灵参考文件缺失或校验失败")
    if args.output.resolve() == ROOT.resolve() and any(ROOT.glob("*.wav")):
        raise ValueError("请先导出到新的审核目录")
    args.output.mkdir(parents=True, exist_ok=True)
    names = (
        "到信与唤醒连听",
        "新留言提示",
        "唤醒回应",
        "转告示例",
        "提醒示例",
        "全家通知示例",
        "触屏引导",
    )
    records = []
    tracks = []
    client = MapClient(load()) if args.synthesize_public else None
    for i, text in enumerate(CUES + (SAMPLES if args.samples else ())):
        if client:
            if i:
                time.sleep(1.5)
            raw = client._synthesize(text, timeout=18, star=True)
        else:
            raw = (args.import_dir / f"try{i}.wav").read_bytes()
        data = pcm(raw)
        tracks.append(data)
        if i >= len(CUES):
            continue
        dest = args.output / cue_name(i)
        dump(dest, data)
        records.append(
            dict(
                number=i,
                text=text,
                filename=dest.name,
                sha256=sha256(dest.read_bytes()).hexdigest(),
                duration=round(len(data) / 2 / RATE, 2),
            )
        )
    info = dict(
        version=PACK, source="MAP VoxCPM2 / synthetic star fairy", rate=RATE, cues=records
    )
    (args.output / "manifest.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
    if args.samples:
        args.samples.mkdir(parents=True, exist_ok=True)
        for i, idx in enumerate((None, 0, 4, 39, 40, 41, 29)):
            dump(
                args.samples / f"{i:02}-{names[i]}.wav",
                tracks[idx] if idx is not None else tracks[0] + tracks[4],
            )
    print("已导出", len(records), "条提示")


if __name__ == "__main__":
    main()
