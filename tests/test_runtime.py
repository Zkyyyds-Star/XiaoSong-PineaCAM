"""不访问设备或网络。控制帧、声音结果和请求完成的先后顺序，运行真实会话与 SQLite。"""

import unittest
from concurrent.futures import Future
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

from xiaosong import runtime
from xiaosong.audio import AudioError
from xiaosong.cloud import CloudError
from xiaosong.demo import HOME, OFFICE, Simulator
from xiaosong.settings import load
from xiaosong.weather import WeatherError

CONFIG = Path(__file__).resolve().parents[1] / "config"


from tests.voice_assets import requires_voice_assets


class Job(Future):
    """手动完成工作线程的任务，避免真实 sleep 和不可重复的网络超时。"""

    def __init__(self, fn, args, kwargs):
        super().__init__()
        self.work = lambda: fn(*args, **kwargs)

    def resolve(self):
        if self.cancelled():
            return
        if not self.running():
            self.set_running_or_notify_cancel()
        try:
            self.set_result(self.work())
        except Exception as exc:
            self.set_exception(exc)


class Executor:
    def __init__(self, *args, **kwargs):
        pass

    def submit(self, fn, *args, **kwargs):
        return Job(fn, args, kwargs)

    def shutdown(self, *args, **kwargs):
        pass


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cfg = load(CONFIG / "home.json")
        self.cfg["data_dir"] = temp.name
        self.cfg["weather"]["enabled"] = False
        self.cfg["cloud"].update(primary_intent=False, replies=False)
        self.now = 1_800_000_000.0
        self.vision = Mock(spec=["observe", "render", "check_exit"])
        self.audio = Mock(spec=["listening", "speak", "wait_command", "transcribe", "close"])
        self.audio.listening = Event()
        self.audio.speak.return_value = True
        self.audio.wait_command.return_value = b"single-audio-turn"
        # 严禁云端调用。语音和天气都在设备适配层替换，不修改会话逻辑。
        self.client = Mock(enabled=True, realtime=True, replies=False)
        for override in [
            patch.object(runtime, "time", side_effect=lambda: self.now),
            patch.object(runtime, "ThreadPoolExecutor", Executor),
            patch.object(runtime, "MapClient", return_value=self.client),
            patch.object(
                runtime, "forecast", side_effect=AssertionError("测试不应请求实际天气")
            ),
        ]:
            override.start()
            self.addCleanup(override.stop)
        self.device = runtime.Device(self.cfg, self.vision, self.audio)
        self.core = self.device.core
        self.addCleanup(self.core.close)
        self.frames("lin")

    def frames(self, *known, count=None, n=3):
        self.vision.observe.return_value = (list(known), len(known) if count is None else count)
        for _ in range(n):
            self.now += 0.5
            observed_at, _ = self.device.frame()
            self.assertEqual(observed_at, self.now)

    def begin_audio(self, transcript):
        self.client.transcribe.return_value = transcript
        self.device.schedule(self.now)
        self.assertEqual(self.device.mode, "listen")
        self.audio.listening.set()
        self.device.advance(self.now)
        self.audio.listening.clear()
        self.resolve()
        self.assertEqual(self.device.mode, "parse")

    def resolve(self):
        self.device.job.resolve()
        self.device.advance(self.now)

    def count_saved(self):
        return self.core.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    def leave_message(self):
        self.begin_audio("小松，给姐姐留言，钥匙在鞋柜里")
        self.resolve()
        self.assertEqual(self.device.active["recipient"], "lin")
        self.resolve()
        self.assertEqual(self.count_saved(), 1)

    def test_face_guidance_never_names_the_actor(self):
        device = self.device
        self.assertIn("已认出", device.camera_hint(1))
        self.assertNotIn("小林", device.camera_hint(1))
        self.frames(count=1, n=1)
        self.assertIn("没拍到脸", device.camera_hint(1))
        self.vision.face_present = True
        self.assertIn("登记的声音", device.camera_hint(1))
        self.frames("lin", n=1)
        self.assertIn("正在核对", device.camera_hint(1))
        self.frames("lin", count=2, n=1)
        self.assertIn("多人", device.camera_hint(2))
        self.assertIn("不可用", device.camera_hint(-1))

    def test_member_switch_and_return_while_transcribing_invalidates_turn(self):
        self.begin_audio("小松，给姐姐留言，钥匙在鞋柜里")
        self.frames("min")
        self.frames("lin")
        self.resolve()
        self.assertEqual(self.count_saved(), 0)
        self.assertNotIn("钥匙", str(self.device.active))
        self.frames("min")
        self.assertIsNone(self.core.next_delivery(self.now))

    @requires_voice_assets
    def test_interruption_hides_screen_and_keeps_message_unread(self):
        self.leave_message()
        self.frames("min", count=2)
        self.device.schedule(self.now)
        self.assertEqual(self.device.active["text"], "你有一条新留言。")
        self.device.show(self.now, 2)
        self.assertNotIn("鞋柜", str(self.vision.render.call_args))
        self.resolve()
        self.frames("min")
        self.device.schedule(self.now)
        self.assertIn("鞋柜", self.device.active["text"])
        self.device.show(self.now, 1)
        self.assertTrue(self.vision.render.call_args.args[2])
        # 旁人背对镜头，人数为 2，但只识别出收件人的人脸。
        self.frames("min", count=2, n=1)
        self.device.advance(self.now)
        self.device.show(self.now, 2)
        self.assertTrue(self.device.stop.is_set())
        self.assertNotIn("鞋柜", str(self.vision.render.call_args))
        self.resolve()  # 即使底层播放器返回成功，本次仍要当作中断
        self.frames("min")
        self.device.schedule(self.now)
        self.assertIn("鞋柜", self.device.active["text"])
        self.resolve()
        self.assertIsNone(self.core.next_delivery(self.now))
        self.assertNotIn(
            "鞋柜", self.core.execute("read", "min", {"action": "inbox"}, self.now)["text"]
        )

    def test_failed_playback_retries_without_confirming_or_busy_loop(self):
        self.leave_message()
        self.frames("min")
        self.device.schedule(self.now)
        self.audio.speak.side_effect = AudioError("speaker offline")
        with self.assertLogs("xiaosong", "WARNING"):
            self.resolve()
        self.assertGreater(self.device.retry_play, self.now)
        self.assertIsNone(self.core.db.execute("SELECT completed FROM messages").fetchone()[0])
        self.audio.speak.side_effect = None
        self.now = self.device.retry_play
        self.frames("min")
        self.device.schedule(self.now)
        self.assertIn("鞋柜", self.device.active["text"])
        self.resolve()
        self.assertIsNone(self.core.next_delivery(self.now))

    def test_invalid_pending_token_is_discarded_before_microphone_returns(self):
        self.leave_message()
        self.frames("lin")
        self.device.schedule(self.now)
        self.assertEqual(self.device.mode, "listen")
        self.frames("min")
        self.device.schedule(self.now)
        old = self.device.pending["id"]
        self.assertTrue(self.device.stop.is_set())
        # 录音任务尚未回收，临时入镜的旁人使先前领取的凭据失效。
        self.frames("min", count=2, n=1)
        self.device.advance(self.now)
        self.frames("min")
        self.resolve()
        self.device.schedule(self.now)
        self.assertNotEqual(self.device.active["id"], old)
        self.assertIn("鞋柜", self.device.active["text"])
        self.resolve()
        self.assertIsNone(self.core.next_delivery(self.now))

    def test_voice_query_takes_priority_when_return_reminder_becomes_due(self):
        self.begin_audio("小松，下次出门提醒我带充电器")
        self.resolve()
        self.resolve()
        self.frames(n=9)
        self.device.schedule(self.now)
        self.assertEqual(self.device.mode, "listen")
        self.frames("lin")
        self.audio.listening.set()
        self.device.advance(self.now)
        self.device.schedule(self.now)
        self.assertIsNone(self.device.pending)
        self.audio.listening.clear()
        self.client.transcribe.return_value = "小松，出门要带什么"
        self.resolve()
        self.resolve()
        self.assertIn("充电器", self.device.active["text"])
        self.resolve()
        self.assertIsNone(self.core.next_delivery(self.now))

    def test_cloud_failure_uses_local_transcript_once(self):
        self.client.transcribe.side_effect = CloudError("offline")
        self.audio.transcribe.return_value = "小松，十秒后提醒我拿快递"
        self.begin_audio(None)
        with self.assertLogs("xiaosong", "WARNING"):
            self.resolve()
        self.client.transcribe.assert_called_once_with(b"single-audio-turn")
        self.audio.transcribe.assert_called_once_with(b"single-audio-turn")
        self.client.extract.assert_not_called()
        self.assertEqual(self.count_saved(), 1)
        self.assertIn("秒", self.device.active["text"])
        self.resolve()
        self.frames("lin", n=21)
        self.device.schedule(self.now)
        self.assertIn("快递", self.device.active["text"])
        self.resolve()
        self.assertIsNone(self.core.next_delivery(self.now))

    def test_no_success_response_when_both_decoders_fail(self):
        self.client.transcribe.side_effect = CloudError("offline")
        self.audio.transcribe.side_effect = AudioError("ASR unavailable")
        self.begin_audio(None)
        with self.assertLogs("xiaosong", "WARNING"):
            self.resolve()
        self.assertFalse(self.device.active["ok"])
        self.assertEqual(self.count_saved(), 0)

    def test_timeout_discards_late_success_even_if_same_member_stayed(self):
        self.begin_audio("小松，给姐姐留言，旧请求")
        late = self.device.job
        late.set_running_or_notify_cancel()
        self.device.deadline = self.now + 0.1
        self.frames("lin", n=1)
        self.device.advance(self.now)
        late.resolve()
        self.device.advance(self.now)
        self.assertEqual(self.count_saved(), 0)
        self.assertNotIn("旧请求", str(self.device.active))

    def test_untrusted_model_cannot_invent_message_body_or_recipient(self):
        self.client.extract.return_value = dict(
            action="message", recipient="王敏", text="未经指定的正文"
        )
        self.begin_audio("麻烦给姐姐捎个话，别忘记晚饭")
        self.resolve()
        self.client.extract.assert_called_once()
        self.assertEqual(self.count_saved(), 0)
        self.assertFalse(self.device.active["ok"])

    def test_online_failure_keeps_existing_timer_and_cached_weather_until_expiry(self):
        self.core.execute(
            "public",
            "lin",
            dict(action="remind", public=True, text="开会", when=self.now + 1),
            self.now,
        )
        self.device.dialog.update_weather(
            {"summary": "示例天气", "rain": False, "expires_at": self.now + 5}, self.now
        )
        self.cfg["weather"]["enabled"] = True
        with patch.object(runtime, "forecast", side_effect=WeatherError("offline")):
            self.device.update_weather(self.now)
            self.frames("lin")
            self.device.schedule(self.now)
            self.assertEqual(self.device.active["text"], "大家，到开会的时间啦。")
            self.resolve()
            self.device.weather_job.resolve()
            with self.assertLogs("xiaosong", "WARNING"):
                self.device.update_weather(self.now)
        self.assertGreater(self.device.next_weather, self.now)
        session = self.device.dialog
        turn = session.begin(None, self.now)
        weather = session.interpret(turn, "小松，天气怎么样")
        self.assertEqual(session.submit(turn, weather, self.now)["text"], "示例天气")
        self.now += 6
        self.assertFalse(session.submit(session.begin(None, self.now), weather, self.now)["ok"])


