"""使用合成向量测试声纹边界，不读取任何真人样本。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from xiaosong import speaker
from xiaosong.settings import load


class SpeakerTests(TestCase):
    def setUp(self):
        self.root = TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.cfg = load()
        self.cfg["data_dir"] = self.root.name
        self.a = (1.0, 0.0) + (0.0,) * 190
        self.b = (0.0, 1.0) + (0.0,) * 190

    def test_scene_and_member_isolation(self):
        speaker._save(self.cfg, "lin", [self.a] * 3)
        self.assertTrue(speaker.voice_path(self.cfg, "lin").is_file())
        self.assertFalse(speaker.voice_path(self.cfg, "min").exists())
        self.assertEqual(speaker._load_profiles(dict(self.cfg, scene="office")), {})

    def test_inconsistent_enrollment_retains_old_centroid(self):
        speaker._save(self.cfg, "lin", [self.a] * 3)
        with self.assertRaises(ValueError):
            speaker._save(self.cfg, "lin", [self.a, self.a, self.b])
        self.assertEqual(speaker._load_profiles(self.cfg)["lin"], self.a)

    def test_same_voice_cannot_be_registered_as_another_member(self):
        speaker._save(self.cfg, "lin", [self.a] * 3)
        with self.assertRaises(ValueError):
            speaker._save(self.cfg, "min", [self.a] * 3)

    def test_reject_short_and_ambiguous_matches(self):
        for profiles in ({"min": self.b}, {"lin": self.a, "min": self.a}):
            self.assertIsNone(speaker._identify(self.a, profiles, 0.52, 0.09))
        with self.assertRaises(ValueError):
            speaker._save(self.cfg, "lin", [self.a[:12]] * 3)

    def test_opt_out_never_runs_model(self):
        self.cfg["speaker"]["enabled"] = False
        with patch("xiaosong.speaker.subprocess.run") as run:
            self.assertIsNone(speaker.identify(self.cfg, b"test"))
            run.assert_not_called()

    def test_cli_consumes_pipe_and_discards_raw_data(self):
        speaker._save(self.cfg, "lin", [self.a] * 3)
        source = Path(__file__).resolve()
        with (
            patch.object(speaker, "MODEL", source),
            patch("xiaosong.speaker.subprocess.run") as run,
        ):
            run.return_value.returncode = 0
            run.return_value.stdout = json.dumps(self.a).encode()
            self.assertEqual(speaker.identify(self.cfg, b"audio-command"), "lin")
            self.assertNotIn("audio-command", str(run.call_args.args))
            self.assertEqual(run.call_args.kwargs["input"], b"audio-command")
        content = json.loads(speaker.voice_path(self.cfg, "lin").read_bytes())
        self.assertEqual(set(content), {"centroid", "version"})
