"""不使用真实成员的临时设备。确认补录建议与留言回执的边界。"""
from unittest import TestCase
from unittest.mock import Mock
from tests import test_runtime as fakes
from xiaosong.touch import Touch


class FieldUI(TestCase):
    def setUp(self):
        self.h = h = fakes.RuntimeTests()
        h.setUp()
        self.addCleanup(h.doCleanups)
        d = self.d = h.device
        self.ui = d.menu = Touch(d)
        d.touch = Mock()
        h.vision.render_menu = Mock()
        h.vision.templates = {"lin": [0, 1, 2]}
        h.vision.can_supplement = lambda m: m == "lin"
        h.vision.face_present = True
        d.mode = "listen"
        d.ready.set()
        self.ui.show(h.now)

    def flicker(self):
        h = self.h
        h.frames("lin")
        for i in range(3):
            h.frames(n=1, count=1)
            h.frames("lin", n=2)

    def test_proactive_offer_has_no_authority_and_cools_down(self):
        h, ui = self.h, self.ui
        self.flicker()
        ui.show(h.now)
        self.assertEqual(ui.page, "face_help")
        self.assertIsNone(ui.owner)
        self.assertIsNone(self.d.control)
        ui.activate("back", h.now)
        self.flicker()
        ui.show(h.now)
        self.assertEqual(ui.page, "home")

    def test_stranger_or_multiple_people_do_not_get_prompt(self):
        h, ui = self.h, self.ui
        h.frames(count=1, n=14)
        ui.show(h.now)
        self.assertEqual(ui.page, "home")
        self.flicker()
        h.frames("lin", count=2, n=1)
        ui.show(h.now)
        self.assertEqual(ui.page, "home")

    def test_new_mail_and_timers_take_priority(self):
        self.flicker()
        self.d.pending = {"arrival": "lin"}
        self.ui.show(self.h.now)
        self.assertEqual(self.ui.page, "home")
        self.d.pending = None
        self.d.timer = (1, self.h.now + 5)
        self.ui.show(self.h.now)
        self.assertEqual(self.ui.page, "home")

    def test_fresh_identity_for_shortcut(self):
        h, ui = self.h, self.ui
        self.flicker()
        ui.show(h.now)
        self.d.voices = False
        ui.activate("supplement", h.now)
        self.assertIsNone(self.d.control)
        h.frames("lin")
        ui.gate("supplement", h.now)
        self.assertEqual(self.d.control, ("enroll", "supplement", "lin", "lin"))

    def test_member_menu_retains_explicit_replace(self):
        self.ui.gate("members", self.h.now)
        i = next(i for i, (_, value) in enumerate(self.ui.rows) if value == "lin")
        self.ui.select_row(str(i), self.h.now)
        self.assertEqual(set(dict(self.ui.items)), {"face", "voice", "supplement", "rename"})

    def interrupt(self):
        h, d = self.h, self.d
        h.frames("min")
        self.assertTrue(h.core.execute("letter", "min", dict(
            action="message", recipient="弟弟", text="记得带伞"
        ), h.now, verified_speaker="min")["ok"])
        h.frames("lin")
        item = h.core.next_delivery(h.now)
        d.start_voice(item, h.now)
        self.assertIsNotNone(d.receipt)
        h.frames(n=1)
        d.job.resolve()
        d.advance(h.now)
        d.mode = "listen"
        d.ready.set()
        d.show(h.now, 0)
        self.assertEqual(self.ui.page, "heard")
        self.assertIsNone(d.auto_delivery(h.now))

    def test_interrupted_body_requires_deliberate_owner_receipt(self):
        self.interrupt()
        self.ui.activate("heard", self.h.now)
        self.assertIsNotNone(self.d.receipt)
        self.h.frames("lin")
        self.ui.activate("heard", self.h.now)
        self.assertIsNone(self.d.receipt)
        self.assertIsNone(self.d.auto_delivery(self.h.now))
        self.assertIsNotNone(self.h.core.db.execute(
            "SELECT completed FROM messages"
        ).fetchone()[0])

    def test_retry_never_marks_read(self):
        self.interrupt()
        self.h.frames("lin")
        self.ui.activate("again", self.h.now)
        self.assertIsNotNone(self.d.auto_delivery(self.h.now))

    def test_timeout_does_not_sign(self):
        self.interrupt()
        self.h.now += 32
        self.h.frames("lin")
        self.assertEqual(self.ui.page, "home")
        self.assertIsNotNone(self.d.auto_delivery(self.h.now))

