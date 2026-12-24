"""星光小松。只读取随版本分发的公共语音，动态音频仅在内存中调整。"""

from __future__ import annotations

import json
import wave
from array import array
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path

from .cloud import GENERIC
from .wording import PROMPTS

ROOT = Path(__file__).resolve().parents[1] / "assets" / "voice"
PACK = "starlight-v2"
# 规范化换行后固定本版清单，防止替换文件和清单后混入其他声音。
MANIFEST_SHA256 = "0cc5e27db19f3bc6f61c058cb7695cb556a41917e4b28ba2eeec6a1be687e092"
REFERENCE_SHA256 = "205948d4ba87f2d4d54b7b4fa83da3cc9074082b047e2218a0bfb6c618f77767"


def voice_reference():
    """只能选用本项目合成的公开角色声音。不接受自定义路径、录音或登记模板。"""
    path = ROOT.parent / "star" / "voice-reference.wav"
    try:
        stat = path.stat()
        if not 44 < stat.st_size <= 1_600_000:
            return None
        return _reference(path, stat.st_mtime_ns, stat.st_size)
    except (OSError, ValueError):
        return None


@lru_cache(maxsize=1)
def _reference(path, modified_ns, size):
    from base64 import b64encode

    raw = path.read_bytes()
    if len(raw) != size or sha256(raw).hexdigest() != REFERENCE_SHA256:
        raise ValueError("小松参考音不匹配")
    return "data:audio/wav;base64," + b64encode(raw).decode("ascii")


# 先保留 0.5 版的所有编号。替代文案只存在本机，不扩大云端白名单。
CUES = tuple(PROMPTS.get(i, line) for i, line in enumerate(GENERIC)) + (
    "请说要留的话。",
    "请说想告诉大家的事。",
    "想提醒什么呢？请说。",
    "请说时间和要提醒的事。",
    "请说要查的物品名称。",
    "请说你想查的内容。",
    "请说要记下的个人备忘。",
    "请说要记住的物品和位置。",
    "请说要公开的资料，密码请单独设置。",
    "请用登记的声音说，我要使用小松。",
)
_INDEX = {line: i for i, line in enumerate(CUES)}


def cue_name(index):
    """文案或版本改变时不再误播上一版的同编号文件。"""
    key = sha256((PACK + CUES[index]).encode("utf8")).hexdigest()[:12]
    return f"p{index:02d}-{key}.wav"


@lru_cache(maxsize=1)
def _cue_hashes(manifest, modified_ns):
    text = manifest.read_text(encoding="utf8")
    if sha256(text.encode("utf8")).hexdigest() != MANIFEST_SHA256:
        raise ValueError("星光提示音清单不匹配")
    info = json.loads(text)
    if info["version"] != PACK or len(info["cues"]) != len(CUES):
        raise ValueError("星光提示音版本不匹配")
    for i, item in enumerate(info["cues"]):
        if item["number"] != i or item["filename"] != cue_name(i) or item["text"] != CUES[i]:
            raise ValueError("星光提示音文案不匹配")
    return tuple(item["sha256"] for item in info["cues"])


@lru_cache(maxsize=8)
def _clip(path, expected, modified_ns):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError("星光提示音内容不匹配")
    with wave.open(BytesIO(raw), "rb") as stream:
        size = stream.getnframes()
        if (
            stream.getframerate() != 44100
            or stream.getsampwidth() != 2
            or stream.getnchannels() != 1
            or not 1000 < size < len(raw) // 2
            or len(stream.readframes(size)) != size * 2
        ):
            raise ValueError("公共语音文件已损坏")
    return raw


