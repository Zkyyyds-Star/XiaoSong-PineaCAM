"""只有未读且启用声纹时，短时保留本机唤醒词，用于无正文的到信提示。"""

import os
import time
from contextlib import contextmanager

from .audio import FRAME_BYTES, FRAME_MS, KWS_MODEL, RATE, AudioError, _check, _voiced

# MaixCAM2 cnnctc_3332_192 每步 768 ms。首两步仅建立上下文。
STEP = RATE * 2 * 768 // 1000
WINDOW = STEP * 4
STRIDE = STEP // 2


class WindowKWS:
    """SDK 的麦克风模式只给分数。以匿名内存中的 PCM 窗口喂同一模型。"""

    def __init__(self, nn, cfg, fd):
        self.nn = nn
        self.fd = fd
        self.path = f"/proc/self/fd/{fd}"
        self.gates = cfg["wake_thresholds"]
        self.settle = cfg.get("wake_settle_frames", 2)
        self.phrases = cfg["wake_phrases"]
        if (
            not 1 <= len(self.phrases) <= 6
            or len(self.gates) != len(self.phrases)
            or not all(0 < v <= 1 for v in self.gates)
            or not 0 <= self.settle < 4
        ):
            raise AudioError("请检查本机唤醒配置")
        self.step = 0
        self.hit = False
        self.speech = nn.Speech(cfg.get("kws_model", KWS_MODEL))
        os.ftruncate(fd, WINDOW)
        _check(self.speech.init(nn.SpeechDevice.DEVICE_PCM, self.path), "打开本机唤醒窗口")
        _check(self.speech.kws(self.phrases, self.gates, self.score, False), "配置唤醒词")

    def score(self, scores, count):
        if self.step < self.settle or scores is None:
            return
        self.hit |= any(
            scores[i] >= self.gates[i] for i in range(min(count, len(scores), len(self.gates)))
        )

    def detect(self, data):
        if len(data) != WINDOW or os.pwrite(self.fd, data, 0) != WINDOW:
            raise AudioError("唤醒窗口长度无效")
        self.step = 0
        self.hit = False
        self.speech.clear()
        _check(
            self.speech.devive(self.nn.SpeechDevice.DEVICE_PCM, self.path), "刷新本机唤醒窗口"
        )
        for self.step in range(4):
            if self.speech.run(1) < 1:
                raise AudioError("未取得完整唤醒帧")
        # SDK 已读完本轮窗口，静音或待机时不留上一个问题的输入。
        os.ftruncate(self.fd, 0)
        return self.hit

    def close(self):
        try:
            self.speech.dec_deinit(self.nn.SpeechDecoder.DECODER_KWS)
        finally:
            self.speech = None


@contextmanager
def detector(nn, cfg):
    fd = os.memfd_create("xiaosong-kws")
    try:
        model = WindowKWS(nn, cfg, fd)
        try:
            if model.speech.frame_time() != 768:
                raise AudioError("当前唤醒模型不适用短窗输入")
            yield model
        finally:
            model.close()
    finally:
        os.close(fd)


def speech_recent(data):
    # 静音时跳过推理。留足尾音和前一个音节，不把过去窗口反复当作新命中。
    return any(
        _voiced(data[end - FRAME_BYTES : end], 120)
        for end in range(len(data), len(data) - STRIDE * 2, -FRAME_BYTES)
    )


def listen(owner, stop):
    from maix import app, audio, nn

    with detector(nn, owner.cfg) as model:
        mic = audio.Recorder(sample_rate=RATE, channel=1, block=False)
        try:
            mic.reset(True)
            pcm = bytearray(WINDOW)
            available = 0
            last = time.monotonic()
            if owner.on_ready:
                owner.on_ready()
            while (
                not owner._cancelled(stop) and not app.need_exit() and owner.need_wake_voice()
            ):
                raw = mic.record(FRAME_MS)
                if not raw:
                    if time.monotonic() - last > 2:
                        raise AudioError("唤醒麦克风无数据")
                    stop.wait(0.005)
                    continue
                last = time.monotonic()
                pcm.extend(raw)
                available += len(raw)
                if available < STRIDE:
                    continue
                available = 0
                del pcm[:-WINDOW]
                if speech_recent(pcm) and model.detect(pcm) and not owner._cancelled(stop):
                    if owner.on_detected:
                        owner.on_detected()
                    # 只将最近三个模型帧交给本机 CAM++。不能作为本次指令。
                    return bytes(pcm[-3 * STEP :])
        finally:
            mic.reset(False)
            del mic
    return None
