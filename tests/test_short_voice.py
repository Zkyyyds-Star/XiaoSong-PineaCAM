"""检验回复限幅和采样时长，不连接服务或播放设备。"""

import struct
import sys
import wave
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

from xiaosong import starlight
from xiaosong.cloud import CloudError, MapClient


from tests.voice_assets import requires_voice_assets


def _fixture(duration_ms=1760, rate=48000, bounds=(-2400, 1900)):
    # 只在首尾放置两个边界值，既可核对端点，也能覆盖全零和峰值限制。
    size = duration_ms * rate // 1000
    data = struct.pack("<h", bounds[0]) + bytes((size - 2) * 2) + struct.pack("<h", bounds[1])
    raw = BytesIO()
    with wave.open(raw, "wb") as stream:
        stream.setparams((1, 2, rate, 0, "NONE", ""))
        stream.writeframes(data)
    return raw.getvalue()


def _read(raw):
    with wave.open(BytesIO(raw), "rb") as stream:
        return stream.getframerate(), memoryview(stream.readframes(stream.getnframes())).cast("h")


class ShortVoiceTests(TestCase):
    def test_no_tempo_change_at_old_short_reply_boundaries(self):
        for rate in (8000, 16000, 22050, 44100, 48000):
            for ms in (120, 250, 1760, 3000, 3001, 4200):
                with self.subTest(ms=ms, rate=rate):
                    raw = _fixture(ms, rate)
                    self.assertIs(starlight.tune_wav(raw), raw)

    def test_no_conversion_for_quiet_or_silent_data(self):
        for bounds in ((-300, 290), (0, 0), (-30000, 30000)):
            raw = _fixture(bounds=bounds)
            self.assertIs(starlight.tune_wav(raw), raw)

    def test_peak_protection_preserves_frames_and_both_endpoints(self):
        for ms in (1760, 3000, 4200):
            raw = _fixture(ms, 44100, (-32768, 32767))
            with self.subTest(ms=ms):
                rate, samples = _read(starlight.tune_wav(raw))
                self.assertEqual(rate, 44100)
                self.assertLessEqual(max(map(abs, samples)), 30000)
                self.assertGreaterEqual(abs(samples[0]), 29999)
                self.assertGreaterEqual(samples[-1], 29998)
                self.assertEqual(len(samples), ms * rate // 1000)
                self.assertFalse(any(samples[1:-1]))

    def test_same_number_of_frames_with_no_numpy(self):
        raw = _fixture(bounds=(-32768, 32767))
        with patch.dict(sys.modules, {"numpy": None}):
            rate, samples = _read(starlight.tune_wav(raw))
            self.assertEqual(len(samples), 1760 * rate // 1000)
            self.assertLessEqual(max(map(abs, samples)), 30000)


class ReplyGuardTests(TestCase):
    def setUp(self):
        self.client = MapClient({"cloud": {"enabled": True, "replies": True}})

    @requires_voice_assets
    def test_approved_clips_cover_short_and_long_sentences_without_any_speed_change(self):
        for i, line in enumerate(starlight.CUES):
            with self.subTest(i=i):
                clip = starlight.fixed_clip(i)
                self.assertIs(starlight.tune_wav(clip, text=line), clip)

    @requires_voice_assets
    def test_silence_noise_spikes_and_impossible_durations_never_play(self):
        line = "笔记本在沙发上。"
        silent = _fixture(bounds=(0, 0))
        for raw, text in (
            (silent, line),
            (silent[:44] + b"\x00\x01" * ((len(silent) - 44) // 2), line),
            (_fixture(bounds=(-32768, 32767)), line),
            (_fixture(120), line),
            (starlight.fixed_clip(0), line * 8),
            (starlight.fixed_clip(25), "好的"),
        ):
            with (
                self.subTest(size=len(raw)),
                patch.object(self.client, "_post", return_value=raw) as post,
            ):
                with self.assertRaises(CloudError) as error:
                    self.client.speech(text)
                self.assertNotIn(text, str(error.exception))
                post.assert_called_once()

    @requires_voice_assets
    def test_outlier_pitch_is_rejected_instead_of_retuned(self):
        try:
            import numpy
        except ImportError:
            self.skipTest("基频检查依赖 NumPy")
        raw = starlight.fixed_clip(4)
        for hz in (90, 148, 490, 550):
            with (
                self.subTest(hz=hz),
                patch.object(self.client, "_post", return_value=raw) as post,
                patch.object(starlight, "_pitch", return_value=hz),
            ):
                with self.assertRaises(CloudError):
                    self.client.speech("在沙发上。")
                post.assert_called_once()

    @requires_voice_assets
    def test_reference_and_wrong_rate_are_distinguishable_without_altering_samples(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("基频检查依赖 NumPy")
        raw = (starlight.ROOT.parent / "star" / "voice-reference.wav").read_bytes()
        rate, pcm = _read(raw)
        samples = np.frombuffer(pcm, dtype="<i2")
        self.assertTrue(235 < starlight._pitch(samples, rate, np) < 350)
        self.assertLess(starlight._pitch(samples, rate // 3, np), 150)
        rate, pcm = _read(starlight.fixed_clip(4))
        samples = np.frombuffer(pcm, dtype="<i2")
        self.assertGreater(starlight._pitch(samples, rate * 2, np), 465)

    @requires_voice_assets
    def test_no_numpy_still_rejects_silence_and_keeps_the_approved_voice(self):
        raw = starlight.fixed_clip(4)
        with patch.dict(sys.modules, {"numpy": None}), patch.object(self.client, "_post") as post:
            post.return_value = _fixture(bounds=(0, 0))
            with self.assertRaises(CloudError):
                self.client.speech("在沙发上。")
            post.return_value = raw
            self.assertEqual(self.client.speech("在沙发上。"), raw)
