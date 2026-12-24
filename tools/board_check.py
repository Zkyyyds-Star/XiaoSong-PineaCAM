"""Run from the project root. No camera, microphone, loudspeaker or remote inference."""

import argparse
import sys
import time
from importlib import metadata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from xiaosong.audio import KWS_MODEL, TTS_MODEL, Audio
from xiaosong.settings import load


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--config")
    cli.add_argument("--speech", action="store_true", help="silent Chinese TTS -> ASR test")
    cli.add_argument("--vision", action="store_true", help="load detectors with a blank frame")
    args = cli.parse_args()
    cfg = load(args.config)
    from maix import app, image, nn

    print("SDK", metadata.version("MaixPy"), "ISP", app.get_sys_config_kv("npu", "ai_isp", "0"))
    if args.vision:
        face = nn.FaceRecognizer(
            detect_model="/root/models/yolov8n_face.mud",
            feature_model="/root/models/insghtface_webface_r50.mud",
            dual_buff=False,
        )
        people = nn.YOLO11(model="/root/models/yolo11n.mud", dual_buff=False)
        frame = image.Image(face.input_width(), face.input_height(), face.input_format())
        frame.draw_rect(0, 0, frame.width(), frame.height(), image.COLOR_BLACK, -1)
        assert not face.recognize(frame, 0.5, 0.45, 0.85, True)
        assert not people.detect(frame, conf_th=0.4, iou_th=0.45)
        print("XS PASS vision: blank frame")
        kws = nn.Speech(KWS_MODEL)
        print("XS PASS keyword model loaded")
        del kws
    if args.speech:
        import numpy as np

        start = time.monotonic()
        audio = Audio(cfg)
        tts = nn.MeloTTS(model=TTS_MODEL, speed=0.9, language="zh")
        spoken = "下次出门提醒我带充电器。"
        pcm = tts.infer(spoken, output_pcm=True)
        rate = tts.samplerate()
        assert pcm and rate > 0
        samples = np.frombuffer(pcm, dtype="<i2")
        sound = (
            np.interp(
                np.arange(0, len(samples), rate / 16000), np.arange(len(samples)), samples
            )
            .astype("<i2")
            .tobytes()
        )
        del tts
        print(
            "XS PASS TTS",
            rate,
            "Hz",
            len(pcm),
            "bytes",
            round(time.monotonic() - start, 2),
            "s",
        )
        stamp = time.monotonic()
        result = audio.transcribe(bytes(6400) + sound + bytes(16000))
        print("XS ASR", result, round(time.monotonic() - stamp, 2), "s")
        if "提醒" not in result or "充电器" not in result:
            raise RuntimeError("synthetic voice round trip did not preserve key words")
        print("XS PASS synthetic TTS -> ASR")


if __name__ == "__main__":
    main()
