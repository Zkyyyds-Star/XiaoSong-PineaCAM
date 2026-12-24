"""只向模拟播放器交付构造的 PCM 测试值，不调用任何音频设备。"""

import struct
import wave
from io import BytesIO
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from tests import test_audio as fakes
from xiaosong.audio import AudioError, DepartureStop


def _wav(pcm, rate):
    buffer = BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setparams((1, 2, rate, 0, "NONE", ""))
        out.writeframes(pcm)
    return buffer.getvalue()


class PlaybackTailTests(TestCase):
    def setUp(self):
        self.h = fakes.AudioTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.audio = self.h.device
        self.stop = self.h.stop

    def check_pcm(self, pcm, rate, expected):
        with patch.object(self.audio, "_play", return_value=True) as play:
            self.assertTrue(self.audio.play_wav(_wav(pcm, rate), self.stop))
        play.assert_called_once()
        actual, actual_rate, event = play.call_args.args
        self.assertEqual(len(actual), len(expected))
        self.assertEqual(actual, expected)
        self.assertEqual(actual_rate, rate)
        self.assertIs(event, self.stop)

    def test_only_final_zero_frames_trimmed_with_rate_specific_padding(self):
        for rate in (8000, 16000, 22050, 44100, 48000):
            with self.subTest(rate=rate):
                # 保留句中长停顿、低至 1 的尾音和末样本的零高字节。
                prefix = bytes(56) + b"\xff\x7f" + bytes(rate) + struct.pack("<hhh", -1, 0, 1)
                self.check_pcm(prefix + bytes(rate), rate, prefix + bytes(rate * 80 // 1000 * 2))

    def test_short_tail_and_nonzero_background_are_unchanged(self):
        for tail in (bytes(320 * 16 * 2), b"\x01\x00" * 16000, bytes(32000) + b"\x00\x01"):
            pcm = b"\xff\xff" + tail
            self.check_pcm(pcm, 16000, pcm)

    def test_silence_or_truncated_wave_cannot_confirm_delivery(self):
        with patch.object(self.audio, "_play") as play:
            with self.assertRaises(AudioError):
                self.audio.play_wav(_wav(bytes(16000), 16000), self.stop)
            with self.assertRaises(AudioError):
                self.audio.play_wav(_wav(b"\x01\x00" + bytes(16000), 16000)[:-2], self.stop)
        play.assert_not_called()

    def test_departure_signal_means_at_least_one_successful_hardware_write(self):
        marker = Event()
        control = DepartureStop(marker)
        self.h.player.play.return_value = 1
        with self.assertRaises(AudioError):
            self.audio.play_wav(_wav(b"\x01\x00" * 160, 16000), control)
        self.assertFalse(marker.is_set())
        self.h.player.play.return_value = 0
        self.assertTrue(self.audio.play_wav(_wav(b"\x01\x00" * 160, 16000), control))
        self.assertTrue(marker.is_set())

    def test_cancel_during_hardware_drain_still_fails(self):
        # 一个完整的硬件周期。等待物理扬声器播完时模拟身份失效。
        with patch.object(self.stop, "wait", side_effect=lambda _: self.stop.set()) as wait:
            self.assertFalse(self.audio.play_wav(_wav(b"\x01\x00" * 160, 16000), self.stop))
        wait.assert_called_once_with(320 / 16000 + 0.02)
        self.h.player.reset.assert_called_once_with(False)