def fixed_clip(index, cache=None):
    if type(index) is not int or not 0 <= index < len(CUES):
        return None
    manifest = ROOT / "manifest.json"
    try:
        stat = manifest.stat()
        if not 0 < stat.st_size <= 65536:
            return None
        expected = _cue_hashes(manifest, stat.st_mtime_ns)[index]
    except (OSError, ValueError):
        return None
    roots = [ROOT]
    if cache is not None:
        roots.append(Path(cache) / PACK)
    for directory in roots:
        try:
            path = directory / cue_name(index)
            stat = path.stat()
            if 44 < stat.st_size <= 1_600_000:
                return _clip(path, expected, stat.st_mtime_ns)
        except (OSError, ValueError, EOFError, wave.Error):
            continue
    return None


def cue_for_text(text):
    # 不对任意输入做缓存、持久化、模糊匹配或带参数的文件查询。
    index = _INDEX.get(text)
    return fixed_clip(index) if index is not None else None


def attenuate(pcm, level):
    """在小松的单次播放内调低振幅，保持设备音量和其它程序不变。"""
    if isinstance(level, bool) or not isinstance(level, (float, int)) or not 0 <= level < 1:
        return pcm
    if level == 0:
        return bytes(len(pcm))
    try:
        import numpy as np
    except ImportError:
        return array("h", (round(v * level) for v in memoryview(pcm).cast("h"))).tobytes()
    return (np.frombuffer(pcm, dtype="<i2") * np.float32(level)).astype("<i2").tobytes()


def tune(pcm, rate, *, fixed=False):
    """只限幅，不根据句长或音高变速。保留旧播放接口的采样率与固定音参数。"""
    if not pcm or len(pcm) % 2:
        return pcm
    try:
        import numpy as np
    except ImportError:
        peak = max(map(abs, memoryview(pcm).cast("h")))
    else:
        samples = np.frombuffer(pcm, dtype="<i2")
        peak = max(int(samples.max()), -int(samples.min()))
    return attenuate(pcm, 30000 / peak) if peak > 30000 else pcm


