"""星光助手的固定提示音、动态音色与应用内音量。全程离线，不接硬件。"""

import json
import struct
import sys
import wave
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from tools.prompts import verify
from xiaosong import starlight as voice
from xiaosong.audio import Audio
from xiaosong.cloud import GENERIC, MapClient
from xiaosong.speaker import prompt
from xiaosong.wording import line_for


from tests.voice_assets import requires_voice_assets


class StarlightTests(TestCase):
    @requires_voice_assets
    def test_verify_version_text_and_all_cues(self):
        verify()
        self.assertEqual(len(voice.CUES), 39)
        self.assertEqual(len(set(voice.CUES)), len(voice.CUES))
        self.assertEqual(len(tuple(voice.ROOT.glob("*.wav"))), len(voice.CUES))
        for i, line in enumerate(voice.CUES):
            clip = voice.cue_for_text(line)
            self.assertIsNotNone(clip)
            with wave.open(BytesIO(clip), "rb") as source:
                pcm = memoryview(source.readframes(source.getnframes())).cast("h")
                self.assertLessEqual(max(map(abs, pcm)), 30000)
                self.assertGreater(max(map(abs, pcm)), 8000)
                self.assertEqual(source.getframerate(), 44100)
                self.assertEqual(source.getnchannels(), 1)
                self.assertEqual(source.getsampwidth(), 2)

    @requires_voice_assets
    def test_touch_guidance_never_uses_tts_or_microphone(self):
        audio = Audio({})
        with (
            patch.object(audio, "_synthesizer", side_effect=AssertionError, create=True),
            patch.object(audio, "play_wav", return_value=True) as play,
        ):
            stop = Event()
            for i in range(29, 39):
                self.assertTrue(audio.speak(voice.CUES[i], stop))
                play.assert_called_with(voice.fixed_clip(i), stop)

    @requires_voice_assets
    def test_wake_and_multi_notice_bus_stops_on_interrupt(self):
        mock = Mock()
        stop = Event()
        self.assertEqual(voice.CUES[0], "你有一条新留言。")
        self.assertEqual(voice.CUES[28], "你有多条新留言。")
        self.assertEqual(voice.CUES[4], line_for(4))
        for i in (0, 4, 28):
            self.assertTrue(prompt(mock, None, i, stop))
            mock.play_wav.assert_called_with(voice.fixed_clip(i), stop)
        stop.set()
        self.assertFalse(prompt(mock, None, 4, stop))
        self.assertEqual(mock.play_wav.call_count, 3)
        mock.speak.assert_not_called()

    @requires_voice_assets
    def test_only_approved_exact_literals_have_prepared_files(self):
        self.assertEqual(Audio({}).prepare_timer(line_for(4)), voice.fixed_clip(4))
        self.assertIsNone(voice.cue_for_text(line_for(4, "访客甲")))
        self.assertIsNone(voice.cue_for_text("请说要留的话。再读其他记录"))
        self.assertIsNone(voice.fixed_clip(-1))
        self.assertIsNone(voice.fixed_clip(True))
        self.assertIsNone(voice.fixed_clip(9999))

    def test_unknown_text_never_becomes_a_path(self):
        with patch("xiaosong.starlight._clip", side_effect=AssertionError):
            self.assertIsNone(voice.cue_for_text("../private.wav"))
            self.assertIsNone(voice.cue_for_text("明天检查本人的账单。"))

    @requires_voice_assets
    def test_corrupt_file_and_previously_cached_clip_not_replayed(self):
        valid = voice.fixed_clip(0)
        unrelated = voice.fixed_clip(4)
        manifest = (voice.ROOT / "manifest.json").read_bytes()
        with TemporaryDirectory() as temp, patch.object(voice, "ROOT", Path(temp)):
            (voice.ROOT / "manifest.json").write_bytes(manifest)
            cache = Path(temp) / "prompts"
            cache.mkdir()
            (cache / "prompt0.wav").write_bytes(valid)
            (voice.ROOT / voice.cue_name(0)).write_bytes(valid[:200])
            audio = Mock()
            self.assertFalse(prompt(audio, cache, 0, Event()))
            audio.play_wav.assert_not_called()
            audio.speak.assert_not_called()
            (cache / voice.PACK).mkdir()
            (cache / voice.PACK / voice.cue_name(0)).write_bytes(unrelated)
            self.assertIsNone(voice.fixed_clip(0, cache))
            (cache / voice.PACK / voice.cue_name(0)).write_bytes(valid)
            self.assertEqual(voice.fixed_clip(0, cache), valid)

    @requires_voice_assets
    def test_different_valid_wav_cannot_replace_a_cue_or_its_manifest_entry(self):
        unrelated = voice.fixed_clip(4)
        manifest = (voice.ROOT / "manifest.json").read_bytes()
        with TemporaryDirectory() as temp, patch.object(voice, "ROOT", Path(temp)):
            path = voice.ROOT / "manifest.json"
            path.write_bytes(manifest)
            (voice.ROOT / voice.cue_name(0)).write_bytes(unrelated)
            self.assertIsNone(voice.fixed_clip(0))
            modified = json.loads(manifest)
            modified["cues"][0]["sha256"] = sha256(unrelated).hexdigest()
            path.write_text(json.dumps(modified), encoding="utf8")
            self.assertIsNone(voice.fixed_clip(0))
            mock = Mock(spec=["speak"])
            self.assertFalse(prompt(mock, None, 0, Event()))
            mock.speak.assert_not_called()

    @requires_voice_assets
    def test_reference_rejects_missing_and_unapproved_audio(self):
        approved = voice.voice_reference()
        raw = (voice.ROOT.parent / "star" / "voice-reference.wav").read_bytes()
        other = voice.fixed_clip(4)
        with TemporaryDirectory() as temp, patch.object(voice, "ROOT", Path(temp) / "voice"):
            reference = Path(temp) / "star" / "voice-reference.wav"
            reference.parent.mkdir()
            self.assertIsNone(voice.voice_reference())
            reference.write_bytes(other)
            self.assertIsNone(voice.voice_reference())
            reference.write_bytes(raw)
            self.assertEqual(voice.voice_reference(), approved)
            reference.unlink()
            self.assertIsNone(voice.voice_reference())

    def test_prompt_cancellation_without_device(self):
        audio = Audio({})
        stop = Event()
        stop.set()
        self.assertFalse(audio.speak(line_for(4), stop))
        audio.close()
        self.assertIsNone(audio.prepare_timer(line_for(4)))

    def test_level_reduces_only_the_application_audio(self):
        original = struct.pack("<4h", -30000, -200, 0, 20000)
        half = struct.pack("<4h", -15000, -100, 0, 10000)
        self.assertEqual(voice.attenuate(original, 0.5), half)
        self.assertEqual(
            voice.attenuate(original, 0.8), struct.pack("<4h", -24000, -160, 0, 16000)
        )
        self.assertEqual(voice.attenuate(original, 0), bytes(8))
        for level in (1, 4, None, False, -1, float("nan")):
            self.assertIs(voice.attenuate(original, level), original)

    def test_without_numpy_we_keep_source_and_lower_volume(self):
        pcm = struct.pack("<4h", -12000, -200, 0, 12000)
        with patch.dict(sys.modules, {"numpy": None}):
            self.assertIs(voice.tune(pcm, 16000), pcm)
            self.assertLess(max(memoryview(voice.attenuate(pcm, 0.5)).cast("h")), 6100)

    def test_voicing_never_boosts_empty_very_short_or_near_silent_data(self):
        for data in (b"", bytes(1), bytes(16384), b"\x02\x00" * 40000):
            self.assertIs(voice.tune(data, 16000), data)

    @requires_voice_assets
    def test_keep_original_short_and_long_phrases_at_both_playback_paths(self):
        for i in (0, 4, 25, 38):
            clip = voice.fixed_clip(i)
            with wave.open(BytesIO(clip)) as src:
                pcm = src.readframes(src.getnframes())
                rate = src.getframerate()
            self.assertIs(voice.tune(pcm, rate), pcm)
            self.assertIs(voice.tune(pcm, rate, fixed=True), pcm)
            self.assertIs(voice.tune_wav(clip), clip)

    @requires_voice_assets
    def test_cloud_and_local_synthesis_are_separate_from_dictation(self):
        clip = voice.fixed_clip(4)
        c = MapClient({"cloud": {"enabled": True, "replies": True}})
        with (
            patch.object(c, "_post", return_value=clip),
            patch.object(voice, "tune_wav", wraps=voice.tune_wav) as render,
        ):
            self.assertEqual(c.generic_wav(GENERIC[27]), clip)
            render.assert_not_called()
            reply = c.speech("这是示例，晚点见。")
            render.assert_called_once_with(clip, text="这是示例，晚点见。")
        with wave.open(BytesIO(reply), "rb") as f:
            size = f.getnframes()
            self.assertEqual(f.getframerate(), 44100)
            self.assertGreater(size, 18000)
            self.assertEqual(len(f.readframes(size)), size * 2)
