"""物品追问使用本地候选与临时 SQLite，不调用网络、摄像头或声纹模型。"""

from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from xiaosong.core import Core
from xiaosong.session import Session


class ItemDialogTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        cfg = {
            "scene": "home",
            "data_dir": folder.name,
            "members": [{"name": "小林", "id": "lin"}, {"name": "小安", "id": "an"}],
            "cloud": {"primary_intent": True},
        }
        self.core = Core(cfg)
        self.addCleanup(self.core.close)
        self.dialog = Session(cfg, self.core)
        self.now = 1_800_000_000.0
        self.seed("蓝色笔记本", "在抽屉")
        self.seed("红色笔记本", "在柜子")

    def seed(self, item, body):
        intent = dict(action="remember", item=item, text=body)
        saved = self.core.execute(item, "an", intent, self.now, verified_speaker="an")
        self.assertTrue(saved["ok"], saved)

    def face(self):
        self.core.observe(["lin"], 1, self.now)
        self.now += 1
        self.core.observe(["lin"], 1, self.now)
        self.assertEqual(self.core.actor, "lin")

    def by_voice(self, turn, intent, now=None):
        return self.dialog.submit_verified(
            turn, intent, self.now if now is None else now, speaker="lin", count=0
        )

    def start(self, writing=True, speaker=None):
        turn = self.dialog.begin(self.core.actor, self.now)
        intent = dict(action="recall", item="笔记本", synonyms=["电脑"])
        if writing:
            intent.update(action="remember", text="在客厅茶几上")
        result = self.dialog.submit_verified(turn, intent, self.now, speaker, count=1)
        self.assertFalse(result["ok"])
        self.assertEqual(result["clarify"], "item")
        self.assertEqual(self.dialog.pending["choices"], result["choices"])
        self.assertNotIn("synonyms", self.dialog.pending["intent"])
        self.assertEqual(intent["synonyms"], ["电脑"])
        return turn["id"]

    def answer(self, words):
        turn = self.dialog.begin(self.core.actor, self.now)
        extract = Mock(side_effect=AssertionError("追问应在本地处理"))
        intent = self.dialog.interpret(turn, words, extract)
        extract.assert_not_called()
        self.assertNotIn("synonyms", intent)
        return turn, intent

    def count(self):
        return self.core.db.execute("SELECT count(*) FROM memos").fetchone()[0]

    def test_anonymous_write_cannot_create_a_draft_or_change_existing_items(self):
        before = self.core.db.total_changes
        for item in ("笔记本", "红色笔记本", ""):
            with self.subTest(item=item):
                turn = self.dialog.begin(None, self.now)
                intent = dict(action="remember", item=item, text="在客厅茶几上")
                answer = self.dialog.submit_verified(turn, intent, self.now, count=0)
                self.assertFalse(answer["ok"])
                self.assertNotIn("choices", answer)
                self.assertIsNone(self.dialog.pending)
                self.assertEqual(self.core.db.total_changes, before)
        self.assertEqual(self.count(), 2)

    def test_verified_write_keeps_original_id_author_text_and_candidate_name(self):
        request = self.start(speaker="lin")
        self.assertEqual(self.dialog.pending["choices"], ["红色笔记本", "蓝色笔记本"])
        turn, intent = self.answer("小松，我说的是蓝色的那个。")
        self.assertEqual(
            intent, dict(action="remember", item="蓝色笔记本", text="在客厅茶几上")
        )
        answer = self.by_voice(turn, intent)
        self.assertTrue(answer["ok"])
        self.assertNotIn("recipient", answer)
        self.assertIsNone(self.dialog.pending)
        row = self.core.db.execute(
            "SELECT author,item,body FROM memos JOIN events ON memos.id=events.item_id "
            "WHERE events.request_id=?",
            (request,),
        ).fetchone()
        self.assertEqual(tuple(row), ("lin", "蓝色笔记本", "在客厅茶几上"))
        self.assertFalse(self.by_voice(turn, intent)["ok"])
        self.assertEqual(self.count(), 3)

    def test_voice_write_requires_a_new_verification_for_each_choice(self):
        before = self.core.db.total_changes
        for words in ("第二个", "新物品"):
            with self.subTest(words=words):
                self.start(speaker="lin")
                turn, intent = self.answer(words)
                answer = self.dialog.submit_verified(turn, intent, self.now, count=0)
                self.assertFalse(answer["ok"])
                self.assertEqual(self.core.db.total_changes, before)
                self.assertIsNone(self.core.actor)
                self.assertIsNone(self.dialog.pending)
        self.assertEqual(self.count(), 2)

    def test_local_queries_use_original_order_full_names_and_unique_qualifiers(self):
        self.seed("红色会议笔记本", "在前台")
        for words, expected in [
            ("第一个", "前台"),
            ("我选第２本", "柜子"),
            ("三", "抽屉"),
            ("红色笔记本", "柜子"),
            ("红色的笔记本", "柜子"),
            ("蓝色的", "抽屉"),
            ("会议的", "前台"),
            ("会议用的", "前台"),
        ]:
            with self.subTest(words=words):
                self.start(writing=False)
                turn, intent = self.answer(words)
                self.assertEqual(intent["action"], "recall")
                result = self.dialog.submit(turn, intent, self.now)
                self.assertTrue(result["ok"], result)
                self.assertIn(expected, result["text"])
                self.assertIsNone(self.dialog.pending)
        self.assertEqual(self.count(), 3)

    def test_ambiguous_or_invalid_replies_never_reach_core_or_extend_deadline(self):
        self.seed("红色会议笔记本", "在前台")
        self.start(speaker="lin")
        prev = self.dialog.pending
        expires = prev["expires"]
        with patch.object(self.core, "execute") as execute:
            for words in (
                "是",
                "红色的",
                "笔记本",
                "第四个",
                "不要第一个",
                "第一个和第二个",
                "蓝色的，再给小林留言",
                "换成钢笔",
                "不是新物品",
            ):
                self.now += 1
                turn, intent = self.answer(words)
                result = self.by_voice(turn, intent)
                self.assertFalse(result["ok"])
                self.assertEqual(result["clarify"], "item")
                self.assertIs(self.dialog.pending, prev)
                self.assertEqual(self.dialog.pending["expires"], expires)
            execute.assert_not_called()
        turn, intent = self.answer("第三个")
        self.assertTrue(self.by_voice(turn, intent)["ok"])
        self.assertEqual(self.count(), 4)

    def test_confirmation_only_resolves_one_candidate(self):
        self.seed("保温壶", "在前台")
        self.face()
        query = dict(action="remember", item="暖水瓶", text="在办公室", synonyms=["保温壶"])
        response = self.dialog.submit(self.dialog.begin("lin", self.now), query, self.now)
        self.assertEqual(response["choices"], ["保温壶"])
        response["choices"].append("不能临时插入")
        turn, intent = self.answer("是的")
        self.assertEqual(intent, dict(action="remember", item="保温壶", text="在办公室"))
        self.assertTrue(self.dialog.submit(turn, intent, self.now)["ok"])

    def test_new_item_only_on_explicit_local_confirmation_of_a_write(self):
        self.face()
        request = self.start()
        for words in ("新物品", "这是新物品"):
            turn, intent = self.answer(words)
            self.assertEqual(
                intent,
                dict(action="remember", item="笔记本", text="在客厅茶几上", new_item=True),
            )
        self.assertTrue(self.dialog.submit(turn, intent, self.now)["ok"])
        self.assertEqual(
            self.core.db.execute(
                "SELECT item FROM memos JOIN events ON memos.id=events.item_id "
                "WHERE events.request_id=?",
                (request,),
            ).fetchone()[0],
            "笔记本",
        )
        fresh = self.dialog.begin("lin", self.now)
        self.assertFalse(self.dialog.submit(fresh, intent, self.now)["ok"])
        self.assertEqual(self.count(), 3)

    def test_query_cannot_be_converted_to_a_write(self):
        self.start(writing=False)
        turn, intent = self.answer("这是新物品")
        self.assertNotIn("new_item", intent)
        self.assertFalse(self.dialog.submit(turn, intent, self.now)["ok"])
        turn, intent = self.answer("第二个")
        intent.update(action="remember", text="错放在别处")
        self.assertFalse(self.dialog.submit(turn, intent, self.now)["ok"])
        self.assertEqual(self.count(), 2)

    def test_cancel_and_timeout_prevent_late_reply_from_writing(self):
        self.start(speaker="lin")
        old, choice = self.answer("第二个")
        turn, cancel = self.answer("取消")
        self.assertIn("取消", self.dialog.submit(turn, cancel, self.now)["text"])
        self.assertIsNone(self.dialog.pending)
        self.start(speaker="lin")
        current = self.dialog.pending
        self.assertFalse(self.by_voice(old, choice)["ok"])
        self.assertIs(self.dialog.pending, current)
        turn, choice = self.answer("第一个")
        self.assertFalse(self.by_voice(turn, choice, self.now + 46)["ok"])
        self.assertIsNone(self.dialog.pending)
        self.assertEqual(self.count(), 2)

    def test_switching_face_or_speaker_invalidates_previous_item_selection(self):
        self.start(speaker="lin")
        turn, choice = self.answer("第二个")
        reply = self.dialog.submit_verified(turn, choice, self.now, speaker="an", count=0)
        self.assertFalse(reply["ok"])
        self.assertIsNone(self.dialog.pending)
        self.start(speaker="lin")
        turn, choice = self.answer("第一个")
        turn["changed"] = True
        self.assertFalse(self.by_voice(turn, choice)["ok"])
        self.face()
        self.start()
        self.assertIsNone(self.dialog.begin("an", self.now)["pending"])
        self.assertEqual(self.count(), 2)

    def test_old_missing_item_prompt_still_accepts_a_free_form_name(self):
        self.face()
        turn = self.dialog.begin("lin", self.now)
        blank = dict(action="remember", item="", text="在西门")
        self.assertEqual(self.dialog.submit(turn, blank, self.now)["clarify"], "item")
        self.assertNotIn("choices", self.dialog.pending)
        turn, intent = self.answer("快递")
        self.assertEqual(intent["item"], "快递")
        self.assertTrue(self.dialog.submit(turn, intent, self.now)["ok"])

    def test_voice_only_missing_item_prompt_rechecks_member_before_storing_name(self):
        for speaker in (None, "an", "lin"):
            with self.subTest(speaker=speaker):
                before = self.core.db.total_changes
                turn = self.dialog.begin(None, self.now)
                blank = dict(action="remember", item="", text="在西门")
                self.assertEqual(self.by_voice(turn, blank)["clarify"], "item")
                turn, intent = self.answer("快递")
                self.assertEqual(intent["item"], "快递")
                reply = self.dialog.submit_verified(
                    turn, intent, self.now, speaker=speaker, count=0
                )
                self.assertEqual(reply["ok"], speaker == "lin", reply)
                if speaker != "lin":
                    self.assertEqual(self.core.db.total_changes, before)
                self.assertIsNone(self.dialog.pending)
        row = self.core.db.execute("SELECT author,body FROM memos WHERE item='快递'").fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(tuple(row), ("lin", "在西门"))
        self.assertEqual(self.count(), 3)
