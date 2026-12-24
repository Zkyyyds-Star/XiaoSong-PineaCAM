"""正式引导使用精灵音包，不在取帧期间抢先加载合成模型。"""

from unittest import TestCase
from unittest.mock import Mock, patch

from tests import test_runtime as fakes
from xiaosong import starlight
from xiaosong.wording import PROMPTS


from tests.voice_assets import requires_voice_assets


class StartupAudioTests(TestCase):
    def setUp(self):
        self.h = fakes.RuntimeTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.d = self.h.device
        self.d.guided = True
        self.audio = self.d.audio
        self.audio.prewarm = Mock()
        self.audio.prepare_timer = Mock(return_value=b"timer")
        self.audio.play_wav = Mock(return_value=True)

    @requires_voice_assets
    def test_pack_opens_then_listens_without_synthesizer(self):
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "warm")
        self.h.resolve()
        self.audio.prewarm.assert_not_called()
        self.audio.prepare_timer.assert_not_called()
        self.audio.speak.assert_not_called()
        self.audio.play_wav.assert_called_once_with(starlight.fixed_clip(25), self.d.stop)
        for index in PROMPTS:
            self.assertEqual(self.d.lines[index, None], starlight.fixed_clip(index))
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "listen")

    def test_missing_pack_does_not_block_listening(self):
        with patch.object(starlight, "fixed_clip", return_value=None), self.assertLogs(
            "xiaosong", "WARNING"
        ):
            self.d.schedule(self.h.now)
            self.h.resolve()
        self.audio.prewarm.assert_not_called()
        self.audio.prepare_timer.assert_not_called()
        self.audio.speak.assert_not_called()
        self.audio.play_wav.assert_not_called()
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "listen")

    def test_cancelled_startup_stays_quiet(self):
        self.d.stop.set()
        self.d.prepare()
        self.audio.prewarm.assert_not_called()
        self.audio.play_wav.assert_not_called()
        self.audio.speak.assert_not_called()

    def test_ack_returns_to_listening_without_reheat(self):
        self.d.warmed = True
        self.d.start_voice(dict(ack=2, text="确认", line_wav=b"ack"), self.h.now)
        self.h.resolve()
        self.assertEqual(self.d.mode, "idle")
        self.assertIsNone(self.d.job)
        self.audio.play_wav.assert_called_once_with(b"ack", self.d.stop)
        self.d.schedule(self.d.retry)
        self.assertEqual(self.d.mode, "listen")
        self.audio.prewarm.assert_not_called()

    def test_timer_still_prepares_its_actual_text(self):
        self.d.warmed = True
        self.d.core.execute(
            "1", "lin", dict(action="remind", text="喝水", when=self.h.now + 60), self.h.now
        )
        self.d.schedule(self.h.now)
        self.assertEqual(self.d.mode, "prepare_timer")
        self.h.resolve()
        self.audio.prepare_timer.assert_called_once_with(self.d.timer[2])
        self.assertEqual(self.d.timer_wav, b"timer")

    def test_legacy_audio_keeps_explicit_warmup(self):
        self.d.guided = False
        self.d.schedule(self.h.now)
        self.h.resolve()
        self.audio.prewarm.assert_called_once_with()
        self.audio.play_wav.assert_not_called()
