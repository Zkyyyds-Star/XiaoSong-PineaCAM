"""小松同声离线提示。只缓存公开词段，私人回复与访客密码不落盘。"""
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import wave

from .public_info import DIGITS, LETTERS, SIGNS
from .starlight import REFERENCE_SHA256, fixed_clip
from .voice_words import EXTRA, PHRASES, SCRIPT, WORDS

ROOT = Path(__file__).resolve().parents[1] / "assets" / "words"
MANIFEST = "d660c286c8e4321e55dd4e2dc740f5f1c05235f583cf85326ab4f66038e2fa01"
RATE = 44100
_KEYS = {key: i for i, key in enumerate((*PHRASES, *WORDS, *EXTRA))}


@lru_cache(maxsize=1)
def _index(root, modified):
    raw = (root / "manifest.json").read_text(encoding="utf8").encode("utf8")
    if sha256(raw).hexdigest() != MANIFEST:
        raise ValueError("词表校验失败")
    data = json.loads(raw)
    clips = data["clips"]
    if (data["reference"] != REFERENCE_SHA256 or len(clips) != len(SCRIPT)
            or any(c["index"] != i or c["text"] != SCRIPT[i] for i, c in enumerate(clips))):
        raise ValueError("小松音包版本不一致")
    return tuple(c["sha256"] for c in clips)


@lru_cache(maxsize=32)
def _load(root, index, expected, modified):
    path = root / f"w{index:02d}.wav"
    if not 44 < path.stat().st_size < RATE * 20:
        raise ValueError("录音长度异常")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError("录音校验失败")
    with wave.open(BytesIO(raw)) as f:
        if (f.getframerate() != RATE or f.getsampwidth() != 2 or f.getnchannels() != 1
                or len(f.readframes(f.getnframes())) != 2 * f.getnframes()):
            raise ValueError("词段格式不支持")
    return raw


def word(key):
    try:
        i = _KEYS[key]
        manifest = (ROOT / "manifest.json").stat()
        if not 0 < manifest.st_size < 65536:
            return None
        expected = _index(ROOT, manifest.st_mtime_ns)[i]
        modified = (ROOT / f"w{i:02d}.wav").stat().st_mtime_ns
        return _load(ROOT, i, expected, modified)
    except (OSError, ValueError, KeyError, IndexError, EOFError, wave.Error):
        return None


def _sequence(value):
    for pos, ch in enumerate(value):
        yield None if pos % 4 == 0 else ""
        if ch == " ":
            yield "空格"
        elif ch in SIGNS:
            yield SIGNS[ch]
        elif ch.isdigit():
            yield DIGITS[int(ch)]
        else:
            yield "大写" if ch.isupper() else "小写"
            yield LETTERS[ord(ch.lower()) - ord("a")]


def password_wav(value):
    """按屏幕原始 ASCII 字符逐一拼接。缺任何词段都不播残缺密码。"""
    if not isinstance(value, str) or not (1 <= len(value) <= 63
            and value.isascii() and value.isprintable()):
        return None
    out = BytesIO()
    with wave.open(out, "wb") as dest:
        dest.setparams((1, 2, RATE, 0, "NONE", ""))
        for key in ("wifi", *_sequence(value)):
            if not key:
                dest.writeframesraw(bytes(2 * (RATE // 4 if key is None else RATE // 20)))
                continue
            raw = word(key)
            if raw is None:
                return None
            with wave.open(BytesIO(raw)) as src:
                dest.writeframesraw(src.readframes(src.getnframes()))
        dest.writeframesraw(bytes(2 * (RATE // 7)))
    return out.getvalue()


def timer_hint():
    return word("timer") or fixed_clip(1)


def route(item):
    """仅从操作类型选本地录音。私信提示、一般确认和到点通知须区分。"""
    if item.get("notice") and item["text"] == EXTRA["multi_timer"]:
        return "multi_timer"
    if item.get("local_only"):
        if item.get("waiting_enrollment") and item.get("ok"):
            return "waiting_enrollment"
        if "battery" in item:
            level, usb = item["battery"]
            return "supply" if usb else "urgent" if level == 2 else "charge"
        if item.get("ok") and item.get("speech") and item.get("display"):
            return "password"
        if item["text"].startswith("访客无线网密码已经更新"):
            return "password_saved"
        if item["text"].startswith("我还没有访客无线网密码"):
            return "wifi_missing"
    elif (item.get("timer_wav") or item.get("line_wav") or "ack" in item
          or item.get("notice") or "arrival" in item):
        return None
    if item.get("timer_id"):
        return "timer"
    if item.get("departure_id"):
        return "leave"
    if item.get("voice_only") or (item.get("recipient") and item.get("delivery_id")):
        return "private"
    if item.get("recipient") and item.get("id"):
        return "private"
    if item.get("ok") and item.get("_written"):
        return "saved"
    if item.get("ok") is False:
        return "verify" if "身份" in item["text"] else "detail"
    return "screen"


def render_local(key, item):
    if key == "password":
        return password_wav(item["display"][0]) or word("screen")
    if key == "timer":
        return timer_hint()
    return word(key) or (fixed_clip(0) if key == "private" and item.get("id") else None)
