"""只把本轮已获准播报的事实交给模型。生成结果不进入业务逻辑和数据库。"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

from .cloud import CloudError
from .wording import addressed

log = logging.getLogger("xiaosong")
# 时间、数量、否定、转交对象和执行状态不能因为润色而改变。
_CRITICAL = re.compile(
    r"[0-9]+|[零〇一二三四五六七八九十百千万两半]+(?=点|分|秒|时|天|个|份|次|片|元|件|月|日|号|瓶|杯)"
    r"|今天|明天|后天|上午|下午|晚上|早上|不要|不必|不|禁止|取消|别|勿|没有|没|已送达|已发送|已删除|已完成|大家|所有人|全体"
)


def _critical(s):
    # “别忘了”是肯定提醒，并不表示禁止做这件事。
    return _CRITICAL.findall(re.sub(r"(?:不要|别)忘(?:了|记)?", "", s))


# 天气数值要连同正负号和单位一起核对，特别是零下温度、体感和降水概率。
_MEASURE = re.compile(r"(?:零下|负|[-−])?\d+(?:\.\d+)?(?:摄氏度|度|%|公里)")

# 相同数字并不意味着相同时间，例如“昨晚八点”和“明早八点”。
_NOTE_TIME = re.compile(
    r"大?[前后]天|[昨今明](?:天|日|儿个?|早|晚|夜)|"
    r"(?:上|这|本|下)?个?(?:周|星期|礼拜)[一二三四五六日天末]|"
    r"凌晨|清晨|早上|早晨|上午|中午|下午|傍晚|晚上|夜里|"
    r"[0-9零〇一二两三四五六七八九十]+(?:年|月|日|号|点半|点|时|分|刻)|"
    r"原计划|已经|做完|办完|完成了|修好了|去了"
)


def _weather_ok(facts, spoken):
    if _MEASURE.findall(facts) != _MEASURE.findall(spoken):
        return False
    if any((word in spoken) != (word in facts) for word in ("体感", "雨", "雪", "雾", "风速")):
        return False
    if re.search(r"必然|肯定|一定会|绝对|保证|百分之百|天气[：:]|建议[：:]", spoken):
        return False
    return True


@dataclass(frozen=True)
class Request:
    kind: str
    source: str
    name: str = ""
    required: tuple[str, ...] = ()
    context: dict | None = None

    def facts(self):
        if self.context:
            return json.dumps(self.context, ensure_ascii=False, separators=(",", ":"))
        if self.kind in ("timer", "public") and self.required:
            return self.required[0]
        return self.source.removeprefix(self.name + "，") if self.name else self.source

    def accepts(self, text):
        if not isinstance(text, str) or not text or len(text) > len(self.source) + 48:
            return False
        if self.name and not text.startswith((self.name + "，", self.name + ",")):
            return False
        facts = self.facts()
        spoken = text.removeprefix(self.name + "，") if self.name else text
        if _critical(spoken) != _critical(facts):
            return False
        if self.kind == "notes" and _NOTE_TIME.findall(spoken) != _NOTE_TIME.findall(facts):
            return False
        if (
            self.kind == "lookup"
            and self.context
            and "单价" in self.context
            and re.search(r"下单|您要了|你要了|已订|已购买|已付款|成交", spoken)
        ):
            return False
        if self.kind == "family" and (
            not re.search("转告|转达|带到|传达|传话|告诉", spoken)
            or re.search("送达|已读|听到|听过|已经转|都知道|收到了", spoken)
            or bool(re.search("广播|到点|再提醒", spoken))
            != bool(re.search("广播|到点|再提醒", facts))
        ):
            return False
        if self.kind in ("lookup", "publish") and any(v not in spoken for v in self.required):
            return False
        if self.kind == "weather" and (
            not _weather_ok(facts, spoken) or any(v not in spoken for v in self.required)
        ):
            return False
        if self.context:
            labels = [msg["来自"] for msg in self.context.get("留言", [])]
            if labels and (not spoken.startswith(labels[0]) or "我" in spoken):
                return False
            if "收件人" in self.context:
                labels.append(self.context["收件人"])
            rest = spoken
            for label in labels:
                _, found, rest = rest.partition(label)
                if not found:
                    return False
            if any(k in spoken for k in ("原话", "最新记录", "收件人", "物品或主题", "{", "}")):
                return False
        return True


def render(client, request, stop):
    """网络工作线程不接触成员库，停止后不再合成或交付已失效的回答。"""
    if stop.is_set() or len(request.source) > 320:
        return None
    try:
        facts = request.facts()
        text = request.source
        for attempt in range(2 if request.context else 1):
            if stop.is_set():
                return None
            line = client.compose(request.kind, facts, **({"retry": True} if attempt else {}))
            if stop.is_set():
                return None
            candidate = addressed(request.name, line)
            if request.accepts(candidate) and (
                line == facts or client.faithful(request.kind, facts, line)
            ):
                text = candidate
                log.info("已采用云端转述 %s", request.kind)
                break
        else:
            log.info("云端改写未通过核对，改用原文")
        if stop.is_set():
            return None
        try:
            wav = client.speech(text)
        except CloudError:
            log.warning("云端合成不可用，保留核对后的回复文字")
            return None if stop.is_set() else (text, None)
        if not stop.is_set() and wav:
            log.info("云端语音已就绪 %s", request.kind)
            return text, wav
    except CloudError:
        log.warning("云端回复不可用，改用板端播报")
    return None
