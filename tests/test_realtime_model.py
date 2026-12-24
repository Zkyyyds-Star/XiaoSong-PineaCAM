"""实时听写协议与本地回退。只用内存中的模拟连接，不读设备配置或密钥。"""

import base64
import json
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from urllib.error import HTTPError

import numpy as np

from xiaosong import cloud, runtime


class RealtimeModelTests(unittest.TestCase):
    def setUp(self):
        self.signer = object()
        self.build = Mock(return_value=SimpleNamespace(headers={"X-Mock": "signed"}))
        self.ws = SimpleNamespace(send=AsyncMock(), recv=AsyncMock())
        manager = MagicMock()
        manager.__aenter__.return_value = self.ws
        self.connect = Mock(return_value=manager)
        self.websockets = SimpleNamespace(__version__="14.2", connect=self.connect)
        modules = {
            "websockets": self.websockets,
            "map_demos": SimpleNamespace(devsig=SimpleNamespace(build=self.build)),
        }
        self.auth = Mock(return_value=("mock", self.signer))
        for override in (
            patch.dict(sys.modules, modules),
            patch.object(cloud, "_credentials", self.auth),
            # 用空字节代替合成的前缀，验证它不会进入本地转写。
            patch.object(cloud.MapClient, "_dictation_audio", lambda self, data: bytes(4) + data),
        ):
            override.start()
            self.addCleanup(override.stop)

    def client(self, **options):
        return cloud.MapClient({"cloud": {"enabled": True, "model": "text-only", **options}})

    def handshake(self, expected, header, **options):
        client = self.client(**options)
        self.assertEqual(client.realtime_model, expected)
        self.assertEqual(client.model, "text-only")
        self.ws.recv.side_effect = [
            json.dumps(evt)
            for evt in (
                {"type": "session.queue_done"},
                {"type": "session.created"},
                {"type": "response.output_text.delta", "text": "西安"},
                {"type": "response.output.delta", "kind": "text", "delta": "几度"},
                {"type": "response.done"},
            )
        ]
        self.assertEqual(client.transcribe(bytes(16)), "西安几度")
        query = "?mode=audio&model=" + expected
        target = "api.modelbest.cn/v1/realtime" + query
        self.connect.assert_called_once()
        self.assertEqual(self.connect.call_args.args, ("wss://" + target,))
        self.assertEqual(self.connect.call_args.kwargs[header], {"X-Mock": "signed"})
        self.build.assert_called_once_with(
            self.signer, "GET", "https://" + target, api_key="mock", sign_query=query
        )
        init, frame = [json.loads(call.args[0]) for call in self.ws.send.await_args_list]
        self.assertEqual(init["type"], "session.init")
        self.assertIs(init["payload"]["config"]["tts_enabled"], False)
        self.assertEqual(set(frame), {"type", "input"})
        self.assertEqual(frame["type"], "input.append")
        self.assertEqual(set(frame["input"]), {"audio"})
        chunk = base64.b64decode(frame["input"]["audio"], validate=True)
        samples = np.frombuffer(chunk, dtype="<f4")
        self.assertEqual(samples.size, 16000)
        self.assertFalse(samples.any())

    def test_default_audio_only_handshake(self):
        self.handshake("MiniCPM-o-5.5", "additional_headers")

    def test_override_also_updates_signed_query_on_older_websockets(self):
        self.websockets.__version__ = "13.1"
        self.handshake("Demo_v2.1", "extra_headers", realtime_model="Demo_v2.1")

    def test_invalid_model_rejected_before_authorization(self):
        invalid = (None, False, 5, {}, "", "-name", "two words", "x/y", "x&mode=video")
        for model in (*invalid, "name\n", "a" * 81):
            with self.subTest(model=model), self.assertRaises(ValueError):
                self.client(realtime_model=model)
        self.assertEqual(self.client(realtime_model="a" * 80).realtime_model, "a" * 80)
        self.auth.assert_not_called()
        self.connect.assert_not_called()

    def test_session_rejection_sends_no_audio(self):
        self.ws.recv.return_value = json.dumps({"type": "error"})
        with self.assertRaises(cloud.CloudError):
            self.client().transcribe(bytes(16))
        self.ws.send.assert_not_awaited()

    def test_truncated_plan_reuses_local_audio_once_before_classification(self):
        device = Mock(guided=False, voices=False)
        device.client.transcribe.return_value = "帮我记一下，我明天。"
        device.audio.transcribe.return_value = "帮我记一下，我明天要去修车"
        device.dialog.interpret.return_value = {"action": "note"}
        turn, pcm = {}, bytes(16)
        with self.assertLogs("xiaosong", level="WARNING"):
            result = runtime.Device.parse_pcm(device, turn, pcm)
        self.assertEqual(result["action"], "note")
        device.client.transcribe.assert_called_once_with(pcm)
        device.audio.transcribe.assert_called_once_with(pcm)
        device.dialog.interpret.assert_called_once_with(
            turn, device.audio.transcribe.return_value, device.client.extract
        )

    def test_handshake_404_falls_back_to_original_local_input_once(self):
        self.connect.return_value.__aenter__.side_effect = HTTPError(
            "https://example.invalid/", 404, "Not Found", {}, None
        )
        device = Mock(client=self.client(), guided=False, voices=False)
        device.audio.transcribe.return_value = "西安几度"
        device.dialog.interpret.return_value = {"action": "weather"}
        pcm = bytes(16)
        turn = {}
        with self.assertLogs("xiaosong", level="WARNING"):
            result = runtime.Device.parse_pcm(device, turn, pcm)
        self.assertEqual(result, {"action": "weather"})
        self.connect.assert_called_once()
        self.ws.send.assert_not_awaited()
        device.audio.transcribe.assert_called_once_with(pcm)
        device.dialog.interpret.assert_called_once_with(turn, "西安几度", device.client.extract)

    def test_local_input_skips_realtime_and_cloud_extraction(self):
        device = Mock(client=self.client(), guided=False, voices=False)
        device.audio.transcribe.return_value = "确认"
        device.dialog.interpret.return_value = {"action": "publish"}
        turn = {"local_input": True}
        runtime.Device.parse_pcm(device, turn, bytes(16))
        device.dialog.interpret.assert_called_once_with(turn, "确认", None)
        self.auth.assert_not_called()
        self.connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