def _pitch(samples, rate, np):
    """抽查最多 72 帧的基频中位数。证据不足时放行，绝不据此变调。"""
    step = max(1, rate // 8000)
    sr = rate / step
    width = round(sr * 0.045)
    count = min(72, int(len(samples) / rate / 0.025))
    if count < 8:
        return None
    offsets = np.linspace(0, len(samples) - width * step, count, dtype=np.int32)
    frames = samples[offsets[:, None] + np.arange(width * step)]
    frames = frames.reshape(count, width, step).mean(axis=2)
    frames -= frames.mean(axis=1, keepdims=True)
    energy = np.sum(frames**2, axis=1)
    frames = frames[energy > max(width * 200**2, energy.max() * 0.035)]
    if len(frames) < 8:
        return None
    # 对两个重叠区间的能量分别归一化，避免长周期因取样少被低估。
    start, end = round(sr / 630), round(sr / 70)
    size = 1 << (width + end).bit_length()
    spectrum = np.fft.rfft(frames, n=size, axis=1)
    corr = np.fft.irfft(np.abs(spectrum) ** 2, n=size, axis=1)[:, : end + 1]
    sums = np.pad(np.cumsum(frames**2, axis=1), ((0, 0), (1, 0)))
    left = sums[:, -1 : -end - 2 : -1]
    right = sums[:, -1:] - sums[:, : end + 1]
    corr /= np.sqrt(np.maximum(left * right, 1))
    peaks = (corr[:, 1:-1] > corr[:, :-2]) & (corr[:, 1:-1] >= corr[:, 2:])
    peaks[:, : start - 1] = False
    peaks &= corr[:, 1:-1] >= np.maximum(0.55, 0.90 * corr[:, start:].max(axis=1, keepdims=True))
    periods = 1 + peaks[peaks.any(axis=1)].argmax(axis=1)
    if len(periods) < max(8, count // 4):
        return None
    return float(np.median(sr / periods))


def _check_reply(pcm, rate, text):
    """只对准备外放的动态回复做粗筛。听写、登记和录音不进入这里。"""
    duration = len(pcm) / (2 * rate)
    han = sum("\u3400" <= ch <= "\u9fff" for ch in text)
    # 数字和单位可能展开成多字。只按汉字估计最短时长，按全文放宽最长时长。
    if duration < 0.20 or duration > 2.0 + len(text) * 0.8:
        raise ValueError("回复时长异常")
    try:
        import numpy as np
    except ImportError:
        samples = memoryview(pcm).cast("h")
        first, last, active = len(samples), 0, 0
        span = max(samples) - min(samples)
        for i, v in enumerate(samples):
            if abs(v) >= 200:
                first = min(first, i)
                last = i
                active += 1
        pitch = None
    else:
        samples = np.frombuffer(pcm, dtype="<i2")
        audible = (samples >= 200) | (samples <= -200)
        span = int(samples.max()) - int(samples.min())
        active = np.count_nonzero(audible)
        first = int(audible.argmax())
        last = len(samples) - 1 - int(audible[::-1].argmax())
        pitch = _pitch(samples[first : last + 1], rate, np) if active else None
    # 39 段正式提示的有效语速约为每秒 4–7 个汉字。忽略首尾静音并给短句留余量。
    if span < 400 or active < rate * 0.035 or han > 1 + 9 * (last + 1 - first) / rate:
        raise ValueError("回复无有效声音或语速过快")
    # 参考声的中位数约 285 Hz，正式提示约 245–420 Hz。只拦截明显越界的整句。
    if pitch is not None and not 150 <= pitch <= 465:
        raise ValueError("回复音高异常")


def short_reply(raw, text):
    """裁掉短回答的固定前导。只有前后两段和停顿清晰时才分开，保持原声速。"""
    try:
        import numpy as np
    except ImportError:
        return tune_wav(raw, text=text)
    with wave.open(BytesIO(raw), "rb") as src:
        rate = src.getframerate()
        data = src.readframes(src.getnframes())
    if len(data) > 2 * rate * (3.4 + len(text) * 0.8):
        raise ValueError("带前导的短回答过长")
    width = rate // 100
    samples = np.frombuffer(data, dtype="<i2")
    blocks = samples[:len(samples) // width * width].reshape(-1, width)
    if len(blocks) < 50:
        raise ValueError("短回答不完整")
    energy = np.sqrt(np.mean(blocks.astype(np.float32) ** 2, axis=1))
    voiced = np.flatnonzero(energy > max(110, energy.max() * 0.018))
    gaps = np.flatnonzero(np.diff(voiced) >= 16)
    if len(gaps) == 1:
        i = gaps[0]
        left, right = voiced[i], voiced[i+1]
        count = len(text.rstrip("。！？!?"))
        if (22 <= left - voiced[0] <= 72 and left <= 110
                and voiced[-1] - right >= max(12, count * 10)):
            # 从停顿中央切分，既保留清辅音，又不残留前导末尾。
            offset = (left + right) // 2 * width
            out = BytesIO()
            with wave.open(out, "wb") as dst:
                dst.setparams((1, 2, rate, 0, "NONE", ""))
                dst.writeframes(data[2 * offset:])
            return tune_wav(out.getvalue(), text=text)
    # 停顿不明确时，保留完整的“请听，…”自然句，避免误切正文。
    return tune_wav(raw, text="请听，" + text)


def tune_wav(raw, *, text=None):
    """检查动态整句并限幅。固定音包和听写前导音不依赖动态语音检测。"""
    with wave.open(BytesIO(raw), "rb") as src:
        pcm = src.readframes(src.getnframes())
        params = src.getparams()
    if text is not None:
        _check_reply(pcm, params.framerate, text)
    if not pcm:
        return raw
    converted = tune(pcm, params.framerate)
    if converted is pcm:
        return raw
    dest = BytesIO()
    with wave.open(dest, "wb") as dst:
        dst.setparams(params)
        dst.writeframes(converted)
    return dest.getvalue()
