"""本地业务流测试。使用虚构编号、临时 SQLite 和注入的时间，不接触摄像头或网络。"""

import unittest
from tempfile import TemporaryDirectory

from xiaosong.core import Core


class CoreTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.settings = {
            "scene": "home",
            "data_dir": directory.name,
            "timezone": "Asia/Shanghai",
            "members": [
                {"id": "lin", "name": "小林"},
                {"id": "min", "name": "王敏", "aliases": ["王工", "小王"]},
                {"id": "wen", "name": "王文", "aliases": ["小王"]},
            ],
            "relations": [
                {"speaker": "lin", "alias": "姐姐", "target": "min"},
                {"speaker": "wen", "alias": "姐姐", "target": "lin"},
                {"speaker": "wen", "alias": "阿姨", "target": "min"},
            ],
            "item_aliases": {"电脑": "笔记本"},
        }
        self.core = Core(self.settings)
        self.addCleanup(lambda: self.core.close())
        self.t = 1_800_000_000.0

    def reopen(self, **settings):
        self.core.close()
        self.core = Core({**self.settings, **settings})

    def frames(self, *ids, duration=1.0, count=None):
        # 每半秒一帧，短暂停留、相机断流和长时间离开分开模拟。
        total = len(ids) if count is None else count
        self.core.observe(list(ids), total, self.t)
        for _ in range(round(duration / 0.5)):
            self.t += 0.5
            self.core.observe(list(ids), total, self.t)

    def ask(self, action, request_id="r", **fields):
        return self.core.execute(
            request_id, self.core.actor, dict(action=action, **fields), self.t
        )

    def take(self):
        return self.core.next_delivery(self.t)

    def finish(self, result, completed=True):
        self.core.finish(result.get("id") or result["delivery_id"], completed, self.t)

    def msg(self, who="姐姐", body="外套在门边", request="send"):
        return self.ask("message", request, recipient=who, text=body)

    def test_recipient_depends_on_speaker_and_conflicts_require_clarification(self):
        self.frames("lin")
        self.assertEqual(self.msg("小王")["clarify"], "recipient")
        self.assertEqual(self.msg("叔叔")["clarify"], "recipient")
        self.assertEqual(self.core.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 0)
        self.assertTrue(self.msg()["ok"])  # 同一请求的澄清
        self.assertTrue(self.msg("王工", "柜子里", "alias")["ok"])
        self.frames("wen")
        self.assertTrue(self.msg("姐姐", "小林的信", "relative")["ok"])
        self.assertTrue(self.msg("阿姨", "王敏的信", "relative2")["ok"])
        self.assertIsNone(self.take())
        self.frames("min")
        inbox = self.ask("inbox")
        for content in ["外套在门边", "柜子里", "王敏的信"]:
            self.assertIn(content, inbox["text"])
        self.assertNotIn("小林的信", inbox["text"])
        self.finish(inbox)
        self.frames("lin")
        self.assertIn("小林的信", self.take()["text"])

    def test_group_notice_does_not_read_body_or_reveal_it(self):
        self.frames("lin")
        self.msg()
        self.frames("min", count=2)  # 另一个人背对镜头
        self.assertIsNone(self.core.actor)
        item = self.take()
        self.assertTrue(item["notice"])
        self.assertIsNone(item["recipient"])
        self.assertEqual(item["text"], "你有一条新留言。")
        self.finish(item)
        self.assertIsNone(self.take())
        self.frames("min", duration=0.5)
        self.assertIsNone(self.take())  # 单人时间不足
        self.frames("min")
        item = self.take()
        self.assertEqual(item["recipient"], "min")
        self.assertIn("外套在门边", item["text"])
        self.frames("min", "lin", duration=0)
        self.finish(item)  # 播报中遇到旁人，即使误报成功也不能已读
        self.frames("min")
        retry = self.take()
        self.assertNotEqual(retry["id"], item["id"])
        self.finish(item)
        self.assertIsNone(self.take())  # 旧凭据不能覆盖正在播放的新凭据
        self.finish(retry, False)
        final = self.take()
        self.finish(final)
        self.assertIsNone(self.take())
        self.assertNotIn("delivery_id", self.ask("inbox"))

    def test_directed_message_needs_valid_identity(self):
        self.frames("lin", duration=0.5)
        self.assertFalse(self.msg()["ok"])
        self.frames("lin")
        command = {"action": "message", "recipient": "王工", "text": "不要投错"}
        self.assertFalse(self.core.execute("x", "wen", command, self.t)["ok"])
        self.frames("guest")
        self.assertIsNone(self.core.actor)
        self.assertFalse(self.core.execute("x", "lin", command, self.t)["ok"])
        self.frames("lin")
        self.t += 3
        self.assertFalse(self.core.execute("x", "lin", command, self.t)["ok"])
        self.assertIsNone(self.core.actor)
        self.frames("lin")
        self.core.observe([], -1, self.t)
        self.assertIsNone(self.core.actor)
        self.assertFalse(self.core.execute("x", "lin", command, self.t)["ok"])

    def test_departure_requires_absence_and_next_stable_recognition(self):
        self.frames("lin")
        self.ask("remind", when="return", text="带充电器", public=False)
        self.frames("lin", duration=4)
        self.assertIsNone(self.take())
        self.frames(duration=2)
        self.frames("lin")
        self.assertIsNone(self.take())
        self.frames(count=1, duration=4)  # 人还在，只是看不见脸
        self.frames("lin")
        self.assertIsNone(self.take())
        self.frames(duration=1)
        self.t += 8  # 相机卡顿不算真正离开
        self.frames(duration=1)
        self.frames("lin")
        self.assertIsNone(self.take())
        self.frames(duration=3)
        self.frames("wen")
        self.assertIsNone(self.take())
        self.frames("lin", "wen")
        notice = self.take()
        self.assertEqual(notice["text"], "你有一条新提醒。")
        self.finish(notice)
        self.frames("lin")
        item = self.take()
        self.assertIn("充电器", item["text"])
        self.finish(item)
        self.frames(duration=4)
        self.frames("lin")
        self.assertIsNone(self.take())

    def test_query_preview_does_not_cancel_or_duplicate_automatic_reminder(self):
        self.frames("lin")
        self.ask("remind", when="return", text="带伞")
        self.ask("remind", "later", when=self.t + 60, text="看书")
        preview = self.ask("reminders")
        self.assertIn("带伞", preview["text"])
        self.assertNotIn("delivery_id", preview)
        self.frames(duration=4)
        self.frames("lin")
        due = self.ask("reminders")
        self.assertIsNone(self.take())
        self.finish(due)
        self.assertIsNone(self.take())
        preview = self.ask("reminders")
        self.assertNotIn("带伞", preview["text"])
        self.assertIn("看书", preview["text"])

    def test_restart_recovers_due_work_without_marking_absence_or_interruption(self):
        self.frames("lin")
        self.ask("remind", when=self.t + 4, text="拿快递")
        self.ask("remind", "later", when="return", text="拿钥匙")
        self.reopen()
        self.t += 30
        self.frames("wen")
        self.assertIn("快递", self.take()["text"])
        self.reopen()  # 断电，没有 finish
        self.frames("lin")
        self.finish(self.take())
        self.reopen()
        self.frames("lin")
        self.assertIsNone(self.take())
        self.frames(duration=3)
        self.reopen()
        self.frames("lin")
        self.assertIn("钥匙", self.take()["text"])

    def test_shared_log_latest_record_competing_items_and_isolated_scene(self):
        self.frames("lin")
        self.ask("remember", item="会议笔记本", text="桌上")
        self.frames("min")
        self.ask("remember", "update", item="会议笔记本", text="柜子里")
        self.frames("lin")
        found = self.ask("recall", item="电脑")
        self.assertIn("柜子里", found["text"])
        self.assertNotIn("桌上", found["text"])
        self.ask("remember", "another", item="绘画笔记本", text="前台")
        self.assertEqual(self.ask("recall", item="笔记本")["clarify"], "item")
        self.assertIn("柜子里", self.ask("recall", item="会议笔记本")["text"])
        self.ask("remember", "memo", item="演示资料", text="已经打印了")
        self.frames("wen")
        self.assertIn("已经打印", self.ask("recall", item="演示资料")["text"])
        self.assertIn("没记", self.ask("recall", item="螺丝刀")["text"])
        self.frames("guest")
        self.assertIsNone(self.core.actor)
        self.assertIn("柜子里", self.ask("recall", item="会议笔记本")["text"])
        before = self.core.db.total_changes
        self.assertFalse(self.ask("remember", "visitor", item="钥匙", text="门口")["ok"])
        self.assertFalse(self.ask("remember", "edit", item="演示资料", text="已作废")["ok"])
        self.assertEqual(self.core.db.total_changes, before)
        self.assertIn("没记", self.ask("recall", item="钥匙")["text"])
        self.assertIn("已经打印", self.ask("recall", item="演示资料")["text"])
        self.frames("lin")
        self.assertTrue(self.ask("remember", "member", item="钥匙", text="门口")["ok"])
        self.reopen(scene="office")
        self.frames("lin")
        self.assertIn("没记", self.ask("recall", item="会议笔记本")["text"])
        self.assertIn("没记", self.ask("recall", item="钥匙")["text"])
        self.assertTrue(self.ask("remember", item="会议笔记本", text="会议室")["ok"])
        self.reopen()
        self.frames("lin")
        self.assertIn("柜子里", self.ask("recall", item="会议笔记本")["text"])
        self.assertIn("门口", self.ask("recall", item="钥匙")["text"])

    def test_public_information_requires_a_member_for_creation_and_updates(self):
        for kind, item, initial, updated in (
            ("fact", "营业时间", "上午九点", "上午十点"),
            ("price", "拿铁", "每杯15元", "每杯18元"),
            ("wifi", "访客WiFi密码", "DemoTest1", "DemoTest2"),
        ):
            with self.subTest(kind=kind):
                self.frames()
                create = dict(action="publish", kind=kind, item=item, text=initial)
                before = self.core.db.total_changes
                self.assertFalse(self.core.execute(kind, None, create, self.t)["ok"])
                self.assertEqual(self.core.db.total_changes, before)
                self.frames("lin")
                self.assertTrue(self.core.execute(kind, "lin", create, self.t)["ok"])
                self.frames()
                change = dict(create, text=updated)
                before = self.core.db.total_changes
                self.assertFalse(self.core.execute(kind + "2", None, change, self.t)["ok"])
                self.assertEqual(self.core.db.total_changes, before)
                self.assertIn(initial, str(self.ask("lookup", kind=kind, item=item)))
                result = self.core.execute(
                    kind + "2", "wen", change, self.t, verified_speaker="wen"
                )
                self.assertTrue(result["ok"], result)
                self.assertIsNone(self.core.actor)
                found = self.ask("lookup", kind=kind, item=item)
                self.assertTrue(found["ok"], found)
                self.assertIn(updated, str(found))
                self.assertNotIn(initial, str(found))

    def test_rain_is_deduplicated_expires_and_requires_presence(self):
        def rain(req, slot, expiry):
            return self.core.execute(
                req,
                None,
                dict(action="rain", slot=slot, text="带伞", expires_at=expiry),
                self.t,
            )

        self.assertFalse(rain("bad", "hour0", self.t)["ok"])
        rain("0", "hour0", self.t + 2)
        self.assertIsNone(self.take())
        self.t += 5
        self.frames("guest")
        self.assertIsNone(self.take())
        rain("1", "hour1", self.t + 60)
        rain("2", "hour1", self.t + 60)
        item = self.take()
        self.assertIsNone(item["recipient"])
        self.finish(item)
        self.reopen()
        rain("3", "hour1", self.t + 60)
        self.frames("guest")
        self.assertIsNone(self.take())

    def test_personal_timer_at_exact_minute_does_not_need_recipient(self):
        for count, ids in ((0, []), (1, ["min"]), (2, ["lin", "min"]), (-1, [])):
            with self.subTest(count=count):
                self.frames("lin")
                due = self.t + 60
                self.assertTrue(self.ask("remind", str(count), when=due, text="喝水")["ok"])
                self.t = due - 0.1
                self.core.observe(ids, count, self.t)
                self.assertIsNone(self.take())
                self.t = due
                item = self.take()
                self.assertEqual(item["text"], "小林，喝口水，歇一歇吧。")
                self.assertIsNone(item["recipient"])
                self.assertFalse(item["notice"])
                self.core.observe([], -1, self.t)
                self.assertIsNone(self.take())
                self.finish(item)
                self.assertIsNone(self.take())

    def test_timed_reminder_does_not_expose_leave_reminders_or_messages(self):
        self.frames("lin")
        self.ask("remind", "a", when="return", text="出门事项")
        self.ask("remind", "b", when=self.t + 1, text="喝水")
        self.msg(body="私密留言")
        self.frames(duration=4)
        self.frames("min", "lin")
        timer = self.take()
        self.assertEqual(timer["text"], "小林，喝口水，歇一歇吧。")
        self.finish(timer, False)
        self.finish(self.take())
        for _ in range(2):
            notice = self.take()
            self.assertTrue(notice["notice"])
            self.assertNotIn("出门事项", notice["text"])
            self.assertNotIn("私密留言", notice["text"])
            self.finish(notice)
        self.assertIsNone(self.take())

    def test_public_timer_can_play_without_camera(self):
        self.frames("lin")
        for bad in (True, "return", None, float("nan"), self.t - 1):
            self.assertEqual(
                self.ask("remind", when=bad, text="开会", public=True)["clarify"], "time"
            )
        self.assertTrue(self.ask("remind", when=self.t + 5, text="开会", public=True)["ok"])
        self.core.observe([], -1, self.t)
        self.t += 6
        announcement = self.take()
        self.assertEqual(announcement["text"], "大家，到开会的时间啦。")
        self.assertIsNone(announcement["recipient"])
        self.finish(announcement)
        self.assertIsNone(self.take())

    def test_new_forecast_replaces_only_unplayed_rain(self):
        self.frames("lin")
        self.ask("remind", when=self.t + 10, text="开会", public=True)

        def update():
            intent = dict(action="rain", slot="hour", text="带伞", expires_at=self.t + 5)
            return self.core.execute("weather", None, intent, self.t)

        self.assertTrue(update()["ok"])
        self.core.clear_rain()
        self.assertIsNone(self.take())
        self.t += 10
        self.frames("lin")
        self.assertTrue(update()["ok"])
        pending = [self.take()]
        self.finish(pending[0])
        pending.append(self.take())
        self.finish(pending[1])
        self.assertEqual(
            {entry["text"] for entry in pending}, {"大家，带伞", "大家，到开会的时间啦。"}
        )
        self.assertEqual(sum(entry.get("weather", False) for entry in pending), 1)
        self.core.clear_rain()
        self.assertTrue(update()["ok"])
        self.assertIsNone(self.take())

    def test_disappearing_frame_during_sensitive_read_keeps_item_unread(self):
        self.frames("lin")
        self.msg()
        self.frames("min")
        reading = self.ask("inbox")
        self.t += 4
        self.finish(reading)
        self.assertIsNone(self.core.actor)
        self.frames("min")
        self.assertIn("外套在门边", self.take()["text"])

    def test_idempotent_requests_are_not_content_deduplication(self):
        self.frames("lin")
        self.msg()
        self.reopen()
        self.frames("lin")
        self.msg()
        self.msg(request="again")
        self.frames("min")
        self.assertFalse(self.msg()["ok"])  # 身份改变后不能复用这个请求
        self.assertEqual(self.ask("inbox")["text"].count("外套在门边"), 2)
        data = self.core.db.execute("SELECT * FROM events").fetchall()
        self.assertEqual(len(data), 2)
        self.assertNotIn("外套在门边", str([tuple(row) for row in data]))

    def test_template_and_member_configuration_survive_restart(self):
        self.core.set_template("lin", "lin.bin", "example")
        with self.assertRaises(ValueError):
            self.core.set_template("visitor", "guest.bin", "example")
        self.reopen()
        self.assertEqual(
            self.core.db.execute("SELECT reference FROM face_templates").fetchone()[0],
            "lin.bin",
        )
        self.reopen(members=self.settings["members"][:1], relations=[])
        self.frames("min")
        self.assertIsNone(self.core.actor)
        self.frames("lin")
        self.assertEqual(self.msg("王工")["clarify"], "recipient")


if __name__ == "__main__":
    unittest.main()
