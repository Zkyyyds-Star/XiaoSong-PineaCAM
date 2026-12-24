"""小松的多角色验收。业务代码使用真实的三库，人物、时钟、模型返回和天气均为模拟输入。"""

from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from xiaosong.core import Core
from xiaosong.intent import Unclear
from xiaosong.session import Session
from xiaosong.settings import ROOT, load


class AcceptanceTests(TestCase):
    trace = None  # 命令行可显示虚构对话。普通 unittest 保持安静。

    def setUp(self):
        if self.trace:
            self.trace("")
        directory = TemporaryDirectory(prefix="xs-acceptance-")
        self.addCleanup(directory.cleanup)
        self.directory = directory.name
        self.core = None
        self.open_scene("home")
        self.addCleanup(lambda: self.core.close())

    def open_scene(self, scene):
        """跨场景复用同一组临时文件，才能测出漏写 scene 条件的问题。"""
        if self.core:
            self.core.close()
        with patch.dict("os.environ", XIAOSONG_DATA_DIR=self.directory):
            cfg = load(ROOT / "config" / (scene + ".json"))
        self.assertEqual(Path(cfg["data_dir"]), Path(self.directory).resolve())
        self.core = Core(cfg)
        self.session = Session(cfg, self.core)
        if not hasattr(self, "now"):
            self.day = datetime(2026, 12, 22, tzinfo=self.core.tz)
            self.now = self.at(9)
        self.frames(seconds=0)
        self.log("打开" + cfg["scene_name"] + "场景")

    def at(self, hour, minute=0, *, days=0):
        return (self.day + timedelta(days=days, hours=hour, minutes=minute)).timestamp()

    def log(self, line):
        if self.trace:
            stamp = datetime.fromtimestamp(self.now, self.core.tz).strftime("%m-%d %H:%M:%S")
            self.trace(f"    {stamp}  {line}")

    def frames(self, *people, seconds=1):
        if people != getattr(self, "people", ()):
            visible = "、".join(self.core.names.get(p, "访客") for p in people)
            self.log("画面变化　" + (visible or "无人"))
        self.people = people
        known = [p for p in people if p in self.core.names]
        end = self.now + seconds
        self.core.observe(known, len(people), self.now)
        while self.now < end:
            self.now = min(end, self.now + 0.5)
            self.core.observe(known, len(people), self.now)

    def say(self, text, action, *, voice=None, ok=True, model=None, local=False):
        """模拟唤醒后的新一轮对话。模型缺省返回空建议，走本机核对和回退。"""
        turn = self.session.begin(self.core.actor, self.now)
        self.assertEqual(turn["local_input"], local)

        def extract(_):
            if local:
                self.fail("本机密码录入触发了云端提取器")
            return model or {}

        names = [self.core.names.get(p, "访客") for p in self.people]
        role = "、".join(names) or "画面无人"
        if voice:
            role += " / 声纹 " + self.core.names[voice]
        self.log(f"{role}　" + ("[本机步骤]" if local else text))
        intent = self.session.interpret(turn, text, extract)
        self.assertEqual(intent["action"], action)
        answer = self.session.submit_verified(turn, intent, self.now, voice, len(self.people))
        self.log(f"  → {action}　" + answer["text"])
        self.assertEqual(answer["ok"], ok, answer["text"])
        return answer

    def rows(self, table, fields="id"):
        sql = f"SELECT {fields} FROM {table} WHERE scene=? ORDER BY id"
        return [tuple(r) for r in self.core.db.execute(sql, (self.core.scene,))]

    def counts(self, *, notes=0, messages=0, timers=0, items=0, facts=0):
        for table, expected in (
            ("main.personal_notes", notes),
            ("main.messages", messages),
            ("main.reminders", timers),
            ("items.memos", items),
            ("public.public_knowledge", facts),
        ):
            self.assertEqual(len(self.rows(table)), expected, table)

    def take(self, recipient, *, notice=False):
        item = self.core.next_delivery(self.now)
        self.assertIsNotNone(item)
        self.assertEqual(item["recipient"], recipient)
        self.assertEqual(item["notice"], notice)
        self.log("自动播报　" + item["text"])
        return item

    def quiet(self):
        self.assertIsNone(self.core.next_delivery(self.now))

    def finish(self, item, success=True):
        token = item.get("delivery_id") or item["id"]
        self.core.finish(token, success, self.now)
        if not success:
            self.log("模拟播放失败，等待重试")

    def test_personal(self):
        """同一把车钥匙的公开位置和个人备忘互不覆盖，凭本轮声音可查本人。"""
        self.frames("lin")
        self.say("车钥匙我顺手搁玄关抽屉了", "remember")
        self.say("给我自己记一条，车钥匙放在蓝色盒子里", "note")
        self.say("我明天得去修车", "note")
        self.say("给我自己记一条，周末去取快递", "note", voice="min", ok=False)
        self.frames("访客")
        self.assertIn("玄关", self.say("车钥匙在哪", "recall")["facts"]["最新记录"])
        self.say("我的个人备忘", "notes", ok=False)
        self.say("我明天得去修车", "note", ok=False)
        self.frames("min")
        self.assertNotIn("蓝色", self.say("我的备忘", "notes")["text"])
        self.frames()
        notes = self.say("我最近记了什么", "notes", voice="lin")
        self.assertTrue(notes["voice_only"])
        self.assertIn("修车", notes["text"])
        self.assertIn("蓝色", notes["text"])
        self.finish(notes)
        self.say("我的个人备忘", "notes", ok=False)
        self.counts(notes=2, items=1)

    def test_direct(self):
        """给姐姐的正文中有“提醒大家”，只给姐姐一人，忽略错误模型建议。"""
        self.frames("lin")
        self.say(
            "给姐姐留言，请提醒大家关窗",
            "message",
            model={"action": "remind", "public": True, "text": "关窗"},
        )
        self.counts(messages=1)
        self.assertEqual(self.rows("messages", "sender,recipient"), [("lin", "min")])
        self.frames("an")
        self.quiet()
        self.assertNotIn("关窗", self.say("我有留言吗", "inbox")["text"])
        self.frames("min", "访客")
        notice = self.take(None, notice=True)
        self.assertNotIn("关窗", notice["text"])
        self.finish(notice)
        self.frames("min")
        msg = self.take("min")
        self.assertIn("提醒大家关窗", msg["text"])
        self.assertEqual(msg["reply"].context["留言"][0]["来自"], "弟弟")
        self.frames("min", "访客", seconds=0)
        self.finish(msg)  # 旁人入镜，延迟返回的播放成功信号无效。
        self.assertEqual(self.rows("messages", "completed"), [(None,)])
        self.log("播报中断，姐姐的留言仍未读")
        self.open_scene("home")
        self.frames("min")
        retry = self.take("min")
        self.assertIn("提醒大家关窗", retry["text"])
        self.finish(retry)
        self.quiet()

    def test_voice_inbox(self):
        """无脸时可用本轮声纹收信，访客不能留信、代领或继承身份。"""
        self.say("给弟弟留言，外套在门边", "message", ok=False)
        self.say("给弟弟留言，外套在门边", "message", voice="min")
        self.say("我有留言吗", "inbox", ok=False)
        self.assertNotIn("门边", self.say("外套在哪", "recall")["text"])
        self.quiet()
        inbox = self.say("我有新留言吗", "inbox", voice="lin")
        self.assertEqual(inbox["recipient"], "lin")
        self.assertEqual(inbox["facts"]["留言"][0]["来自"], "姐姐")
        self.assertIn("门边", inbox["text"])
        self.finish(inbox)
        self.frames("lin")
        self.quiet()
        self.counts(messages=1)

    def test_items(self):
        """两名成员用别称更新位置，访客查最新、选择同类物品且不能改。"""
        self.frames("lin")
        self.say("我刚把笔记本放在沙发上了", "remember")
        self.frames()
        self.say("我把手提电脑挪到柜子里了", "remember", voice="min")
        self.say("红色钥匙放在抽屉里了", "remember", voice="lin")
        self.say("蓝色钥匙放在门边了", "remember", voice="lin")
        self.open_scene("home")
        self.frames("访客")
        self.say("我把笔记本放在楼下了", "remember", ok=False)
        found = self.say("笔电在哪", "recall")
        self.assertIn("柜子", found["facts"]["最新记录"])
        self.assertNotIn("沙发", found["text"])
        choice = self.say("钥匙在哪", "recall", ok=False)
        self.assertEqual(set(choice["choices"]), {"红色钥匙", "蓝色钥匙"})
        self.assertIn("抽屉", self.say("红色的", "recall")["text"])
        self.counts(items=4)
        rows = self.rows("items.memos", "author,item_key")
        self.assertEqual([author for author, _ in rows[:2]], ["lin", "min"])
        self.assertEqual(rows[0][1], rows[1][1])

    def test_shared(self):
        """共享备忘可由另一位成员更新，访客可查，拒绝修改。"""
        self.frames("lin")
        self.say("记住演示资料，已经打印好了", "remember")
        self.frames("访客")
        self.assertIn("打印好了", self.say("演示资料印好了吗", "recall")["text"])
        self.say("记住演示资料，已经作废", "remember", ok=False)
        self.frames("min")
        self.say("记住演示资料，已经交到前台了", "remember")
        self.frames("访客")
        new = self.say("查一下备忘，演示资料", "recall")
        self.assertIn("交到前台", new["text"])
        self.assertNotIn("打印", new["text"])
        self.counts(items=2)

    def test_facts(self):
        """成员自然口语修改固定资料，访客换个问法能查，不能改。"""
        self.frames("min")
        self.say("我们家平时晚上七点吃饭", "publish")
        self.say("客人停车的话，前两个小时免费，之后每小时五元", "publish")
        self.frames("访客")
        self.say("我们家以后晚上八点吃饭", "publish", ok=False)
        self.assertIn("七点", self.say("咱们家一般几点吃饭", "lookup")["text"])
        self.assertIn("前两个小时免费", self.say("停车怎么收费", "lookup")["text"])
        self.frames("lin")
        self.say("咱们家以后晚上八点吃饭", "publish")
        self.open_scene("home")
        self.assertIn("八点", self.say("我们家几点开饭", "lookup")["text"])
        self.assertEqual(self.rows("public.public_knowledge", "kind"), [("fact",), ("fact",)])
        self.counts(facts=2)

    def test_price(self):
        """价格追问可继承商品但不能继承身份，更新后按新单价和正确单位计算。"""
        self.say("咱们店里的拿铁，一杯就卖十八块钱", "publish", voice="min")
        self.assertEqual(self.say("那两杯呢", "lookup")["facts"]["合计"], "36元")
        self.say("把拿铁改成每杯二十元", "publish", ok=False)
        self.say("更新一下拿铁的价格", "publish", voice="min", ok=False)
        self.say("二十元一杯", "publish", voice="lin", ok=False)
        self.assertEqual(self.say("两杯拿铁多少钱", "lookup")["facts"]["合计"], "36元")
        self.say("更新一下拿铁的价格", "publish", voice="min", ok=False)
        self.say("二十元一杯", "publish", voice="min")
        self.assertEqual(self.say("两杯拿铁多少钱", "lookup")["facts"]["合计"], "40元")
        self.assertNotIn("合计", self.say("那两瓶呢", "lookup")["facts"])
        self.counts(facts=1)

    def test_wifi(self):
        """测试口令只走本机录入与播报，换人确认无效，不能从目录中获得。"""
        fake = "Demo@024"
        self.frames("lin")
        self.say("设置访客WiFi密码", "publish", ok=False)
        self.say(fake, "publish", ok=False, local=True)
        self.frames("min")
        self.say("确认公开", "publish", ok=False, local=True)
        self.counts()
        self.say("设置访客WiFi密码", "publish", ok=False)
        draft = self.say(fake, "publish", ok=False, local=True)
        self.assertIn(fake, draft["display"])
        self.assertTrue(self.say("确认公开", "publish", local=True)["local_only"])
        self.open_scene("home")
        self.frames("访客")
        ans = self.say("访客无线网密码是多少", "lookup")
        self.assertTrue(ans["local_only"])
        self.assertNotIn("facts", ans)
        self.assertEqual(ans["display"][0], fake)
        for word in ("大写", "小写", "艾特", "零二四"):
            self.assertIn(word, ans["speech"])
        self.assertNotIn(fake, self.say("公开资料有哪些", "lookup")["text"])
        self.counts(facts=1)

    def test_weather(self):
        """西安气温和带伞建议公开，同一时段的降雨只提示一次，过期拒答。"""
        forecast = {
            "city": "西安市",
            "rain": True,
            "text": "即将下雨，出门记得带伞。",
            "slot": "morning",
            "fetched_at": self.now,
            "expires_at": self.now + 600,
            "current": {"at": self.now, "code": 61, "temp": 9, "feels": 7, "wind": 6},
        }
        self.session.update_weather(forecast, self.now)
        self.quiet()
        self.frames("访客")
        answer = self.say("西安现在的气温是多少度", "weather")
        self.assertIn("9度", answer["facts"]["天气"])
        self.assertIn("带伞", answer["facts"]["建议"])
        item = self.take(None)
        self.assertTrue(item["weather"])
        self.assertIn("带伞", item["text"])
        self.finish(item)
        self.session.update_weather(forecast, self.now)
        self.quiet()
        self.now = forecast["expires_at"]
        self.say("西安现在几度", "weather", ok=False)
        self.counts(timers=1)

    def test_timers(self):
        """成员喝水提醒和访客公共提醒到点就响，无人时也响，重启后不重复。"""
        self.frames("lin")
        self.say("一分钟后提醒我喝水", "remind")
        first = self.now + 60
        self.frames("访客")
        self.say("两分钟后提醒大家休息", "remind")
        second = self.now + 120
        self.assertEqual(
            self.rows("reminders", "recipient,due"), [("lin", first), (None, second)]
        )
        self.open_scene("home")
        self.now = first - 0.1
        self.quiet()
        self.now = first
        personal = self.take(None)
        self.assertIn("小林主人", personal["text"])
        self.assertIn("水", personal["text"])
        self.finish(personal)
        self.open_scene("home")
        self.quiet()
        self.now = second
        public = self.take(None)
        self.assertIn("大家", public["text"])
        self.assertIn("休息", public["text"])
        self.finish(public)
        self.open_scene("home")
        self.quiet()
        self.counts(timers=2)

    def test_departure(self):
        """出门提醒可预览，只有离开后本人再出现才能触发，访客不消耗。"""
        self.frames("lin")
        self.say("下次出门提醒我带充电器", "remind")
        self.assertIn("充电器", self.say("我出门要带什么", "reminders")["text"])
        self.frames(seconds=1)
        self.frames("lin")
        self.quiet()
        self.frames(seconds=4)
        self.frames("访客")
        self.quiet()
        self.frames("lin", "访客")
        self.finish(self.take(None, notice=True))
        self.frames("lin")
        item = self.take("lin")
        self.assertIn("带充电器", item["text"])
        self.finish(item)
        self.frames(seconds=4)
        self.frames("lin")
        self.quiet()
        self.counts(timers=1)

    def test_office(self):
        """家庭和办公室同名成员、同名物品及价格分开，两个小王要先确认。"""
        self.frames("lin")
        self.say("我明天得去修车", "note")
        self.say("笔记本放在沙发上了", "remember")
        self.say("拿铁每杯十八元", "publish")
        self.say("给姐姐留言，晚点回家", "message")
        self.open_scene("office")
        self.frames("min")
        self.quiet()
        self.frames("lin")
        self.assertNotIn("修车", self.say("我的个人备忘", "notes")["text"])
        self.assertNotIn("沙发", self.say("电脑在哪", "recall")["text"])
        self.say("拿铁多少钱", "lookup", ok=False)
        self.say("笔记本放在会议室了", "remember")
        self.say("拿铁每杯十二元", "publish")
        choice = self.say("给小王留言，明天上午九点开会", "message", ok=False)
        self.assertEqual(choice["clarify"], "recipient")
        self.counts(items=1, facts=1)
        self.say("王工", "message")
        self.frames("wei")
        self.quiet()
        self.frames("min")
        only = self.take("min")
        self.assertIn("九点开会", only["text"])
        self.assertNotIn("回家", only["text"])
        self.finish(only)
        self.frames("访客")
        self.assertIn("会议室", self.say("电脑在哪", "recall")["text"])
        self.assertEqual(self.say("两杯拿铁多少钱", "lookup")["facts"]["合计"], "24元")
        self.counts(messages=1, items=1, facts=1)
        self.open_scene("home")
        self.assertIn("沙发", self.say("电脑在哪", "recall")["text"])
        self.assertEqual(self.say("两杯拿铁多少钱", "lookup")["facts"]["合计"], "36元")
        self.frames("min")
        home = self.take("min")
        self.assertIn("晚点回家", home["text"])
        self.finish(home)
        self.counts(notes=1, messages=1, items=1, facts=1)

    def test_family(self):
        """一家人分批到家。逐人转达与统一广播各自完成，固定开饭时间不变。"""
        self.frames("min")
        self.say("我们家平时晚上七点吃饭", "publish")
        self.say("告诉大家，今晚六点吃饭，下午五点半再提醒大家一次", "family")
        self.counts(messages=2, timers=1, facts=1)
        self.assertCountEqual(
            self.rows("messages", "sender,recipient"), [("min", "lin"), ("min", "an")]
        )
        due = self.at(17, 30)
        self.assertEqual(self.rows("reminders", "recipient,due"), [(None, due)])
        self.quiet()
        self.frames("lin", "an")
        notice = self.take(None, notice=True)
        self.assertIn("一条", notice["text"])
        self.assertNotIn("吃饭", notice["text"])
        self.finish(notice)
        self.quiet()
        self.frames("lin")
        early = self.take("lin")
        self.assertEqual(early["reply"].context["留言"][0]["来自"], "姐姐")
        self.assertIn("六点吃饭", early["text"])
        self.assertNotIn("五点半", early["text"])
        self.finish(early)
        self.quiet()
        self.open_scene("home")
        self.now = due - 1
        self.quiet()
        self.now = due
        public = self.take(None)
        self.assertIn("六点吃饭", public["text"])
        self.assertNotIn("五点半", public["text"])
        self.finish(public)
        self.quiet()
        self.now = self.at(18, 30)
        self.frames("lin")
        self.quiet()
        self.frames("an")
        late = self.take("an")
        self.assertEqual(late["reply"].context["留言"][0]["来自"], "妈妈")
        self.assertIn("六点吃饭", late["text"])
        self.frames("an", "访客", seconds=0)
        self.finish(late)
        self.assertCountEqual(
            self.rows("messages", "recipient,completed IS NOT NULL"), [("lin", 1), ("an", 0)]
        )
        self.log("小安收听时有访客入镜，只有小安的留言仍未读")
        self.open_scene("home")
        self.frames("lin")
        self.quiet()
        self.frames("an")
        retry = self.take("an")
        self.assertIn("六点吃饭", retry["text"])
        self.finish(retry)
        self.quiet()
        self.assertEqual(self.rows("messages", "completed IS NOT NULL"), [(1,), (1,)])
        self.frames("访客")
        self.assertIn("七点", self.say("我们家几点吃饭", "lookup")["text"])
        self.counts(messages=2, timers=1, facts=1)

    def test_family_scope(self):
        """访客不能给全家留言，正文里的开饭时间不会额外设置广播。"""
        self.say("告诉大家，今晚七点吃饭", "family", ok=False)
        self.say("告诉大家，今晚六点吃饭，下午五点半再提醒大家一次", "family", ok=False)
        self.frames("an")
        self.say("告诉大家，今晚七点吃饭", "family", voice="min", ok=False)
        self.counts()
        self.frames()
        self.say("告诉大家，今晚七点吃饭", "family", voice="min")
        self.counts(messages=2)
        self.open_scene("office")
        self.frames("lin")
        self.quiet()
        self.counts()
        self.open_scene("home")
        self.now = self.at(23, 59)
        self.frames(seconds=0)  # 声纹收信也要有刚采集的有效画面。
        msg = self.say("我有留言吗", "inbox", voice="lin")
        self.assertIn("七点吃饭", msg["text"])
        self.finish(msg)
        self.now = self.at(0, days=1)
        self.frames("an", "访客")
        self.quiet()
        self.frames("an")
        self.quiet()
        self.assertNotIn("吃饭", self.say("我有留言吗", "inbox")["text"])

    def test_family_dates(self):
        """隔天转达时把“明天”换成“今天”，后天失效，无日期的留言仍可领取。"""
        self.frames("min")
        self.say("告诉大家，明天出门记得带伞", "family")
        self.say("告诉大家，记得关窗", "family")
        self.counts(messages=4)
        self.open_scene("home")
        self.now = self.at(23, 59, days=1)
        self.frames("lin")
        inbox = self.say("我有留言吗", "inbox")
        self.assertIn("带伞", inbox["text"])
        self.assertIn("今天", inbox["text"])
        self.assertNotIn("明天", inbox["text"])
        self.assertIn("关窗", inbox["text"])
        self.finish(inbox)
        self.now = self.at(0, days=2)
        self.frames("an")
        late = self.take("an")
        self.assertIn("关窗", late["text"])
        self.assertNotIn("带伞", late["text"])
        self.finish(late)
        self.quiet()

    def test_family_window(self):
        """推迟到五点才转达，六点准时失效。播放失败不算已读。"""
        self.frames("min")
        self.say("下午五点告诉大家，晚饭在家里吃，保留到下午六点", "family")
        self.counts(messages=2)
        self.now = self.at(17) - 2
        self.frames("lin")
        self.quiet()
        self.assertNotIn("晚饭", self.say("我有留言吗", "inbox")["text"])
        self.now = self.at(17)
        first = self.take("lin")
        self.assertIn("晚饭在家里吃", first["text"])
        self.finish(first, success=False)
        self.open_scene("home")
        self.frames("lin")
        retry = self.take("lin")
        self.assertIn("晚饭在家里吃", retry["text"])
        self.finish(retry)
        self.now = self.at(18) - 2
        self.frames("an")
        self.finish(self.take("an"), success=False)
        self.now = self.at(18)
        self.quiet()
        self.assertNotIn("晚饭", self.say("我有留言吗", "inbox")["text"])

    def test_family_guard(self):
        """一次交代两件事时不能把后半句群发，单人委托中的“大家”仍是正文。"""
        self.frames("lin")
        for text in (
            "告诉大家，今晚六点吃饭，顺便记一下拿铁一杯十八元",
            "告诉大家，今晚六点吃饭，然后给姐姐留言，钥匙在柜子里",
        ):
            with self.assertRaises(Unclear) as error:
                self.say(text, "family")
            self.log("  → 未保存　" + str(error.exception))
        self.counts()
        self.say("给姐姐留言，今天下雨，请提醒大家带伞", "message")
        self.counts(messages=1)
        self.frames("min")
        direct = self.take("min")
        self.assertIn("提醒大家带伞", direct["text"])
        self.finish(direct)

    def test_family_tomorrow(self):
        """明晚吃饭的附加广播跟随同一日期，不能提前一天播。"""
        self.frames("min")
        self.say("告诉大家，明天晚上六点吃饭，下午五点半再提醒大家一次", "family")
        self.counts(messages=2, timers=1)
        due = self.at(17, 30, days=1)
        self.assertEqual(self.rows("reminders", "due"), [(due,)])
        self.now = self.at(17, 30)
        self.quiet()
        self.open_scene("home")
        self.now = due
        broadcast = self.take(None)
        self.assertIn("六点吃饭", broadcast["text"])
        self.assertNotIn("明天", broadcast["text"])
        self.finish(broadcast)
        self.quiet()

    def test_family_delayed(self):
        """明天下午五点才开始转达，正文中的晚上六点属于明天。"""
        self.frames("min")
        self.say("明天下午五点告诉大家，晚上六点吃饭", "family")
        self.counts(messages=2)
        self.now = self.at(17)
        self.frames("lin")
        self.quiet()
        self.open_scene("home")
        self.now = self.at(17, days=1) - 2
        self.frames("lin")
        self.quiet()
        self.now = self.at(17, days=1)
        message = self.take("lin")
        self.assertIn("六点吃饭", message["text"])
        self.finish(message)
        self.now = self.at(0, days=2)
        self.frames("an")
        self.quiet()

    def test_broadcast(self):
        """明确说“今晚七点提醒大家吃饭”，只广播一次，不给每个人留言。"""
        self.frames("min")
        self.say("今晚七点提醒大家吃饭", "remind")
        self.counts(timers=1)
        self.now = self.at(19) - 2
        self.frames("lin", "an")
        self.quiet()
        self.now = self.at(19)
        broadcast = self.take(None)
        self.assertIn("吃饭", broadcast["text"])
        self.finish(broadcast)
        self.frames("an")
        self.quiet()
