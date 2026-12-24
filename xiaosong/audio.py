"""松果 CAM 的本地采样、备用转写、小松音包和可取消播报。"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import time
import wave
from collections import deque
from contextlib import contextmanager
from io import BytesIO
from threading import Event

RATE = 16000
FRAME_MS = 20
FRAME_BYTES = RATE * FRAME_MS // 1000 * 2
KWS_MODEL = "/root/models/am_3332_192_int8.mud"
TTS_MODEL = "/root/models/melotts/melotts-zh.mud"
ASR_MODEL = "/root/models/sensevoice-maixcam2/model.mud"


class AudioError(RuntimeError):
    """可供界面显示的设备故障，不携带用户说过的内容。"""


class DepartureStop(Event):
    """取消信号仍然有效。仅通知主线程这条提醒的首帧已经写入扬声器。"""

    def __init__(self, started):
        super().__init__()
        self.started = started


@contextmanager
def _driver(stage):
    try:
        yield
    except AudioError:
        raise
    except Exception as exc:
        raise AudioError(f"{stage}失败（{type(exc).__name__}）") from None


def _check(result, operation):
    # MaixPy 返回 maix.err.Err，部分固件也可能直接返回整数。
    if result is not None and getattr(result, "value", result) != 0:
        raise AudioError(f"{operation}失败")


def _trim_zero_tail(pcm: bytes, rate: int) -> bytes:
    """只裁去单声道 S16LE 末尾连续的全零帧，不按响度推测句末。"""
    used = len(pcm.rstrip(b"\x00"))
    if not used:
        raise AudioError("播报音频没有有效内容")
    # 末样本的高字节也可能为零，向下取整只计算完整的静音帧。
    silent = (len(pcm) - used) // 2
    # 固定引导音包保留了 150–313 毫秒的停顿，保持原有收音节奏。
    if silent * 1000 <= rate * 320:
        return pcm
    keep = (rate * 80 + 999) // 1000
    return pcm[: len(pcm) - 2 * (silent - keep)]


def _voiced(frame: bytes, threshold: int) -> bool:
    """20 ms 帧去掉直流偏置后，比较均方能量。板子为小端 ARM64。"""
    samples = memoryview(frame).cast("h")
    n = len(samples)
    return n * sum(x * x for x in samples) - sum(samples) ** 2 >= (threshold * n) ** 2


def followup_speech(pcm):
    """到信后允许用户只听提示。用板上已有的 WebRTC VAD 过滤短碰撞或背景底噪。"""
    if len(pcm) < FRAME_BYTES:
        return True  # 非完整帧交给原有解码器处理。
    try:
        import webrtcvad

        vad = webrtcvad.Vad(2)
        voiced = 0
        for pos in range(0, len(pcm) - FRAME_BYTES + 1, FRAME_BYTES):
            frame = pcm[pos : pos + FRAME_BYTES]
            if vad.is_speech(frame, RATE) and _voiced(frame, 150):
                voiced += 1
                if voiced >= 7:
                    return True
        return False
    except (ImportError, RuntimeError, ValueError, OSError):
        # 未安装可选组件的设备继续使用原有端点检测。
        return True


def _utterance(recorder, cancelled, stop, cfg):
    # 预留首字的轻辅音。此处的所有帧都来自唤醒后新开的 Recorder。
    lead = deque(maxlen=10)
    pending = bytearray()
    pcm = bytearray()
    consecutive = quiet = elapsed = 0
    threshold = int(cfg.get("vad_rms", 350))
    start_ms = int(cfg.get("start_timeout_ms", 4000))
    # 允许人名或时间后的自然停顿，场景可以单独设置判停时间。
    silence_ms = int(cfg.get("silence_ms", 1200))
    max_ms = int(cfg.get("max_record_ms", 12000))
    if not (0 < threshold < 32768 and start_ms > 0 and 0 < silence_ms < max_ms <= 60000):
        raise AudioError("录音时限或音量阈值无效")
    deadline = time.monotonic() + max_ms / 1000 + 1
    while not cancelled() and elapsed < max_ms and time.monotonic() < deadline:
        if len(pending) < FRAME_BYTES:
            data = recorder.record(FRAME_MS)
            if not data:
                stop.wait(0.005)
                continue
            pending.extend(data)
            if len(pending) < FRAME_BYTES:
                continue
        frame = bytes(pending[:FRAME_BYTES])
        del pending[:FRAME_BYTES]
        elapsed += FRAME_MS
        voiced = _voiced(frame, threshold)
        if not pcm:
            lead.append(frame)
            consecutive = consecutive + 1 if voiced else 0
            if consecutive >= 3:
                pcm.extend(b"".join(lead))
            elif elapsed >= start_ms:
                return None
        else:
            pcm.extend(frame)
            quiet = 0 if voiced else quiet + FRAME_MS
            if quiet >= silence_ms:
                return None if cancelled() else bytes(pcm)
    # 不把被打断或超长的半句话交给业务层。
    return None


def _phrases(text: str):
    """本地词典可能忽略阿拉伯数字。仅调整朗读副本，不改变留言原文。"""
    digits = "零一二三四五六七八九"

    def number(n):
        if n == 100:
            return "一百"
        if n < 10:
            return digits[n]
        return (digits[n // 10] if n >= 20 else "") + "十" + (digits[n % 10] if n % 10 else "")

    # 保留小数点语义，避免备用朗读把“18.5元”拆成两句话。
    text = re.sub(
        r"(?<![0-9.])([0-9]+)(?:\.([0-9]{1,2}))?(?=元|块钱?)",
        lambda m: (
            (number(int(m[1])) if len(m[1]) <= 2 else m[1]) + ("点" + m[2] if m[2] else "")
        ),
        text,
    )
    text = re.sub(r"(?<![0-9.])(100|[0-9]{1,2})%", lambda m: "百分之" + number(int(m[1])), text)
    text = re.sub(
        r"(?<![0-9])(?:100|[0-9]{1,2})(?=[月日号点分秒度]|公里)",
        lambda m: number(int(m[0])),
        text,
    )
    text = text.translate(str.maketrans("0123456789", digits))
    for phrase in re.findall(r"[^。，！？；,.!?;\n]+[。，！？；,.!?;]?", text):
        phrase = phrase.strip()
        for start in range(0, len(phrase), 48):
            chunk = phrase[start : start + 48]
            if any(ch.isalnum() for ch in chunk):
                yield chunk


def _recognize(model, pcm):
    """在短期子进程中使用 SDK，避免它为每一轮遗留心跳线程。"""
    from maix import sensevoice

    client = sensevoice.Sensevoice(model=model, url="http://127.0.0.1:12347", stream=False)
    try:
        client.start()
        if not client.is_ready(block=True):
            raise AudioError("SenseVoice 未就绪")
        result = client.refer(audio_data=pcm)
        return result.strip() if isinstance(result, str) else ""
    finally:
        client.stop()


def _service_state():
    state = subprocess.run(
        ["systemctl", "is-active", "sensevoice.service"],
        capture_output=True,
        timeout=3,
        check=False,
    )
    return state.stdout.strip()


class Audio:
    """只允许一个音频工作线程。其他线程可设置 stop 或调用 close()。"""

    def __init__(self, settings: dict):
        self.cfg = dict(settings.get("audio", {}))
        self.listening = Event()
        self.need_wake_voice = None
        self.buffer_retry = 0
        self.on_detected = None  # 命中关键词就保留本次录音，释放唤醒模型时不让自动播报插队。
        self.on_ready = None  # 注册检测器并丢弃启动阶段的旧帧后，通知上层可以开始唤醒。
        self.on_wake = None  # 可设为接收 stop 事件的同步提示音函数，录入时可临时清空。
        self._last_wake_scores = {}
        self._closed = Event()
        self.level = 1.0  # 仅衰减小松的播放副本，不动系统、麦克风或其他应用的音量。

    def _cancelled(self, stop):
        return self._closed.is_set() or stop.is_set()

    def close(self):
        self._closed.set()

    def _synthesizer(self):
        """旧接口禁止加载其他音色，避免旧配置绕开小松专属音包。"""
        raise AudioError("小松已停用备用语音合成器")

    def prewarm(self) -> bool:
        """静默检查小松的唤醒应答，既不占用 NPU，也不打开扬声器。"""
        if self._closed.is_set():
            return False
        from .starlight import fixed_clip

        return bool(fixed_clip(4)) and not self._closed.is_set()

    def wants_window(self):
        return bool(
            self.need_wake_voice
            and self.need_wake_voice()
            and time.monotonic() >= self.buffer_retry
        )

    def _wake(self, stop):
        from maix import app, nn

        phrases = self.cfg.get("wake_phrases", [self.cfg.get("wake_pinyin", "xiao3 song1")])
        settle = self.cfg.get("wake_settle_frames", 0)
        if (
            not isinstance(phrases, list)
            or not 1 <= len(phrases) <= 6
            or any(not isinstance(p, str) or not 1 <= len(p.split()) <= 6 for p in phrases)
        ):
            raise AudioError("唤醒词无效")
        if type(settle) is not int or settle < 0:
            raise AudioError("唤醒启动丢帧数应为非负整数")
        gates = self.cfg.get(
            "wake_thresholds", [self.cfg.get("wake_threshold", 0.55)] * len(phrases)
        )
        if not isinstance(gates, list) or len(gates) != len(phrases):
            raise AudioError("唤醒阈值数应与唤醒词数一致")
        try:
            gates = [float(value) for value in gates]
        except (TypeError, ValueError):
            raise AudioError("唤醒阈值无效") from None
        if not all(0 < gate <= 1 for gate in gates):
            raise AudioError("唤醒阈值应大于 0 且不超过 1")
        phrases = [" ".join(p.split()) for p in phrases]
        hits = {}
        frame_index = 0

        def callback(scores, count):
            # 麦克风重开时可能回放旧分数，按 run(1) 帧数丢弃，不能按回调次数计。
            if frame_index < settle or scores is None:
                return
            for i in range(min(count, len(scores), len(phrases))):
                score = scores[i]
                if score >= gates[i]:
                    hits[phrases[i]] = score

        speech = nn.Speech(self.cfg.get("kws_model", KWS_MODEL))
        try:
            _check(speech.init(nn.SpeechDevice.DEVICE_MIC), "打开唤醒麦克风")
            # 不合并异调近音词，降低“小宋”等造成的误触发。
            _check(speech.kws(phrases, gates, callback, False), "配置关键词")
            try:
                ready = self.on_ready
                if (
                    settle == 0
                    and ready is not None
                    and not self._cancelled(stop)
                    and not app.need_exit()
                ):
                    ready()
                while not self._cancelled(stop) and not app.need_exit():
                    frames = speech.run(1)
                    if self._cancelled(stop) or app.need_exit():
                        return False
                    if frames < 1:
                        raise AudioError("唤醒麦克风没有返回音频帧")
                    # 未启用启动丢帧时，兼容旧策略，只忽略首帧完全相同的历史分数。
                    if hits and (
                        frame_index > 0
                        or any(self._last_wake_scores.get(p) != s for p, s in hits.items())
                    ):
                        if self.on_detected:
                            self.on_detected()
                        self._last_wake_scores = hits.copy()
                        return True
                    frame_index += 1
                    hits.clear()
                    if frame_index == settle and ready is not None:
                        ready()
                        if self._cancelled(stop) or app.need_exit():
                            return False
                    if self.wants_window():
                        return False
                    # 板端 speech.run 会长时间持有 GIL。未命中时给视觉线程留出时间。
                    stop.wait(0.12)
            finally:
                speech.dec_deinit(nn.SpeechDecoder.DECODER_KWS)
        finally:
            # MaixCAM2 的 Speech 对象析构时释放麦克风，没有公开的 close()。
            del speech
        return False

    def wait_command(self, stop: Event) -> bytes | None:
        if self._cancelled(stop):
            return None
        if self.wants_window():
            from .speaker import warm_verifier
            from .wake import listen

            detected = False
            try:
                with warm_verifier() as match:
                    clip = listen(self, stop)
                    if clip is None or self._cancelled(stop):
                        return None
                    detected = True
                    if self.on_wake:
                        self.on_wake(stop, lambda cfg: match(cfg, clip))
                    del clip
            except Exception as exc:
                if detected:
                    raise AudioError("唤醒提示未完成") from exc
                logging.getLogger("xiaosong").warning("切换原生唤醒 %s", type(exc).__name__)
                self.buffer_retry = time.monotonic() + 120
            else:
                if self._cancelled(stop) or stop.wait(0.12):
                    return None
                return self._record(stop)
        with _driver("本地唤醒"):
            if not self._wake(stop):
                return None
        return self.capture(stop)

    def capture(self, stop: Event) -> bytes | None:
        """唤醒或显式按键后录一条指令，返回 16 kHz 单声道 S16LE 裸 PCM。"""
        if self._cancelled(stop):
            return None
        callback = self.on_wake
        if callback is not None:
            with _driver("唤醒提示音"):
                callback(stop)
            if self._cancelled(stop):
                return None
            stop.wait(0.12)  # 扬声器尾音消退后再打开收音，提示音不进入本轮语音。
            if self._cancelled(stop):
                return None
        return self._record(stop)

    def _record(self, stop):
        with _driver("指令录音"):
            from maix import audio

            recorder = audio.Recorder(sample_rate=RATE, channel=1, block=False)
            try:
                recorder.reset(True)
                self.listening.set()
                result = _utterance(recorder, lambda: self._cancelled(stop), stop, self.cfg)
            finally:
                self.listening.clear()
                recorder.reset(False)
                del recorder
            return None if self._cancelled(stop) else result

    def transcribe(self, pcm: bytes) -> str:
        """仅调用板端 SenseVoice。数据用管道传递，不创建录音文件。"""
        if self._closed.is_set() or not pcm:
            return ""
        if len(pcm) % 2 or len(pcm) > RATE * 2 * 60:
            raise AudioError("转写输入应为完整的单声道 16 位 PCM")
        with _driver("本地转写"):
            from maix import app

            if int(app.get_sys_config_kv("npu", "ai_isp", "0")):
                raise AudioError("当前启用了 AI ISP，SenseVoice 无法启动")
            if _service_state() != b"inactive":
                raise AudioError("SenseVoice 服务未处于空闲状态，请检查板端服务")
            model = self.cfg.get("asr_model", ASR_MODEL)
            timeout = int(self.cfg.get("asr_timeout", 65))
            if not 1 <= timeout <= 120:
                raise AudioError("本地转写超时参数应在 1 至 120 秒之间")
            # SDK 自带无界轮询和心跳，隔离生命周期并限制最长等待时间。
            env = dict(os.environ, no_proxy="*", NO_PROXY="*")
            try:
                run = subprocess.run(
                    [sys.executable, os.path.abspath(__file__), "--asr", model],
                    input=pcm,
                    capture_output=True,
                    timeout=timeout,
                    env=env,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                if _service_state() in (b"active", b"activating"):
                    subprocess.run(
                        ["systemctl", "stop", "sensevoice.service"],
                        timeout=5,
                        capture_output=True,
                        check=False,
                    )
                raise AudioError("本地转写超时") from None
            if run.returncode != 0:
                raise AudioError("本地转写失败，请核对模型文件和板端服务")
            if _service_state() != b"inactive":
                raise AudioError("本地转写服务尚未释放，请检查板端服务")
            for line in reversed(run.stdout.splitlines()):
                if line.startswith(b"XIAOSONG_ASR="):
                    return "" if self._closed.is_set() else json.loads(line.split(b"=", 1)[1])
            raise AudioError("本地转写没有返回结果")

    def _play(self, pcm, rate, stop):
        from maix import audio

        from .starlight import attenuate

        if self._cancelled(stop):
            return False
        if not pcm or len(pcm) % 2 or not 8000 <= rate <= 48000:
            raise AudioError("播放数据或采样率无效")
        if self.level == 0:
            return False  # 静音不视为留言已送达。
        pcm = attenuate(pcm, self.level)
        if self._cancelled(stop):
            return False
        player = audio.Player(sample_rate=rate, channel=1, block=False)
        complete = False
        try:
            period = player.period_size()
            capacity = player.get_remaining_frames()
            if period <= 0 or capacity < period or player.frame_size() != 2:
                raise AudioError("扬声器缓冲区不可用")
            # 板端消费线程按整周期读取。尾部补零，避免最后几个字被截断。
            pcm += bytes(-len(pcm) % (period * 2))
            step = min(capacity // period, max(1, rate // 50 // period)) * period * 2
            start = time.monotonic()
            deadline = start + len(pcm) / (2 * rate) + 2
            for offset in range(0, len(pcm), step):
                part = pcm[offset : offset + step]
                # 按音频时长分批投递，避免中途有人靠近时已预送大量正文。
                due = start + offset / (2 * rate)
                while time.monotonic() < due or player.get_remaining_frames() < len(part) // 2:
                    if self._cancelled(stop):
                        return False
                    if time.monotonic() > deadline:
                        raise AudioError("扬声器缓冲区写入超时")
                    stop.wait(0.003)
                if self._cancelled(stop):
                    return False
                _check(player.play(part), "播放音频")
                if offset == 0 and isinstance(stop, DepartureStop):
                    stop.started.set()
            while player.get_remaining_frames() < capacity:
                if self._cancelled(stop):
                    return False
                if time.monotonic() > deadline:
                    raise AudioError("扬声器缓冲区排空超时")
                stop.wait(0.005)
            # 软件环形缓冲清空后，硬件层可能还有一小段尚未播放。
            stop.wait(capacity / rate + 0.02)
            complete = not self._cancelled(stop)
            return complete
        finally:
            if not complete:
                player.reset(False)
            del player

    def _cue(self, text):
        """只返回文案完全一致的小松录音。缺少正文时由上层决定如何提示。"""
        if self._closed.is_set() or not isinstance(text, str) or not text:
            return None
        from .starlight import cue_for_text

        clip = cue_for_text(text)
        return None if self._closed.is_set() else clip

    def prepare_timer(self, text):
        return self._cue(text)

    def speak(self, text: str, stop: Event) -> bool:
        """仅播放匹配的小松提示音，缺音时不得报告正文播报成功。"""
        if self._cancelled(stop):
            return False
        clip = self._cue(text)
        return bool(clip) and not self._cancelled(stop) and self.play_wav(clip, stop)

    def play_wav(self, wav: bytes, stop: Event) -> bool:
        if self._cancelled(stop):
            return False
        with _driver("提示音播放"):
            with wave.open(BytesIO(wav), "rb") as src:
                if src.getnchannels() != 1 or src.getsampwidth() != 2:
                    raise AudioError("提示音请使用单声道 16 位 PCM WAV")
                pcm = src.readframes(src.getnframes())
                if len(pcm) != src.getnframes() * 2:
                    raise AudioError("提示音文件不完整")
                rate = src.getframerate()
                return self._play(_trim_zero_tail(pcm, rate), rate, stop)


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[1] == "--asr":
    transcript = _recognize(sys.argv[2], sys.stdin.buffer.read())
    print("\nXIAOSONG_ASR=" + json.dumps(transcript, ensure_ascii=True), flush=True)
    # 仅单次转写子进程走这里。SDK 已执行 stop()，避免常驻心跳拖慢解释器退出。
    os._exit(0)
