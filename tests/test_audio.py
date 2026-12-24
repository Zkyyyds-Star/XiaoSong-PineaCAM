"""不访问麦克风、扬声器、systemd 或网络。可在桌面 Python 上运行。"""

import json
import struct
import subprocess
import sys
import unittest
import wave
from io import BytesIO
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from xiaosong.audio import (
    ASR_MODEL,
    FRAME_BYTES,
    KWS_MODEL,
    Audio,
    AudioError,
    _phrases,
    _recognize,
)

SILENCE = bytes(FRAME_BYTES)
VOICE = struct.pack("<hh", -1500, 1500) * (FRAME_BYTES // 4)


from tests.voice_assets import requires_voice_assets


def wav_bytes(pcm, channels=1):
    data = BytesIO()
    with wave.open(data, "wb") as output:
        output.setparams((channels, 2, 16000, 0, "NONE", ""))
        output.writeframes(pcm)
    return data.getvalue()


class AudioTests(unittest.TestCase):
    def setUp(self):
        self.stop = Event()
        self.device = Audio(
            {
                "audio": {
                    "start_timeout_ms": 240,
                    "silence_ms": 100,
                    "max_record_ms": 600,
                }
            }
        )
        self.speech, self.rec, self.player = Mock(), Mock(), Mock()
        self.client = Mock()
        self.speech.init.return_value = SimpleNamespace(value=0)
        self.speech.kws.return_value = 0
        self.player.get_remaining_frames.return_value = 320
        self.player.period_size.return_value = 160
        self.player.frame_size.return_value = 2
        self.player.play.return_value = 0
        self.maix = SimpleNamespace(
            app=SimpleNamespace(
                need_exit=lambda: False, get_sys_config_kv=Mock(return_value="0")
            ),
            nn=SimpleNamespace(
                Speech=Mock(return_value=self.speech),
                SpeechDevice=SimpleNamespace(DEVICE_MIC=1),
                SpeechDecoder=SimpleNamespace(DECODER_KWS=8),
                MeloTTS=Mock(side_effect=AssertionError("禁止切换音色")),
            ),
            sensevoice=SimpleNamespace(Sensevoice=Mock(return_value=self.client)),
            audio=SimpleNamespace(
                Recorder=Mock(return_value=self.rec), Player=Mock(return_value=self.player)
            ),
        )
        module = patch.dict(sys.modules, {"maix": self.maix})
        module.start()
        self.addCleanup(module.stop)

    def test_wake_uses_own_mic_and_only_post_wake_pcm(self):
        scores = iter([-0.99, 0.1, 0.72])

        def run(n):
            self.assertEqual(n, 1)
            self.maix.audio.Recorder.assert_not_called()
            self.speech.kws.call_args.args[2]([next(scores)], 1)
            return 1

        self.speech.run.side_effect = run
        pcm = VOICE * 3 + SILENCE * 5
        parts = iter([pcm[:80], pcm[80:320], pcm[320:]])

        def record(_):
            self.speech.dec_deinit.assert_called_once_with(8)
            self.assertTrue(self.device.listening.is_set())
            return next(parts)

        self.rec.record.side_effect = record
        self.assertEqual(self.device.wait_command(self.stop), pcm)
        self.maix.nn.Speech.assert_called_once_with(KWS_MODEL)
        self.assertEqual(self.speech.kws.call_args.args[:2], (["xiao3 song1"], [0.55]))
        self.assertFalse(self.speech.kws.call_args.args[3])
        self.assertEqual(self.speech.run.call_count, 3)
        self.maix.audio.Recorder.assert_called_once_with(
            sample_rate=16000, channel=1, block=False
        )
        self.assertFalse(self.device.listening.is_set())
        self.rec.reset.assert_called_with(False)

    def test_cancel_wait_prevents_recording(self):
        def interrupt(n):
            self.stop.set()
            self.speech.kws.call_args.args[2]([1.0], 1)
            return 1

        self.speech.run.side_effect = interrupt
        self.assertIsNone(self.device.wait_command(self.stop))
        self.speech.dec_deinit.assert_called_once_with(8)
        self.maix.audio.Recorder.assert_not_called()

    def test_wake_yields_only_after_misses(self):
        scores = iter([0.1, 0.75])

        def run(n):
            self.speech.kws.call_args.args[2]([next(scores)], 1)
            return n

        self.speech.run.side_effect = run
        with patch.object(self.stop, "wait") as delay:
            self.assertTrue(self.device._wake(self.stop))
            delay.assert_called_once_with(0.12)
        self.assertEqual(self.speech.run.call_count, 2)

    def test_reopened_detector_filters_only_exact_repeat_on_first_frame(self):
        scores = iter([0.75, 0.75, 0.75, 0.750001])

        def run(n):
            self.speech.kws.call_args.args[2]([next(scores)], 1)
            return n

        self.speech.run.side_effect = run
        with patch.object(self.stop, "wait") as delay:
            self.assertTrue(self.device._wake(self.stop))
            self.assertEqual(self.speech.run.call_count, 1)
            self.assertTrue(self.device._wake(self.stop))
            self.assertEqual(self.speech.run.call_count, 3)
            self.assertTrue(self.device._wake(self.stop))
            self.assertEqual(self.speech.run.call_count, 4)
            delay.assert_called_once_with(0.12)
        self.assertEqual(self.device._last_wake_scores, {"xiao3 song1": 0.750001})

    def test_multiple_phrases_share_gate_and_ready_follows_kws_registration(self):
        phrases = ["xiao3 song1", "ni3 hao3 xiao3 song1", "xiao3 song1 xiao3 song1"]
        self.device.cfg.update(wake_phrases=phrases, wake_pinyin="ignored", wake_threshold=0.3)

        def ready():
            self.assertEqual(self.speech.kws.call_args.args[:2], (phrases, [0.3] * 3))
            self.speech.run.assert_not_called()

        def run(n):
            self.device.on_ready.assert_called_once_with()
            self.speech.kws.call_args.args[2]([0.1, 0.3, 0.0], 3)
            return n

        self.device.on_ready = Mock(side_effect=ready)
        self.speech.run.side_effect = run
        with patch.object(self.stop, "wait") as delay:
            self.assertTrue(self.device._wake(self.stop))
            delay.assert_not_called()
        self.assertEqual(self.device._last_wake_scores, {phrases[1]: 0.3})

    def test_scores_are_bounded_by_callback_count_available_data_and_keywords(self):
        self.device.cfg["wake_phrases"] = ["xiao3 song1", "ni3 hao3 xiao3 song1"]
        frames = iter([([0.0, 0.9], 1), ([0.1], 3), ([0, 0, 1], 3), ([1], 0), ([0.8], 1)])

        def run(n):
            self.speech.kws.call_args.args[2](*next(frames))
            return n

        self.speech.run.side_effect = run
        with patch.object(self.stop, "wait") as delay:
            self.assertTrue(self.device._wake(self.stop))
            self.assertEqual(delay.call_count, 4)
        self.assertEqual(self.speech.run.call_count, 5)

    def test_multiword_reopen_ignores_replay_but_accepts_any_fresh_score(self):
        self.device.cfg["wake_phrases"] = ["xiao3 song1", "ni3 hao3 xiao3 song1"]
        frames = iter([[0.9, 0.7], [0.9, 0.7], [0.9, 0.7], [0.9, 0.71], [0, 0.9]])

        def run(n):
            self.speech.kws.call_args.args[2](next(frames), 2)
            return n

        self.speech.run.side_effect = run
        with patch.object(self.stop, "wait") as delay:
            for expected in (1, 3, 4, 5):
                self.assertTrue(self.device._wake(self.stop))
                self.assertEqual(self.speech.run.call_count, expected)
            delay.assert_called_once_with(0.12)

    def test_reject_invalid_phrase_list_before_opening_mic(self):
        for phrases in ([], "song1", ["   "], [None], ["a b c d e f g"], ["ni3"] * 7):
            with self.subTest(phrases=phrases), self.assertRaises(AudioError):
                self.device.cfg["wake_phrases"] = phrases
                self.device._wake(self.stop)
        self.maix.nn.Speech.assert_not_called()

    def test_legacy_pinyin_and_six_phrases_supported(self):
        self.device.cfg["wake_pinyin"] = "ni3 hao3 xiao3 song1"
        self.device.on_ready = self.stop.set
        self.assertFalse(self.device._wake(self.stop))
        self.assertEqual(self.speech.kws.call_args.args[0], ["ni3 hao3 xiao3 song1"])
        self.stop.clear()
        self.device.cfg["wake_phrases"] = [
            "ni3",
            "hao3",
            "xiao3",
            "song1",
            "ni3 hao3",
            "xiao3 song1",
        ]
        self.assertFalse(self.device._wake(self.stop))
        self.assertEqual(self.speech.kws.call_args.args[1], [0.55] * 6)
        self.speech.run.assert_not_called()
        self.assertEqual(self.speech.dec_deinit.call_count, 2)

    def test_ready_skipped_on_registration_error(self):
        self.device.on_ready = Mock()
        self.speech.kws.return_value = 1
        with self.assertRaises(AudioError):
            self.device.wait_command(self.stop)
        self.device.on_ready.assert_not_called()
        self.speech.run.assert_not_called()

    def test_each_reopen_discards_two_full_frames_before_ready(self):
        phrases = ["xiao3 song1", "ni3 hao3 xiao3 song1", "xiao3 song1 xiao3 song1"]
        gates = [0.50, 0.33, 0.33]
        self.device.cfg.update(
            wake_phrases=phrases,
            wake_settle_frames=2,
            wake_thresholds=gates,
            wake_threshold=0.1,
        )
        frames = iter(
            [
                [1, 1, 1],
                [0.75, 0, 0],
                [0.49, 0.32, 0.32],
                [0, 0.33, 0],
                [0.29, 0.331, 0],
                [0.81, 0.7, 0.75],
                [0, 0, 0.33],
            ]
        )
        ready_at = []
        self.device.on_ready = lambda: ready_at.append(self.speech.run.call_count)

        def run(n):
            self.speech.kws.call_args.args[2](next(frames), 3)
            return n

        self.speech.run.side_effect = run
        with patch.object(self.stop, "wait"):
            self.assertTrue(self.device._wake(self.stop))
            self.assertEqual(self.speech.kws.call_args.args[:2], (phrases, gates))
            self.assertEqual(self.speech.run.call_count, 4)
            self.assertEqual(self.device._last_wake_scores, {phrases[1]: 0.33})
            self.assertTrue(self.device._wake(self.stop))
        self.assertEqual(self.speech.run.call_count, 7)
        self.assertEqual(self.device._last_wake_scores, {phrases[2]: 0.33})
        self.assertEqual(ready_at, [2, 6])

    def test_settling_counts_frames_even_without_callbacks(self):
        self.device.cfg["wake_settle_frames"] = 2
        self.device.on_ready = Mock()

        def run(n):
            notify = self.speech.kws.call_args.args[2]
            if self.speech.run.call_count == 1:
                notify([0.8], 1)
                notify([0.9], 1)
            elif self.speech.run.call_count == 2:
                self.device.on_ready.assert_not_called()
            else:
                self.device.on_ready.assert_called_once_with()
                notify([0.8], 1)
            return n

        self.speech.run.side_effect = run
        with patch.object(self.stop, "wait"):
            self.assertTrue(self.device._wake(self.stop))
        self.assertEqual(self.speech.run.call_count, 3)

    def test_cancel_during_settling_does_not_report_ready_or_record(self):
        self.device.cfg["wake_settle_frames"] = 2
        self.device.on_ready = Mock()

        def run(n):
            self.speech.kws.call_args.args[2]([1.0], 1)
            self.stop.set()
            return n

        self.speech.run.side_effect = run
        self.assertIsNone(self.device.wait_command(self.stop))
        self.device.on_ready.assert_not_called()
        self.maix.audio.Recorder.assert_not_called()
        self.speech.dec_deinit.assert_called_once_with(8)

    def test_settle_and_threshold_configuration_rejected_before_open(self):
        for value in (-1, 0.5, True):
            with self.subTest(settle=value), self.assertRaises(AudioError):
                Audio({"audio": {"wake_settle_frames": value}})._wake(self.stop)
        for gates in ([], [0.3, 0.4], [0], [1.1], ["invalid"], 0.3):
            with self.subTest(gates=gates), self.assertRaises(AudioError):
                Audio({"audio": {"wake_thresholds": gates}})._wake(self.stop)
        self.maix.nn.Speech.assert_not_called()

    def test_wake_score_is_per_device_and_measured_by_frame_not_callback(self):
        scores = iter([0.7, 0.7, None, 0.7])

        def run(n):
            score = next(scores)
            if score is not None:
                self.speech.kws.call_args.args[2]([score], 1)
            return n

        self.speech.run.side_effect = run
        with patch.object(self.stop, "wait") as delay:
            self.assertTrue(self.device._wake(self.stop))
            self.assertTrue(Audio({})._wake(self.stop))
            self.assertTrue(self.device._wake(self.stop))
            delay.assert_called_once_with(0.12)

    def test_post_notice_filter_keeps_speech_but_rejects_impulses_and_silence(self):
        from xiaosong.audio import followup_speech

        with patch.dict(
            sys.modules,
            {
                "webrtcvad": SimpleNamespace(
                    Vad=lambda mode: SimpleNamespace(is_speech=lambda *args: True)
                )
            },
        ):
            self.assertFalse(followup_speech(SILENCE * 50))
            self.assertFalse(followup_speech(VOICE * 3 + SILENCE * 50))
            self.assertTrue(followup_speech(VOICE * 10 + SILENCE * 30))

    def test_wake_window_cannot_mix_keyword_with_command(self):
        from contextlib import nullcontext

        self.device.need_wake_voice = lambda: True
        verify = Mock(return_value="min")
        notices = []

        def onwake(stop, lookup):
            self.maix.audio.Recorder.assert_not_called()
            notices.append(lookup({"speaker": {}}))

        self.device.on_wake = onwake
        self.rec.record.side_effect = [VOICE * 3 + SILENCE * 5]
        with (
            patch("xiaosong.speaker.warm_verifier", return_value=nullcontext(verify)),
            patch("xiaosong.wake.listen", return_value=b"keyword"),
            patch.object(self.stop, "wait", return_value=False),
        ):
            command = self.device.wait_command(self.stop)
        self.assertEqual(notices, ["min"])
        self.assertEqual(command, VOICE * 3 + SILENCE * 5)
        verify.assert_called_once_with({"speaker": {}}, b"keyword")

    def test_bad_window_uses_native_wake_without_losing_invitation(self):
        from contextlib import nullcontext

        self.device.need_wake_voice = lambda: True
        self.device.on_wake = Mock()
        self.rec.record.side_effect = [VOICE * 3 + SILENCE * 5]
        with (
            patch("xiaosong.speaker.warm_verifier", return_value=nullcontext(None)),
            patch("xiaosong.wake.listen", side_effect=AudioError()),
            patch.object(self.device, "_wake", return_value=True),
            patch.object(self.stop, "wait", return_value=False),
        ):
            self.assertTrue(self.device.wait_command(self.stop))
        self.assertFalse(self.device.wants_window())
        self.device.on_wake.assert_called_once_with(self.stop)

    def test_wake_prompt_runs_after_decoder_release_and_before_capture(self):
        def run(n):
            self.speech.kws.call_args.args[2]([0.86], 1)
            return n

        def prompt(stop):
            self.assertIs(stop, self.stop)
            self.speech.dec_deinit.assert_called_once_with(8)
            self.maix.audio.Recorder.assert_not_called()
            self.assertFalse(self.device.listening.is_set())

        self.speech.run.side_effect = run
        self.device.on_wake = Mock(side_effect=prompt)
        pcm = VOICE * 3 + SILENCE * 5
        self.rec.record.side_effect = [pcm]
        with patch.object(self.stop, "wait") as delay:
            self.assertEqual(self.device.wait_command(self.stop), pcm)
            delay.assert_called_once_with(0.12)
        self.device.on_wake.assert_called_once_with(self.stop)

    def test_touch_prompt_can_be_disabled_for_enrollment_then_restored(self):
        prompt = Mock()
        pcm = VOICE * 3 + SILENCE * 5
        self.rec.record.side_effect = [pcm] * 4
        self.assertIsNone(self.device.on_wake)
        with patch.object(self.stop, "wait") as delay:
            for hook in (None, prompt, None, prompt):
                self.device.on_wake = hook
                self.assertEqual(self.device.capture(self.stop), pcm)
            self.assertEqual(delay.call_count, 2)
            self.assertEqual(prompt.call_count, 2)
        self.maix.nn.Speech.assert_not_called()

    def test_cancel_before_or_during_prompt_skips_recorder_and_wait(self):
        prompt = Mock(side_effect=lambda stop: stop.set())
        self.device.on_wake = prompt
        with patch.object(self.stop, "wait") as delay:
            self.assertIsNone(self.device.capture(self.stop))
            self.assertIsNone(self.device.capture(self.stop))
            delay.assert_not_called()
        prompt.assert_called_once_with(self.stop)
        self.maix.audio.Recorder.assert_not_called()

    def test_cancel_during_echo_guard_does_not_start_capture(self):
        self.device.on_wake = Mock()
        with patch.object(self.stop, "wait", side_effect=lambda delay: self.stop.set()) as wait:
            self.assertIsNone(self.device.capture(self.stop))
            wait.assert_called_once_with(0.12)
        self.maix.audio.Recorder.assert_not_called()

    def test_wake_cancellation_returns_without_extra_delay(self):
        def interrupt(n):
            self.stop.set()
            return n

        self.speech.run.side_effect = interrupt
        with patch.object(self.stop, "wait") as delay:
            self.assertFalse(self.device._wake(self.stop))
            delay.assert_not_called()
        self.speech.dec_deinit.assert_called_once_with(8)

    def test_cancel_during_yield_prevents_another_driver_call(self):
        self.speech.run.return_value = 1
        with patch.object(
            self.stop, "wait", side_effect=lambda timeout: self.stop.set()
        ) as delay:
            self.assertFalse(self.device._wake(self.stop))
            delay.assert_called_once_with(0.12)
        self.speech.run.assert_called_once_with(1)

    def test_no_frames_without_cancellation_is_fault(self):
        self.speech.run.return_value = 0
        with self.assertRaisesRegex(AudioError, "音频帧"):
            self.device.wait_command(self.stop)
        self.speech.dec_deinit.assert_called_once_with(8)
        self.maix.audio.Recorder.assert_not_called()

    def test_cancelled_driver_can_return_zero_frames(self):
        def finish(n):
            self.stop.set()
            return 0

        self.speech.run.side_effect = finish
        self.assertIsNone(self.device.wait_command(self.stop))
        self.speech.dec_deinit.assert_called_once_with(8)
        self.maix.audio.Recorder.assert_not_called()

    def test_driver_init_failure_is_reported(self):
        self.speech.init.return_value = SimpleNamespace(value=1)
        with self.assertRaises(AudioError):
            self.device.wait_command(self.stop)
        self.speech.kws.assert_not_called()
        self.maix.audio.Recorder.assert_not_called()

    def test_clicks_dc_noise_and_unfinished_speech_discarded(self):
        dc = struct.pack("<h", 4000) * (FRAME_BYTES // 2)
        self.rec.record.side_effect = [dc, VOICE] * 6
        self.assertIsNone(self.device.capture(self.stop))
        self.rec.record.side_effect = [VOICE] * 30
        self.assertIsNone(self.device.capture(self.stop))
        self.assertFalse(self.device.listening.is_set())

    def test_pause_inside_sentence_does_not_cut_next_word(self):
        pcm = VOICE * 3 + SILENCE * 4 + VOICE + SILENCE * 5
        self.rec.record.side_effect = [b"", pcm]
        self.assertEqual(self.device.capture(self.stop), pcm)

    def test_default_allows_one_second_pause_and_scene_setting_wins(self):
        pcm = VOICE * 3 + SILENCE * 50 + VOICE + SILENCE * 60
        self.rec.record.side_effect = [pcm, pcm]
        self.assertEqual(Audio({}).capture(self.stop), pcm)
        self.assertEqual(self.device.capture(self.stop), VOICE * 3 + SILENCE * 5)

    def test_cancel_recording_releases_recorder_and_discards_pcm(self):
        def record(_):
            self.stop.set()
            return VOICE * 4

        self.rec.record.side_effect = record
        self.assertIsNone(self.device.capture(self.stop))
        self.assertFalse(self.device.listening.is_set())
        self.rec.reset.assert_called_with(False)

    def test_transcription_stays_in_pipe_and_ignores_sdk_progress(self):
        expected = "给姐姐留言，不要忘记雨伞。"
        result = b"loaded\nXIAOSONG_ASR=" + json.dumps(expected).encode() + b"\ndone\n"
        with (
            patch("xiaosong.audio._service_state", return_value=b"inactive"),
            patch(
                "xiaosong.audio.subprocess.run",
                return_value=SimpleNamespace(stdout=result, returncode=0),
            ) as run,
        ):
            self.assertEqual(self.device.transcribe(VOICE), expected)
            self.assertEqual(run.call_args.kwargs["input"], VOICE)
            self.assertEqual(run.call_args.args[0][-1], ASR_MODEL)
            self.assertEqual(run.call_args.kwargs["env"]["no_proxy"], "*")
            self.assertEqual(run.call_args.kwargs["timeout"], 65)
            self.assertNotIn(VOICE, run.call_args.args[0])

    def test_service_must_be_released_even_after_transcription(self):
        output = SimpleNamespace(stdout=b'XIAOSONG_ASR="result"\n', returncode=0)
        device = Audio({"audio": {"asr_timeout": 71}})
        with (
            patch("xiaosong.audio._service_state", side_effect=[b"inactive", b"active"]),
            patch("xiaosong.audio.subprocess.run", return_value=output) as run,
        ):
            with self.assertRaisesRegex(AudioError, "尚未释放"):
                device.transcribe(VOICE)
            self.assertEqual(run.call_args.kwargs["timeout"], 71)

    def test_existing_service_and_isp_are_not_changed(self):
        with (
            patch("xiaosong.audio.subprocess.run") as spawn,
            patch("xiaosong.audio._service_state", return_value=b"active"),
        ):
            with self.assertRaises(AudioError):
                self.device.transcribe(VOICE)
            self.maix.app.get_sys_config_kv.return_value = "1"
            with self.assertRaisesRegex(AudioError, "ISP"):
                self.device.transcribe(VOICE)
            spawn.assert_not_called()

    def test_timeout_stops_newly_started_service(self):
        with (
            patch("xiaosong.audio._service_state", side_effect=[b"inactive", b"active"]),
            patch(
                "xiaosong.audio.subprocess.run",
                side_effect=[subprocess.TimeoutExpired("ASR", 65), None],
            ) as run,
        ):
            with self.assertRaisesRegex(AudioError, "超时"):
                self.device.transcribe(VOICE)
            self.assertEqual(run.call_args.args[0], ["systemctl", "stop", "sensevoice.service"])

    def test_sensevoice_releases_service_after_failure(self):
        self.client.is_ready.return_value = True
        self.client.refer.side_effect = RuntimeError("driver")
        with self.assertRaises(RuntimeError):
            _recognize(ASR_MODEL, VOICE)
        self.client.refer.assert_called_once_with(audio_data=VOICE)
        self.client.stop.assert_called_once()

    def test_numbers_normalized_in_speech_only(self):
        self.assertEqual(
            list(_phrases("01月03日18点05分，带2本书。")),
            ["一月三日十八点五分，", "带二本书。"],
        )

    def test_pack_cue_preserves_pcm_and_sample_rate(self):
        with patch("xiaosong.starlight.cue_for_text", return_value=wav_bytes(VOICE)) as cue:
            self.assertTrue(self.device.speak("我在呢，请说。", self.stop))
            cue.assert_called_once_with("我在呢，请说。")
        self.maix.nn.MeloTTS.assert_not_called()
        self.maix.audio.Player.assert_called_once_with(
            sample_rate=16000, channel=1, block=False
        )
        self.player.play.assert_called_once_with(VOICE)
        self.player.reset.assert_not_called()

    def test_prewarm_only_checks_wake_response_without_hardware(self):
        with patch("xiaosong.starlight.fixed_clip", return_value=wav_bytes(VOICE)) as clip:
            self.assertTrue(self.device.prewarm())
            clip.assert_called_once_with(4)
            clip.return_value = None
            self.assertFalse(self.device.prewarm())
        self.maix.nn.MeloTTS.assert_not_called()
        self.maix.audio.Player.assert_not_called()

    def test_old_settings_never_reenable_another_voice(self):
        for mode in (True, False):
            with self.subTest(reuse_tts=mode):
                device = Audio({"audio": {"reuse_tts": mode, "tts_speed": 2}})
                with self.assertRaises(AudioError):
                    device._synthesizer()
                self.assertFalse(device.speak("明天整理桌面。", self.stop))
                self.assertIsNone(device.prepare_timer("明天整理桌面。"))
        self.maix.nn.MeloTTS.assert_not_called()
        self.maix.audio.Player.assert_not_called()

    @requires_voice_assets
    def test_prewarm_does_not_interfere_with_asr_and_close(self):
        self.assertTrue(self.device.prewarm())
        result = SimpleNamespace(stdout=b'XIAOSONG_ASR="ok"\n', returncode=0)
        with (
            patch("xiaosong.audio._service_state", return_value=b"inactive"),
            patch("xiaosong.audio.subprocess.run", return_value=result),
        ):
            self.assertEqual(self.device.transcribe(VOICE), "ok")
        self.assertTrue(self.device.prewarm())
        self.device.close()
        self.assertFalse(self.device.prewarm())
        self.assertIsNone(self.device.prepare_timer("我在呢，请说。"))
        self.maix.nn.MeloTTS.assert_not_called()

    def test_close_during_pack_check_invalidates_result(self):
        def load(index):
            self.device.close()
            return wav_bytes(VOICE)

        with patch("xiaosong.starlight.fixed_clip", side_effect=load):
            self.assertFalse(self.device.prewarm())
        self.maix.nn.MeloTTS.assert_not_called()
        self.maix.audio.Player.assert_not_called()

    def test_missing_cue_cannot_deliver_text_or_fall_back(self):
        with patch("xiaosong.starlight.cue_for_text", return_value=None):
            self.assertFalse(self.device.speak("我在呢，请说。", self.stop))
            self.assertIsNone(self.device.prepare_timer("我在呢，请说。"))
        self.maix.nn.MeloTTS.assert_not_called()
        self.maix.audio.Player.assert_not_called()

    @requires_voice_assets
    def test_only_exact_cue_can_be_prepared_or_spoken(self):
        text = "我在呢，请说。"
        self.assertIsNotNone(self.device.prepare_timer(text))
        for other in (None, "", text.strip("。"), " " + text, text + "请留言。"):
            with self.subTest(text=other):
                self.assertFalse(self.device.speak(other, self.stop))
                self.assertIsNone(self.device.prepare_timer(other))
        self.maix.nn.MeloTTS.assert_not_called()
        self.maix.audio.Player.assert_not_called()

    def test_interrupt_mid_playback_flushes_buffer(self):
        def first_block(_):
            self.stop.set()
            return 0

        self.player.play.side_effect = first_block
        with patch("xiaosong.starlight.cue_for_text", return_value=wav_bytes(VOICE * 10)):
            self.assertFalse(self.device.speak("我在呢，请说。", self.stop))
        self.assertEqual(self.player.play.call_count, 1)
        self.player.reset.assert_called_once_with(False)
        self.maix.nn.MeloTTS.assert_not_called()

    def test_cancel_during_pack_lookup_prevents_playback(self):
        def load(text):
            self.stop.set()
            return wav_bytes(VOICE)

        with patch("xiaosong.starlight.cue_for_text", side_effect=load):
            self.assertFalse(self.device.speak("我在呢，请说。", self.stop))
        self.maix.audio.Player.assert_not_called()

    def test_incomplete_wav_or_faulty_player_cannot_mark_delivery(self):
        wav = wav_bytes(VOICE)
        with self.assertRaises(AudioError):
            self.device.play_wav(wav[:-2], self.stop)
        with self.assertRaises(AudioError):
            self.device.play_wav(wav_bytes(VOICE, 2), self.stop)
        self.player.play.return_value = 1
        with self.assertRaises(AudioError):
            self.device.play_wav(wav, self.stop)
        self.player.reset.assert_called_once_with(False)

    def test_partial_period_is_silence_padded(self):
        self.assertTrue(self.device.play_wav(wav_bytes(VOICE[:10]), self.stop))
        self.player.play.assert_called_once_with(VOICE[:10] + bytes(310))

    def test_closed_device_is_quiet(self):
        self.device.close()
        self.assertIsNone(self.device.wait_command(self.stop))
        self.assertFalse(self.device.speak("未读", self.stop))
        self.assertEqual(self.device.transcribe(VOICE), "")
        self.maix.nn.Speech.assert_not_called()
        self.maix.nn.MeloTTS.assert_not_called()


if __name__ == "__main__":
    unittest.main()
