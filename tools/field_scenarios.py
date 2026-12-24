"""小松文字集成验收。模拟时钟、身份和播放完成，真实执行 Session 与临时三库。

python3 -B tools/field_scenarios.py          默认离线
python3 -B tools/field_scenarios.py --cloud  仅允许四句固定的虚构文本各提取一次
"""

import argparse
import sys
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from xiaosong.cloud import MapClient
from xiaosong.core import Core
from xiaosong.intent import Unclear
from xiaosong.session import Session


DIRECT = "给弟弟留言，出门记得带伞"
MOVE = "我把手提电脑挪到柜子里了"
PRICE = "咱们店里的拿铁，一杯就卖十八块钱"
FAMILY = "告诉大家，今晚六点吃饭，下午五点半再提醒大家一次"
ALLOW = frozenset((DIRECT, MOVE, PRICE, FAMILY))


def check(condition, label):
    # 即使以优化模式执行也检查，异常里不拼接回复原文。
    if not condition:
        raise AssertionError(label)


class FieldRun:
    def __init__(self, directory, cloud):
        self.directory = directory
        self.client = MapClient({"cloud": {"enabled": True, "timeout": 7}}) if cloud else None
        self.sent = set()
        self.turns = self.sections = self.agree = self.changed = self.errors = 0
        self.now = None
        self.step = "初始化"

    @contextmanager
    def scene(self, name):
        # 场景共用同一组临时文件，确保查错场景能在这里暴露。
        config = {
            "scene": name,
            "data_dir": self.directory,
            "city": "西安市",
            "members": [
                {"id": "a", "name": "小禾"},
                {"id": "b", "name": "小宁"},
                {"id": "c", "name": "小竹"},
            ],
            "relations": [
                {"speaker": "a", "alias": "姐姐", "target": "b"},
                {"speaker": "b", "alias": "弟弟", "target": "a"},
                {"speaker": "c", "alias": "妈妈", "target": "b"},
            ] if name == "home" else [],
            "cloud": {"primary_intent": True},
        }
        with closing(Core(config)) as core:
            paths = {row[1]: Path(row[2]).resolve() for row in core.db.execute("PRAGMA database_list")}
            check({"main", "items", "public"} <= paths.keys(), "三库未全部加载")
            check(all(paths[k].parent == Path(self.directory).resolve()
                      for k in ("main", "items", "public")), "库路径错误")
            self.core = core
            self.dialog = Session(config, core)
            if self.now is None:
                self.now = datetime(2026, 12, 22, 9, tzinfo=core.tz).timestamp()
            self.see()
            yield

    def see(self, *people, seconds=1):
        self.count = len(people)
        known = [p for p in people if p in self.core.names]
        self.core.observe(known, self.count, self.now)
        for _ in range(seconds * 2):
            self.now += 0.5
            self.core.observe(known, self.count, self.now)

    def say(self, text, action, *, voice=None, ok=True, local=False):
        self.turns += 1
        self.step = f"{self.core.scene}/{self.turns}/{action}"
        turn = self.dialog.begin(self.core.actor, self.now)
        check(turn["local_input"] is local, "本地输入标志异常")
        allowed = self.client is not None and text in ALLOW and not local
        proposal = {}

        def extract(value):
            # 仅传当前白名单原句，禁传上下文、身份、库记录与任何追问。
            check(value == text and text in ALLOW and not turn["pending"], "请求不在许可范围")
            check(value not in self.sent, "重复调用提取器")
            self.sent.add(value)
            try:
                proposal.update(self.client.extract(value))
            except (RuntimeError, OSError, ValueError, TypeError):
                self.errors += 1
            return proposal

        def forbid(_):
            raise AssertionError("受保护步骤调用了提取器")

        # Wi-Fi 全流程（包括发起和访客查询）都不得取得网络调用能力。
        protected = local or "密码" in text
        intent = self.dialog.interpret(
            turn, text, forbid if protected else extract if allowed else None
        )
        if allowed and text in self.sent:
            matched = proposal.get("action") == intent["action"]
            self.agree += int(matched)
            # 动作相同不等于模型起了作用。对同一轮再做纯本机解析，不重复提交。
            try:
                offline = self.dialog.interpret(dict(turn), text)
            except Unclear:
                offline = None
            changed = intent != offline
            self.changed += int(changed)
            print(f"MAP {self.step} action_match={int(matched)} intent_changed={int(changed)}",
                  flush=True)
        check(intent["action"] == action, "分类不符")
        answer = self.dialog.submit_verified(turn, intent, self.now, voice, self.count)
        check(answer["ok"] is ok, "授权或提交结果不符")
        return answer

    def finish(self, item, completed=True):
        self.core.finish(item.get("delivery_id") or item["id"], completed, self.now)

    def take(self, person, content, *, notice=False, completed=True):
        item = self.core.next_delivery(self.now)
        check(item and item["recipient"] == person, "投递对象不符")
        check(item["notice"] is notice and content in item["text"], "投递内容或方式不符")
        if notice:
            check("吃饭" not in item["text"], "多人提示泄露正文")
        self.finish(item, completed)

    def quiet(self):
        check(self.core.next_delivery(self.now) is None, "不应有待播内容")

    def passed(self, label):
        self.sections += 1
        print(f"PASS {self.sections:02d} {label}", flush=True)

    def personal(self):
        self.see("a")
        self.say("我明天得去修车", "note")
        self.say("给我自己记一条，周末去取快递", "note", voice="b", ok=False)
        self.see("guest")
        self.say("我的个人备忘", "notes", ok=False)
        self.see()
        note = self.say("我最近记了什么", "notes", voice="a")
        check(note["voice_only"] and "修车" in note["text"] and "快递" not in note["text"],
              "个人备忘隔离")
        self.finish(note)
        self.passed("个人备忘、身份冲突、访客拒读、单次声纹")
        self.say("给弟弟留言，外套在门边", "message", ok=False)
        self.say(DIRECT, "message", voice="b")
        self.say("我有留言吗", "inbox", ok=False)
        inbox = self.say("我有新留言吗", "inbox", voice="a")
        check(inbox["recipient"] == "a" and inbox["facts"]["留言"][0]["来自"] == "姐姐"
              and "带伞" in inbox["text"] and "外套" not in inbox["text"], "定向留言")
        self.finish(inbox)
        self.see("a")
        self.quiet()
        self.passed("称呼解析、定向留言、声纹收信、读后不重播")

    def shared(self):
        self.see("a")
        self.say("我刚把笔记本放在沙发上了", "remember")
        self.see()
        self.say(MOVE, "remember", voice="b")
        self.say(PRICE, "publish", voice="b")
        self.see("guest")
        self.say("我把笔记本放在楼下了", "remember", ok=False)
        self.say("把拿铁改成每杯二十元", "publish", ok=False)
        self.check_shared("柜子", "36元")
        self.passed("笔记本同义更新、访客拒写、两杯拿铁")

        self.see("a")
        before = len(self.sent)
        sample = "Demo@024"
        self.say("设置访客WiFi密码", "publish", ok=False)
        draft = self.say(sample, "publish", ok=False, local=True)
        check(sample in draft["display"], "本地核对")
        check(self.say("确认公开", "publish", local=True)["local_only"], "本地确认")
        self.see("guest")
        result = self.say("访客无线网密码是多少", "lookup")
        check(result["local_only"] and result["display"][0] == sample and "facts" not in result
              and "零二四" in result["speech"] and len(self.sent) == before, "本地公开查询")
        self.passed("访客 Wi-Fi 分步确认、屏显与朗读文本、全程零请求")

    def check_shared(self, place, total):
        check(place in self.say("笔电在哪", "recall")["facts"]["最新记录"], "物品位置")
        check(self.say("两杯拿铁多少钱", "lookup")["facts"]["合计"] == total, "合计")

    def reminders(self):
        self.see("a")
        self.say("一分钟后提醒我喝水", "remind")
        due = self.now + 60
        self.see()
        self.now = due - 1
        self.quiet()
        self.now = due
        self.take(None, "水")  # 允许“喝口水”等自然措辞。
        self.quiet()
        self.see("a")
        self.say("下次出门提醒我带充电器", "remind")
        self.see(seconds=4)
        self.see("guest")
        self.quiet()
        self.see("a")
        self.take("a", "充电器")
        self.quiet()
        self.passed("无人到点提醒、离开后本人返回、访客不消耗")

    def family(self):
        self.see("b")
        self.say("我们家平时晚上七点吃饭", "publish")
        self.say(FAMILY, "family")
        self.quiet()
        self.see("a", "c")
        self.take(None, "留言", notice=True)
        self.see("a")
        self.take("a", "六点吃饭")
        self.quiet()
        self.see("c")
        self.take("c", "六点吃饭", completed=False)
        self.take("c", "六点吃饭")
        self.quiet()
        self.see()
        self.now = datetime(2026, 12, 22, 17, 29, 59, tzinfo=self.core.tz).timestamp()
        self.quiet()
        self.now += 1
        self.take(None, "六点吃饭")
        self.quiet()
        check("七点" in self.say("我们家几点吃饭", "lookup")["text"], "固定资料被覆盖")
        self.passed("全家逐人送达、多人隐藏、未读重试、17:30 广播不改固定晚饭时间")

    def run(self):
        with self.scene("home"):
            self.personal()
            self.shared()
            self.reminders()
            self.family()
        with self.scene("office"):
            self.see("a")
            check("修车" not in self.say("我的个人备忘", "notes")["text"], "备忘串场")
            check("柜子" not in self.say("电脑在哪", "recall")["text"], "物品串场")
            self.say("拿铁多少钱", "lookup", ok=False)
            self.say("笔记本放在会议室了", "remember")
            self.say("拿铁每杯十二元", "publish")
            self.check_shared("会议室", "24元")
        with self.scene("home"):
            self.check_shared("柜子", "36元")
            self.see("a")
            self.quiet()
            self.see("c")
            self.quiet()
        self.passed("办公室同名物品和价格独立、重开家庭库未重复投递")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cloud", action="store_true", help="允许四句指定的虚构文本调用 MAP")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="xs-field-") as directory:
        run = FieldRun(directory, args.cloud)
        print("模拟身份、时钟与播放 · 临时三库 ·", "限量云端提取" if args.cloud else "纯离线")
        try:
            run.run()
        except Exception as error:
            label = error.args[0] if isinstance(error, AssertionError) else type(error).__name__
            print(f"FAIL {run.step} {label}")
            return 1
        finally:
            calls = len(run.sent)
            print(f"SUMMARY groups={run.sections} turns={run.turns} calls={calls} "
                  f"action_match={run.agree} fallback={calls-run.agree} "
                  f"errors={run.errors} intent_changed={run.changed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
