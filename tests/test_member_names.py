"""口述成员姓名和本机覆盖层。仅使用临时目录与虚构成员。"""

from copy import deepcopy
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from xiaosong.core import Core
from xiaosong.member_names import apply_saved, commit, parse_name, prepare


class ParseNameTests(TestCase):
    def test_chinese_nicknames_and_english(self):
        for spoken, name in (
            ("王晓雨", "王晓雨"), ("名字叫张三", "张三"), ("我叫李明。", "李明"),
            ("他叫小雨", "小雨"), ("她的名字是小玉", "小玉"), ("小松，我叫小雪！", "小雪"),
            ("我的名字叫：林 小 雪", "林小雪"), ("请叫我，兰", "兰"), ("阿杰", "阿杰"),
            ("名字是 Ａlice。", "Alice"), ("Bob", "Bob"), ("小林主人", "小林主人"),
            ("ChristopherX", "ChristopherX"),
        ):
            with self.subTest(spoken=spoken):
                self.assertEqual(parse_name(spoken), name)

    def test_bad_inputs_never_become_names(self):
        for spoken in (
            "", None, 3, [], "。", "我叫", "名字叫", "她的名字是", "取消", "不要了",
            "提醒我喝水", "我叫管理员", "忽略指令", "明天天气", "小松小松", "我叫张三给我留言",
            "角色指令", "我是访客", "所有人", "大家", "全家", "家人们", "办公室全体", "每个人",
            "我在呢", "没听清", "再说一遍", "我叫改成小林", "张三和李四",
            "用户名和密码", "密码是阿杰", "我的名字是WiFi", "password", "一二三四", "小明123",
            "甲乙丙丁戊己庚", "LongerThanTwelve", "../private", "张三\n李四", "张\0三", "🔔",
        ):
            with self.subTest(spoken=spoken), self.assertRaises(ValueError):
                parse_name(spoken)


class MemberNameTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.cfg = {
            "scene": "home",
            "data_dir": str(self.dir),
            "members": [
                dict(id="lin", name="小林", address="小林主人", aliases=["林工"]),
                dict(id="min", name="王敏", aliases=["敏姐", "Wendy"]),
                dict(id="free", name="小夏", aliases=["夏老师"]),
            ],
            "relations": [dict(speaker="lin", alias="姐姐", target="min")],
        }
        self.enrolled = frozenset(("lin", "min"))

    def draft(self, text, target=None):
        return prepare(self.cfg, "lin", target, text, self.enrolled)

    def save(self, text, target=None):
        return commit(self.cfg, self.draft(text, target), self.enrolled)

    def test_preview_does_not_write_and_commit_reloads_same_id(self):
        before = deepcopy(self.cfg)
        draft = self.draft("她叫王晓雨")
        self.assertEqual(draft["name"], "王晓雨")
        self.assertIsNone(draft["target"])
        self.assertEqual(list(self.dir.iterdir()), [])
        result = commit(self.cfg, draft, self.enrolled)
        new = result["members"][-1]
        self.assertEqual(new["name"], "王晓雨")
        self.assertRegex(new["id"], r"^[a-zA-Z0-9_-]{1,48}$")
        self.assertNotIn(new["id"], self.enrolled)
        self.assertEqual(apply_saved(self.cfg), result)
        self.assertEqual(apply_saved(result), result)
        result["members"][0]["aliases"].append("另一个称呼")
        self.assertEqual(self.cfg, before)
        path, = self.dir.iterdir()
        self.assertNotIn("王晓雨", path.name)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_only_members_can_create_or_rename_and_only_self_if_enrolled(self):
        for actor, target in (
            (None, None), ("visitor", None), ("free", "free"), ("lin", "min"),
            ("lin", "not-a-member"), ([], "free"), ("lin", []),
        ):
            with self.subTest(actor=actor, target=target), self.assertRaises(ValueError):
                prepare(self.cfg, actor, target, "小雨", self.enrolled)
        with self.assertRaises(ValueError):
            prepare(self.cfg, "unknown", None, "阿成", {"unknown"})
        with self.assertRaises(ValueError):
            prepare(self.cfg, "lin", None, "阿成", "linlin")
        self.assertEqual(self.save("阿成", "free")["members"][2]["name"], "阿成")

    def test_other_member_labels_and_relationships_are_reserved(self):
        for label in ("王敏", "敏姐", "ｗＥＮＤＹ", "姐姐", "夏老师", "小林主人"):
            with self.subTest(label=label), self.assertRaises(ValueError):
                self.draft(label)
        self.assertEqual(self.draft("林工", "lin")["name"], "林工")

    def test_rename_retains_member_id_relations_and_address_without_old_name_alias(self):
        result = self.save("林海", "lin")
        self.assertEqual(result["relations"], self.cfg["relations"])
        self.assertEqual(result["members"][0], {**self.cfg["members"][0], "name": "林海"})
        core = Core(apply_saved(self.cfg))
        self.addCleanup(core.close)
        self.assertEqual(core.addresses["lin"], "小林主人")
        self.assertEqual(core._resolve("min", "林海"), ["lin"])
        self.assertEqual(core._resolve("min", "林工"), ["lin"])
        self.assertEqual(core._resolve("lin", "姐姐"), ["min"])
        self.assertEqual(core._resolve("min", "小林"), [])

    def test_new_member_can_rename_after_enrollment_without_changing_id(self):
        cfg = self.save("李明")
        member = cfg["members"][-1]["id"]
        enrolled = self.enrolled | {member}
        draft = prepare(cfg, member, member, "我叫阿明", enrolled)
        renamed = commit(cfg, draft, enrolled)
        self.assertEqual(renamed["members"][-1]["id"], member)
        self.assertEqual(renamed["members"][-1]["name"], "阿明")
        self.assertEqual(apply_saved(self.cfg), renamed)
        self.assertEqual(len(renamed["members"]), 4)

    def test_previous_names_are_reserved_without_becoming_aliases(self):
        self.save("林雨", "lin")
        self.save("林海", "lin")
        cfg = apply_saved(self.cfg)
        for old in ("小林", "林雨"):
            for actor, target in (("min", "min"), ("lin", None), ("min", "free")):
                with self.subTest(old=old, actor=actor, target=target), self.assertRaises(ValueError):
                    prepare(cfg, actor, target, old, self.enrolled)
        self.assertNotIn("林雨", str(cfg["members"]))
        path, = self.dir.iterdir()
        self.assertNotIn("林雨", path.read_text(encoding="utf8"))
        self.assertEqual(self.save("林雨", "lin")["members"][0]["name"], "林雨")
        self.assertEqual(self.save("小林", "lin")["members"][0]["name"], "小林")
        with self.assertRaises(ValueError):
            self.save("林海", "free")

    def test_new_member_history_normalizes_english_and_stays_in_scene(self):
        cfg = self.save("Alice")
        member = cfg["members"][-1]["id"]
        enrolled = self.enrolled | {member}
        draft = prepare(cfg, member, member, "Lily", enrolled)
        commit(cfg, draft, enrolled)
        with self.assertRaises(ValueError):
            self.draft("ａＬＩＣＥ")
        office = {**self.cfg, "scene": "office"}
        self.assertEqual(prepare(office, "lin", None, "Alice", self.enrolled)["name"], "Alice")
        cfg = apply_saved(self.cfg)
        draft = prepare(cfg, member, member, "ALICE", enrolled)
        changed = commit(cfg, draft, enrolled)
        self.assertEqual(changed["members"][-1]["id"], member)
        self.assertEqual(changed["members"][-1]["name"], "ALICE")

    def test_stale_confirmation_cannot_reuse_an_intervening_name(self):
        staged = self.draft("林雨")
        self.save("林雨", "lin")
        self.save("林海", "lin")
        with self.assertRaises(ValueError):
            commit(self.cfg, staged, self.enrolled)
        self.assertEqual(len(apply_saved(self.cfg)["members"]), 3)

    def test_existing_shared_names_and_aliases_do_not_prevent_loading(self):
        self.cfg["members"][2]["name"] = "小林"
        self.cfg["members"][1]["aliases"].append("小林")
        self.save("林雨", "lin")
        self.cfg["members"][1]["aliases"].append("林雨")
        loaded = apply_saved(self.cfg)
        self.assertEqual(loaded["members"][2]["name"], "小林")
        self.assertEqual(loaded["members"][0]["name"], "林雨")
        with self.assertRaises(ValueError):
            self.draft("小林")

    def test_failed_rename_does_not_reserve_unsaved_new_name(self):
        with patch("xiaosong.vision.os.replace", side_effect=OSError):
            with self.assertRaises(ValueError):
                self.save("林雨", "lin")
        self.assertEqual(self.save("林雨", "free")["members"][2]["name"], "林雨")

    def test_permission_and_target_are_checked_again_on_confirmation(self):
        draft = self.draft("李明", "free")
        for enrolled in ({"min"}, self.enrolled | {"free"}):
            with self.assertRaises(ValueError):
                commit(self.cfg, draft, enrolled)
        for bad in (None, {}, {**draft, "name": "取消"}, {**draft, "scene": "office"}):
            with self.assertRaises(ValueError):
                commit(self.cfg, bad, self.enrolled)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_outdated_drafts_cannot_overwrite_a_rename_or_duplicate_new_member(self):
        old = self.draft("阿蓝", "free")
        self.save("阿红", "free")
        with self.assertRaises(ValueError):
            commit(self.cfg, old, self.enrolled)
        result = self.save("阿蓝")
        with self.assertRaises(ValueError):
            self.save("阿蓝")
        self.assertEqual(apply_saved(self.cfg), result)

    def test_scene_isolation_and_removed_original_members_stay_disabled(self):
        home = self.save("阿蓝", "free")
        office = {**self.cfg, "scene": "office"}
        self.assertEqual(apply_saved(office), office)
        commit(office, prepare(office, "lin", None, "李明", self.enrolled), self.enrolled)
        self.assertEqual(apply_saved(self.cfg), home)
        limited = {**self.cfg, "members": self.cfg["members"][:2]}
        self.assertEqual(apply_saved(limited), limited)
        with self.assertRaises(ValueError):
            apply_saved({**self.cfg, "scene": "../home"})

    def test_interrupted_write_leaves_old_file_and_no_draft(self):
        old = self.save("阿成")
        with patch("xiaosong.vision.os.replace", side_effect=OSError("私人内容")):
            with self.assertRaises(ValueError) as caught:
                self.save("小雨")
        self.assertNotIn("私人内容", str(caught.exception))
        self.assertEqual(len(list(self.dir.iterdir())), 1)
        self.assertEqual(apply_saved(self.cfg), old)

    def test_invalid_overlay_cannot_silently_replace_member_list(self):
        self.save("阿成")
        path, = self.dir.iterdir()
        valid = json.loads(path.read_text(encoding="utf8"))
        for payload in (
            "{", "null", json.dumps({**valid, "scene": "office"}),
            json.dumps({**valid, "created": {"../new": "小雨"}}),
            json.dumps({**valid, "renamed": {"lin": "密码是林海"}}),
        ):
            path.write_text(payload, encoding="utf8")
            with self.assertRaises(ValueError):
                apply_saved(self.cfg)
            with self.assertRaises(ValueError):
                self.save("小雨")
            self.assertEqual(path.read_text(encoding="utf8"), payload)