class DemoTests(unittest.TestCase):
    def simulator(self, scene):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cfg = load(CONFIG / (scene + ".json"))
        cfg["data_dir"] = temp.name
        sim = Simulator(cfg)
        self.addCleanup(sim.core.close)
        return sim

    def test_home_replay(self):
        sim = self.simulator("home")
        results = {line: " ".join(sim.command(line)) for line in HOME}
        self.assertNotIn("鞋柜", results["/人 min 访客"])
        self.assertIn("鞋柜", results["/人 min"])
        self.assertIn("桌子上", results["小松，电脑在哪"])
        self.assertIn("柜子里", results["小松，笔记本在哪"])
        self.assertNotIn("桌子上", results["小松，笔记本在哪"])
        self.assertEqual(
            sum(row.startswith("自动") and "充电器" in row for row in sim.history), 1
        )
        self.assertIn("开会", results["/等 11"])
        self.assertIn("休息", results["/等 61"])
        self.assertIn("带伞", results["/下雨"])

    def test_office_replay(self):
        sim = self.simulator("office")
        replies = [" ".join(sim.command(line)) for line in OFFICE]
        self.assertIn("王敏", replies[1])
        self.assertIn("王伟", replies[1])
        self.assertIn("王敏", replies[2])
        self.assertNotIn("会议室", replies[4])
        self.assertIn("会议室", replies[5])
        self.assertIn("打印", replies[8])
        self.assertIn("开会", replies[10])
        self.assertIn("打印", replies[-1])  # 访客也能查本场景的共享备忘。

    def test_lost_clarification_does_not_follow_switching_user(self):
        sim = self.simulator("office")
        for line in [
            "/人 lin",
            "小松，给小王留言，晚上聚会",
            "/人 min",
            "/人 lin",
            "小松，王工",
        ]:
            sim.command(line)
        self.assertIsNone(sim.dialog.pending)
        self.assertEqual(sim.core.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 0)

    def test_missing_time_clarified_cancelled_or_expired(self):
        sim = self.simulator("home")
        sim.command("/人 lin")
        sim.command("小松，提醒我拿快递")
        self.assertEqual(sim.dialog.pending["field"], "time")
        sim.command("小松，取消")
        self.assertIsNone(sim.dialog.pending)
        sim.command("小松，提醒我拿快递")
        sim.command("/等 46")
        sim.command("小松，五分钟后")
        self.assertEqual(sim.core.db.execute("SELECT COUNT(*) FROM reminders").fetchone()[0], 0)
        sim.command("小松，提醒我拿快递")
        sim.command("小松，五分钟后")
        self.assertIn("拿快递", str(sim.command("/等 301")))


if __name__ == "__main__":
    unittest.main()
