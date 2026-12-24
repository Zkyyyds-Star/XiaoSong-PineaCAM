"""独立的内存库，不读取真实成员、网络配置或用户资料。"""

import sqlite3
import unittest

from xiaosong.knowledge import SCHEMA, catalog, contains_secret, lookup, publish


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript(
            """
            PRAGMA foreign_keys=ON;
            CREATE TABLE members(scene TEXT,member_id TEXT,active INTEGER,
                PRIMARY KEY(scene,member_id));
            INSERT INTO members VALUES
                ('home','lin',1),('home','min',1),('office','lin',1),
                ('home','former',0),('office','former',1),('home','@guest',0);
        """
            + SCHEMA
        )
        self.now = 1700000000

    def put(self, kind, item, value, scene="home", actor="lin"):
        self.now += 1
        return publish(self.db, scene, actor, kind, item, value, self.now)

    def get(self, kind, item, scene="home"):
        return lookup(self.db, scene, kind, item)

    def test_active_registration_in_the_matching_scene_required_even_for_updates(self):
        for kind, title, text in [
            ("price", "矿泉水", "每瓶3元"),
            ("fact", "营业时间", "周一到周五"),
            ("wifi", "无线网密码", "A00"),
        ]:
            for actor in [None, "", "@guest", "outsider", "former", "lin' OR 1=1 --", 1, {}]:
                with self.subTest(actor=actor, kind=kind), self.assertRaises(ValueError):
                    self.put(kind, title, text, actor=actor)
        self.put("price", "矿泉水", "每瓶3元")
        self.db.execute("UPDATE members SET active=0 WHERE scene='home' AND member_id='lin'")
        with self.assertRaises(ValueError):
            self.put("price", "矿泉水", "每瓶6元")
        self.assertEqual(self.get("price", "矿泉水")["text"], "每瓶3元")
        self.put("fact", "营业时间", "工作日", scene="office", actor="former")

    def test_update_id_and_rollback_are_owned_by_caller(self):
        a = self.put("fact", "营业时间", "早九晚五")
        b = self.put("price", "拿铁", "每杯18元")
        self.assertIsInstance(a, int)
        self.assertNotEqual(a, b)
        self.db.commit()
        self.db.row_factory = sqlite3.Row
        self.assertEqual(a, self.put("fact", "营业时间", "全天营业", actor="min"))
        self.assertEqual(self.get("fact", "营业时间")["text"], "全天营业")
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()
        self.assertEqual(self.get("fact", "营业时间")["text"], "早九晚五")
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM public_knowledge").fetchone()[0], 2
        )

    def test_price_writes_only_use_complete_names(self):
        big = self.put("price", "大杯拿铁", "每杯18元")
        small = self.put("price", "小杯拿铁", "每杯12元")
        self.assertNotEqual(big, small)
        self.assertEqual(self.get("price", "拿铁咖啡"), {"choices": ["小杯拿铁", "大杯拿铁"]})
        self.assertEqual(self.get("price", "拿铁大杯")["text"], "每杯18元")
        self.assertEqual(self.get("price", "中杯拿铁"), {})
        self.assertEqual(self.put("price", "大杯拿铁", "19元一杯"), big)
        self.assertEqual(self.get("price", "小杯拿铁")["text"], "每杯12元")
        self.assertNotIn(self.put("price", "拿铁", "每杯13元"), (big, small))
        self.assertEqual(self.get("price", "拿铁")["text"], "每杯13元")
        self.assertEqual(self.get("price", "大杯拿铁")["text"], "19元一杯")

    def test_alias_can_read_but_cannot_silently_change_price(self):
        first = self.put("price", "拿铁咖啡", "十二元一杯")
        self.assertEqual(
            self.get("price", "拿铁"), dict(item="拿铁咖啡", kind="price", text="十二元一杯")
        )
        self.assertNotEqual(first, self.put("price", "拿铁", "二十元一杯"))
        self.assertEqual(self.get("price", "拿铁咖啡")["text"], "十二元一杯")
        self.put("price", "美式", "8元/杯")
        self.assertEqual(len(self.get("price", "咖啡")["choices"]), 3)

    def test_quantity_model_and_decimal_point_are_not_erased(self):
        a = self.put("price", "矿泉水５００ｍＬ", "一瓶三块")
        self.put("price", "矿泉水1500ml", "6元/瓶")
        self.assertEqual(a, self.put("price", "矿泉水500 ML", "3.5元/瓶"))
        self.assertEqual(self.get("price", "500毫升矿泉水")["text"], "3.5元/瓶")
        self.assertEqual(self.get("price", "矿泉水1500毫升")["text"], "6元/瓶")
        self.assertEqual(self.get("price", "矿泉水50ml"), {})
        self.assertEqual(len(self.get("price", "矿泉水")["choices"]), 2)
        self.put("price", "可乐1.5L", "五元")
        self.assertEqual(self.get("price", "可乐15升"), {})
        self.put("price", "A40打印纸", "20元/包")
        self.assertEqual(self.get("price", "A4打印纸"), {})
        self.put("price", "超大杯美式", "每杯30元")
        self.assertEqual(self.get("price", "大杯美式"), {})

    def test_price_rejects_non_prices_and_unrelated_message_data(self):
        for body in (
            "",
            "12",
            "门口领取",
            "-1元",
            "十二元一杯，给小林留言",
            "一瓶三块一瓶",
            "1.352元",
        ):
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.put("price", "可乐", body)
        self.assertEqual(catalog(self.db, "home", "price"), [])

    def test_lookup_separates_scope_and_returns_actual_title(self):
        self.put("fact", "营业时间", "早九晚五")
        self.put("fact", "营业时间", "周一闭店", scene="office")
        self.put("fact", "前台电话", "029-00000000")
        self.put("fact", "营业地址", "演示路一号")
        self.assertEqual(
            self.get("fact", "关门时间"), dict(item="营业时间", kind="fact", text="早九晚五")
        )
        self.assertEqual(self.get("fact", "开门时间", "office")["text"], "周一闭店")
        self.assertEqual(self.get("fact", "联系电话")["text"], "029-00000000")
        self.assertEqual(self.get("fact", "门店位置")["item"], "营业地址")
        self.assertEqual(self.get("price", "营业时间"), {})
        self.put("fact", "可乐", "冰柜自取")
        self.put("price", "可乐", "三块钱")
        self.assertEqual(self.get("fact", "可乐")["text"], "冰柜自取")
        self.assertEqual(self.get("price", "可乐")["text"], "三块钱")
        self.put("price", "矿泉水", "每瓶3元")
        self.put("price", "水果", "每斤8元")
        self.assertEqual(self.get("price", "水")["item"], "矿泉水")

    def test_wifi_single_value_only_read_with_explicit_network_password_query(self):
        first = self.put("wifi", "访客WiFi密码", "PREVIOUS+000")
        self.put("wifi", "Wi-Fi密码", "OTHER+TEST", scene="office")
        self.assertEqual(first, self.put("wifi", "无线网口令", "0Xy z!$#'%;?=", actor="min"))
        self.assertEqual(
            self.get("wifi", "访客 Wi-Fi 密码"),
            dict(item="访客WiFi密码", kind="wifi", text="0Xy z!$#'%;?="),
        )
        self.assertEqual(self.get("wifi", "网络密码", "office")["text"], "OTHER+TEST")
        rows = self.db.execute("SELECT * FROM public_knowledge WHERE scene='home'").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertNotIn("PREVIOUS", str(rows))
        for name in (
            "密码",
            "密码本",
            "WIFI",
            "访客",
            "WiFi账号密码",
            "管理员密码",
            "路由器密码",
            "WiFi密码备份",
            "",
        ):
            self.assertEqual(self.get("wifi", name), {})
        for kind in ("fact", "price", "unknown"):
            self.assertEqual(self.get(kind, "访客WiFi密码"), {})
            self.assertEqual(catalog(self.db, "home", kind), [])
        self.assertEqual(catalog(self.db, "home", "wifi"), [])

    def test_wifi_exact_display_ascii_limits_and_value_free_errors(self):
        for val in ["0", "!", "012345", "A" * 63]:
            self.put("wifi", "WiFi密码", val)
            self.assertEqual(self.get("wifi", "WIFI密码")["text"], val)
        for val in ["", " ", "示例口令", "bad\0tail", "bad\n", "bad\u007f", "a" * 64, 42, None]:
            with self.subTest(val=val), self.assertRaises(ValueError) as exc:
                self.put("wifi", "WiFi密码", val)
            if isinstance(val, str) and val.strip():
                self.assertNotIn(val, str(exc.exception))
        with self.assertRaises(ValueError):
            self.put("wifi", "银行卡密码", "TEST-SECRET")
        self.assertEqual(self.get("wifi", "无线网密码")["text"], "A" * 63)

    def test_no_sensitive_titles_or_bodies_in_public_facts(self):
        for val in (
            "银行卡",
            "账 号",
            "登录口令",
            "密。码",
            "访问密钥",
            "信用卡号",
            "验证码",
            "password=TEST",
            "API_KEY=TEST",
            "Wi-Fi 是 TEST",
            "0000 0000 0000 0000",
        ):
            with self.subTest(val=val):
                self.assertTrue(contains_secret(val))
                with self.assertRaises(ValueError):
                    self.put("fact", "通知", val)
                with self.assertRaises(ValueError):
                    self.put("fact", val, "示例信息")
        with self.assertRaises(ValueError):
            self.put("fact", "WiFi", "0123456")
        with self.assertRaises(ValueError):
            self.put("fact", "访客 Wi-Fi", "!@#$")
        self.assertTrue(contains_secret("无线网：!@#$"))
        with self.assertRaises(ValueError):
            self.put("price", "银行卡密码", "1元")
        self.assertFalse(contains_secret("门禁卡在门口"))
        self.assertFalse(contains_secret("前台电话 029-00000000"))
        self.assertEqual(catalog(self.db, "home", "fact"), [])

    def test_choice_and_catalog_caps_titles_only(self):
        for i in range(10):
            self.put("fact", f"区域{i}停车须知", f"值{i}")
        self.put("wifi", "访客WiFi密码", "NOT-LISTED")
        self.put("fact", "区域11停车须知", "其他", scene="office")
        names = [f"区域{i}停车须知" for i in range(9, 1, -1)]
        self.assertEqual(self.get("fact", "停车须知"), {"choices": names[:3]})
        self.assertEqual(catalog(self.db, "home", "fact"), names)
        self.put("fact", "区域0停车须知", "重新发布")
        self.assertEqual(catalog(self.db, "home", "fact")[0], "区域0停车须知")

    def test_unknown_inputs_and_literal_sql_metacharacters(self):
        self.put("fact", "O'Neil", "100% 原样显示")
        self.assertEqual(self.get("fact", "O'Neil")["text"], "100% 原样显示")
        for item in (None, [], "", "%", "' OR 1=1--", "空\0白"):
            self.assertEqual(self.get("fact", item), {})
        self.assertEqual(self.get("fact", "O'Neil", "home' OR 1=1--"), {})
        for kind, item, value in [
            ("abc", "一般", "值"),
            ("fact", "??", "值"),
            ("fact", "标题", ""),
            ("fact", "标题", "a" * 501),
            ("fact", "标题", "值\n下一行"),
            ("fact", "标题", None),
            ("fact", [], "值"),
        ]:
            with self.assertRaises(ValueError):
                self.put(kind, item, value)
        for when in [float("nan"), True, -1, "now"]:
            with self.assertRaises(ValueError):
                publish(self.db, "home", "lin", "fact", "标题", "资料", when)


if __name__ == "__main__":
    unittest.main()
