"""受信人视角的称呼和基于事实的转述。"""

import json
from threading import Event
from unittest import TestCase
from unittest.mock import Mock

from tests import test_runtime as fakes
from xiaosong.cloud import MapClient
from xiaosong.replies import render


class RelayTests(TestCase):
    def setUp(self):
        h = self.h = fakes.RuntimeTests()
        h.setUp()
        self.addCleanup(h.doCleanups)
        h.frames("min")
        result = h.core.execute(
            "role",
            "min",
            dict(action="message", recipient="弟弟", text="记得把雨伞带上哦"),
            h.now,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["facts"]["收件人"], "弟弟")
        h.frames("lin")
        item = h.core.next_delivery(h.now)
        self.req = item["reply"]
        self.client = Mock()
        self.client.speech.return_value = b"sample"
        self.client.faithful.return_value = True

    def test_uses_listener_relation_and_preserves_original(self):
        facts = json.loads(self.req.facts())
        self.assertEqual(facts, {"留言": [{"来自": "姐姐", "原话": "记得把雨伞带上哦"}]})
        self.client.compose.return_value = "姐姐提醒你，出门记得带伞哦。"
        text, _ = render(self.client, self.req, Event())
        self.assertEqual(text, "小林主人，姐姐提醒你，出门记得带伞哦。")
        self.client.faithful.assert_called_once()
        self.assertEqual(self.h.core._unread("lin")[0]["body"], "记得把雨伞带上哦")

    def test_perspective_or_speaker_errors_get_one_redraft(self):
        for bad in (
            "姐姐让我去送伞。",
            "妈妈提醒你带伞。",
            "姐姐说不要带伞。",
            "姐姐说下午3点带伞。",
        ):
            self.client.compose.side_effect = [bad, "姐姐叮嘱你，别忘了带伞。"]
            self.assertEqual(
                render(self.client, self.req, Event())[0], "小林主人，姐姐叮嘱你，别忘了带伞。"
            )
            self.assertTrue(self.client.compose.call_args.kwargs["retry"])

    def test_refuse_semantic_drift(self):
        self.client.compose.return_value = "姐姐说她把车开走了。"
        self.client.faithful.return_value = False
        self.assertEqual(render(self.client, self.req, Event())[0], self.req.source)
        self.client.speech.assert_called_once_with(self.req.source)

    def test_verifier_rejects_unexpected_results(self):
        client = MapClient({"cloud": {"enabled": True, "replies": True}})
        for answer in ("NO", "听起来可以", "YES", "YES not sure"):
            client._post = Mock(
                return_value=json.dumps(
                    {"choices": [{"message": {"content": answer}}]}
                ).encode()
            )
            self.assertEqual(
                client.faithful("message", self.req.facts(), "姐姐提醒你带伞。"),
                answer == "YES",
            )

    def test_cancellation_prevents_synthesis(self):
        stop = Event()

        def cancel(kind, source):
            stop.set()
            return "姐姐提醒你带伞。"

        self.client.compose.side_effect = cancel
        self.assertIsNone(render(self.client, self.req, stop))
        self.client.speech.assert_not_called()
