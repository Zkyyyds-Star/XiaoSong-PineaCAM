"""板端 CAM++。只读本轮指令，登记片段不进云端，不保留音频。"""

import json
import math
import os
import subprocess
import sys
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Event
from time import sleep

from .audio import Audio, AudioError
from .settings import ROOT
from .starlight import CUES, fixed_clip
from .vision import _token, _unit, _write

MODEL = ROOT / ".local" / "campplus.onnx"
VERSION = "campplus-zh-en-advanced-16k-192"
SENTENCES = (
    "小松，明天早上提醒我带上钥匙。",
    "今天的天气很好，我准备出门了。",
    "请帮我记住，笔记本放在桌子上。",
)


def voice_path(cfg, member):
    return Path(cfg["data_dir"]) / "voices" / _token(cfg["scene"]) / (_token(member) + ".json")


def prompt(audio, cache, index, stop):
    if stop.is_set():
        return False
    data = fixed_clip(index, cache)
    if not data or stop.is_set():
        return False
    if hasattr(audio, "play_wav"):
        return audio.play_wav(data, stop)
    # 仅供不带 WAV 输出接口的文本适配器使用。设备缺音时不能切到另一种声音。
    return audio.speak(CUES[index], stop)


def _similar(a, b):
    if len(a) != len(b):
        raise ValueError("声纹维度不一致")
    return math.fsum(x * y for x, y in zip(a, b))


def _centroid(samples):
    return _unit(sum(column) for column in zip(*samples, strict=True))


def _load_profiles(cfg):
    profiles = {}
    for m in cfg["members"]:
        path = voice_path(cfg, m["id"])
        if not path.is_file():
            continue
        data = json.loads(path.read_text(encoding="utf8"))
        if data["version"] != VERSION or len(data["centroid"]) != 192:
            raise ValueError("请重新登记声纹")
        profiles[m["id"]] = _unit(data["centroid"])
    return profiles


def _identify(vector, profiles, threshold, margin):
    scores = sorted(((_similar(vector, x), key) for key, x in profiles.items()), reverse=True)
    if (
        not scores
        or scores[0][0] < threshold
        or (len(scores) > 1 and scores[0][0] - scores[1][0] < margin)
    ):
        return None
    return scores[0][1]


def _features(pcm):
    import kaldi_native_fbank as knf
    import numpy as np

    if not pcm or len(pcm) % 2 or len(pcm) > 32000 * 60:
        raise ValueError("音频无效")
    signal = np.frombuffer(pcm, dtype="<i2").astype("float32")
    frames = signal[: len(signal) // 320 * 320].reshape(-1, 320)
    power = frames.std(axis=1)
    active = np.flatnonzero(power >= 210)
    if len(active) < 24 or active[-1] - active[0] < 40:
        raise ValueError("语音过短，请完整说一句话")
    begin = max(0, int(active[0]) - 6) * 320
    end = min(int(active[-1]) + 8, begin // 320 + 300) * 320
    signal = signal[begin:end] / np.float32(32768)
    opts = knf.FbankOptions()
    opts.frame_opts.samp_freq = 16000
    opts.frame_opts.dither = 0.0
    opts.frame_opts.snip_edges = True
    opts.mel_opts.num_bins = 80
    fb = knf.OnlineFbank(opts)
    fb.accept_waveform(16000, signal.tolist())
    fb.input_finished()
    x = np.stack([fb.get_frame(i) for i in range(fb.num_frames_ready)])
    x -= x.mean(axis=0, keepdims=True)
    return x[None, :, :].astype(np.float32)


def _encoder():
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    opts.inter_op_num_threads = 1
    opts.enable_cpu_mem_arena = False
    opts.enable_mem_pattern = False
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
    session = ort.InferenceSession(str(MODEL), opts, providers=["CPUExecutionProvider"])

    def embed(pcm):
        vector = session.run(None, {"x": _features(pcm)})[0][0]
        if len(vector) != 192:
            raise ValueError("声纹模型不匹配")
        return _unit(vector)

    return embed


def identify(cfg, pcm):
    speaker = cfg.get("speaker", {})
    if not speaker.get("enabled", True) or not MODEL.is_file():
        return None
    profiles = _load_profiles(cfg)
    if not profiles:
        return None
    # 在短期 CPU 进程运行。与本地转写串行，避免两套模型同时驻留。
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "xiaosong.speaker", "--embed"],
        input=pcm,
        cwd=ROOT,
        capture_output=True,
        timeout=16,
        check=False,
        env=dict(os.environ, OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="2"),
    )
    if proc.returncode:
        return None
    return _match_output(speaker, profiles, proc.stdout)


def _match_output(speaker, profiles, output):
    vector = _unit(json.loads(output))
    gate = float(speaker.get("threshold", 0.52))
    margin = float(speaker.get("margin", 0.09))
    if not (0.0 < gate < 1 and 0.0 < margin < 1):
        raise ValueError("声纹阈值配置无效")
    return _identify(vector, profiles, gate, margin)


@contextmanager
def warm_verifier():
    """只在有未读时预热本地 CPU 子进程，至多接收一段热词，只能用于到信提示。"""
    with subprocess.Popen(
        [sys.executable, "-B", "-m", "xiaosong.speaker", "--wake-embed"],
        cwd=ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=dict(os.environ, OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="2"),
    ) as proc:

        def match(cfg, pcm):
            speaker = cfg.get("speaker", {})
            if not speaker.get("enabled", True) or not pcm or len(pcm) > 32000 * 3:
                return None
            output, _ = proc.communicate(input=pcm, timeout=6)
            if proc.returncode:
                return None
            return _match_output(speaker, _load_profiles(cfg), output)

        try:
            yield match
        finally:
            if proc.poll() is None:
                proc.kill()


def _save(cfg, member, samples):
    if member not in {m["id"] for m in cfg["members"]} or len(samples) != 3:
        raise ValueError("登记信息不完整")
    if any(len(v) != 192 for v in samples) or any(
        _similar(x, y) < 0.45 for i, x in enumerate(samples) for y in samples[:i]
    ):
        raise ValueError("三次声音不一致")
    centroid = _centroid(samples)
    others = _load_profiles(cfg)
    if any(_similar(centroid, v) >= 0.52 for key, v in others.items() if key != member):
        raise ValueError("已登记为其他成员")
    _write(
        voice_path(cfg, member),
        json.dumps({"version": VERSION, "centroid": centroid}, allow_nan=False).encode(),
    )


def enroll_voice(cfg, member):
    from maix import app, display, image, touchscreen

    from .menu import _Panel

    name = next(m["name"] for m in cfg["members"] if m["id"] == member)
    cache = Path(cfg["data_dir"]) / "prompts"
    stop = Event()
    with (
        closing(display.Display()) as disp,
        closing(touchscreen.TouchScreen()) as touch,
        closing(Audio(cfg)) as audio,
    ):
        panel = _Panel(disp, image, cfg)

        def draw(title, lines, button=""):
            panel.begin(title)
            for i, line in enumerate(lines):
                panel.label(
                    30,
                    110 + i * 54,
                    line,
                    panel.text if i else panel.gold,
                    27 if len(line) < 20 else 23,
                )
            if button:
                panel.button("start", 28, 365, 584, 88, panel.mint)
                panel.label(160, 388, button, panel.bg, 32)
            disp.show(panel.canvas)

        def say(index):
            try:
                return prompt(audio, cache, index, stop)
            except AudioError:
                return False

        if not MODEL.is_file():
            draw("声纹模型未安装", ["请先安装 CAM++ 模型", "也可以返回，选择录入人脸"])
            sleep(4)
            return False
        replacement = voice_path(cfg, member).is_file()
        draw(
            "登记声纹",
            [
                cfg["scene_name"] + "  ·  " + name[:10],
                "安静环境，请跟读三句话",
                "只在本机保存声纹特征",
                "不保存原音，录入时不上云",
            ],
            "替换原声纹" if replacement else "开始录入声纹",
        )
        say(8)
        if panel.pick(touch, app) != "start":
            return False
        draw("正在准备", ["请靠近麦克风，稍后跟读", "每句话等屏幕显示“请读”再说"])
        embed = _encoder()
        samples = []

        def cancelled():
            if stop.is_set():
                return True
            x, y, pressed = touch.read()
            if app.need_exit() or (
                pressed and x >= panel.point(480, 0)[0] and y < panel.point(0, 95)[1]
            ):
                stop.set()
            return stop.is_set()

        class Cancel:
            def is_set(self):
                return cancelled()

            def wait(self, delay):
                sleep(delay)
                return self.is_set()

        for i, words in enumerate(SENTENCES):
            for retry in range(3):
                if cancelled():
                    return False
                draw("先听小松读", ["第 %d 句  /  3" % (i + 1), words, "等我读完再说"])
                say(9 + i)
                if cancelled():
                    return False
                sleep(0.16)
                draw("请读", ["第 %d 句  /  3" % (i + 1), words, "读完请停顿一秒"])
                # 录入独立于唤醒和云端转写，取消不产生任何写入。
                try:
                    pcm = audio.capture(Cancel())
                    if not pcm:
                        raise ValueError("没有收到声音")
                    draw("正在核对", ["第 %d 句  /  3" % (i + 1), "已收到，请稍等"])
                    vector = embed(pcm)
                    del pcm
                    if any(_similar(vector, v) < 0.45 for v in samples):
                        raise ValueError("声音不一致")
                    samples.append(vector)
                    break
                except (ValueError, AudioError):
                    if cancelled():
                        return False
                    draw("请再读一次", ["请保持距离，等我读完后跟读"])
                    if retry < 2:
                        say(13)
            else:
                say(17)
                return False
        if cancelled():
            return False
        try:
            _save(cfg, member, samples)
        except ValueError:
            draw("没有保存", ["声音不一致或已登记到其他成员", "请返回后核对姓名再试"])
            say(17)
            return False
        draw("声纹已录好", [name[:10], "三次核对完成，原音未保存", "返回后点“启动小松”"])
        say(12)
        return True


if __name__ == "__main__" and sys.argv[1:] in (["--embed"], ["--wake-embed"]):
    try:
        encoder = _encoder()
        data = sys.stdin.buffer.read(32000 * (3 if sys.argv[1] == "--wake-embed" else 60) + 1)
        print(json.dumps(encoder(data), allow_nan=False))
    except ValueError:
        sys.exit(2)
