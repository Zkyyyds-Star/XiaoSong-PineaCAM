"""一轮指令的本地身份复核、澄清和一次性提交。"""

from __future__ import annotations

import re
from uuid import uuid4

from . import family, knowledge, memory, personal
from .core import _key, shared
from .info_intent import (
    WIFI_ITEM,
    normalize_password,
    parse_info,
)
from .intent import Interpreter, Unclear, clean, number, weather_query, when
from .weather_reply import weather_answer
from .wording import addressed


def response(text, **fields):
    return {"text": text, "ok": False, **fields}


def resolve_actor(
    face: str | None,
    speaker: str | None,
    count: int,
    conflicted: bool = False,
) -> tuple[str | None, str]:
    """只判断本轮使用者。识别成功并不自动获得播放私人内容的权限。"""
    if count < 0:
        return None, "invalid_frame"
    if conflicted or (face and speaker and face != speaker):
        return None, "conflict"
    if count > 1 and not speaker:
        return None, "multiple"
    if speaker:
        return speaker, "both" if face else "voice"
    if face:
        return face, "face"
    return None, "unknown"


_REJECT = {
    "invalid_frame": "摄像头暂时不可用，请稍后重试。",
    "conflict": "本轮身份不一致，请单独面对镜头重新唤醒。",
    "multiple": "画面中有多人，请一位已登记的成员单独说话。",
    "unknown": "还没认出你，请正对镜头或用已登记的声音重新说一遍。",
}
_WRITE_ACK = {
    "note": "已经记在你的个人备忘里了。",
    "message": "留言已保存。",
    "family": "全家留言记好了，我会分别转告。",
    "family_again": "已设置到点广播。",
    "remind": "提醒已设置。",
    "remember": "已保存到共享备忘。",
    "publish": "公开资料已经保存。",
}
_PRIVATE_QUERY = "请本人单独面对镜头，确认身份后再查询。"
_EXPIRED = "上一条请求已失效，请从头再说一次。"
_COLORS = "红橙黄绿青蓝紫黑白灰粉棕褐金银"


def _choose_item(raw, choices):
    """只从上次实际给出的候选中选一个，始终返回原名。"""
    word = _key(raw)
    if word in ("是", "是的", "对", "对的", "没错", "就是它", "就是这个", "确认"):
        return choices[0] if len(choices) == 1 else None
    word = re.sub(r"^(?:我说的是|我指的是|我选|我要|就是|就选|选|是)[,，]?", "", word)
    names = [_key(name) for name in choices]
    if word in names:
        return choices[names.index(word)] if names.count(word) == 1 else None
    ordinal = re.fullmatch(r"第?([一二三123])(?:个|件|项|台|本|号|种|条|把)?", word)
    if ordinal:
        index = number(ordinal[1]) - 1
        return choices[index] if index < len(choices) else None
    if word == "最后一个":
        return choices[-1]
    if len(choices) == 2 and word in ("前者", "后者"):
        return choices[0 if word == "前者" else 1]

    # 只用回答本身作修饰词，不从整句中截取可能带否定或并列的片段。
    word = re.sub(r"(?:那|这)(?:个|件|本|台|把)$", "", word).removesuffix("的")
    if not word or word.startswith(("别", "不", "没", "取消")):
        return None
    if len(word) > 2 and word.endswith("用"):
        word = word[:-1]
    word = word.replace("色的", "色")
    if len(word) == 2 and word.endswith("色") and word[0] in _COLORS:
        word = word[:-1]
    if len(word) < 2 and word not in _COLORS + "大小":
        return None
    matches = [name for name, key in zip(choices, names) if word in key.replace("色的", "色")]
    return matches[0] if len(matches) == 1 else None


def _item_hint(action, choices):
    prompt = "可以回答是" if len(choices) == 1 else "请说物品名称或序号"
    extra = "，或说新物品" if action == "remember" else ""
    return "请再喊小松，" + prompt + extra + "。也可以说取消。"


class Session:
    def __init__(self, cfg, core):
        self.core = core
        self.parser = Interpreter(cfg)
        self.city = cfg.get("city", "")
        self.primary_intent = (cfg.get("cloud") or {}).get("primary_intent") is True
        self.pending = None
        self.forecast = None
        self.price_context = None
        self.local_next = False
        self.recent_family = None

    def update_weather(self, result, now):
        if result["expires_at"] <= now:
            return
        self.forecast = result
        if result["rain"]:
            self.core.execute(
                uuid4().hex,
                None,
                {
                    "action": "rain",
                    "text": result["text"],
                    "slot": result["slot"],
                    "expires_at": result["expires_at"],
                },
                now,
            )
        else:
            self.core.clear_rain()

    def begin(self, actor, now):
        if self.pending and (
            now > self.pending["expires"]
            or (
                self.pending["actor"] != actor and not self.pending["field"].startswith("wifi_")
            )
        ):
            self.pending = None
        if self.price_context and now > self.price_context[1]:
            self.price_context = None
        local = self.local_next or self.wifi_pending()
        self.local_next = False
        return {
            "actor": actor,
            "id": uuid4().hex,
            "pending": self.pending,
            "start": now,
            "local_input": local,
            "recent_family": self.recent_family,
            "last_price": self.price_context[0] if self.price_context else None,
        }

    def wifi_pending(self):
        return bool(self.pending and self.pending["field"].startswith("wifi_"))

    def interpret(self, turn, text, extract=None):
        """纯解析，可放到工作线程，不接触数据库。"""
        prev = turn["pending"]
        if turn.get("local_input") and not prev:
            raise Unclear("上一次密码录入已经结束，请重新设置。")
        if prev:
            raw = clean(text)
            if raw in ("取消", "算了", "不要了", "不记了", "停止"):
                return {"action": "cancel"}
            data = dict(prev["intent"])
            field = prev["field"]
            if field == "wifi_value":
                return dict(data, text=normalize_password(text))
            if field == "wifi_confirm":
                if raw in ("确认公开", "确定公开", "确认发布", "确认", "是的", "确认保存"):
                    return dict(data, confirm_wifi=True)
                return {"action": "cancel"}
            # 完整的新问题可以直接换话题。放弃旧草稿，重新验证身份，不承接上轮权限。
            if (
                (
                    field in ("item", "price_value")
                    or re.search(
                        r"告诉大家|给(?:全家|家人|大家|所有人)|通知大家|提醒(?:大家|所有人)",
                        raw,
                    )
                )
                and re.search(
                    r"多少钱|[几多]点开门|怎么收费|天气|气温|在哪|放哪|放在|最近记了什么|个人备忘|我的备忘|给(?:我)?自己[记寄]|提醒我|告诉大家|给(?:全家|家人|大家|所有人)|通知大家|提醒(?:大家|所有人)|^给.{1,12}留言|^我(?:今天|明天|后天).{0,5}(?:要|去|得)|^.+(?:一杯|每杯|一瓶|每瓶).+(?:元|块钱?)$",
                    raw,
                )
                and not knowledge.contains_secret(text)
            ):
                turn["pending"] = None
                return self.interpret(turn, text, extract)
            try:
                if personal.parse(text) or knowledge.contains_secret(text):
                    raise Unclear("还有一条追问，请先说取消，再重新唤醒我。")
            except ValueError as error:
                raise Unclear(str(error)) from None
            if field == "price_value":
                try:
                    filled = parse_info(data["item"] + "，" + text)
                except ValueError:
                    filled = None
                if (
                    not filled
                    or filled.get("item") != data["item"]
                    or filled.get("kind") != "price"
                    or filled["action"] != "publish"
                ):
                    raise Unclear("还没改价。请再说单价，或说取消。")
                return filled
            if field == "item" and prev.get("choices"):
                data.pop("synonyms", None)
                if data["action"] == "remember" and raw in ("这是新物品", "新物品"):
                    data["new_item"] = True
                else:
                    data["item"] = _choose_item(raw, prev["choices"])
            elif field == "time":
                data["when"] = when(raw, turn["start"], self.parser.zone)
            else:
                data[field] = raw
            return data
        raw = clean(text)
        if family.follow_up(raw):
            return dict(action="family_again", text=raw, source=turn.get("recent_family"))
        if raw in (
            "你能做什么",
            "你能干什么",
            "你会什么",
            "能查什么",
            "你能查什么",
            "使用帮助",
        ):
            return dict(action="lookup", kind="help", item="")
        try:
            intent = memory.classify(
                self.parser,
                text,
                turn["start"],
                turn.get("last_price"),
                extract,
                self.primary_intent,
            )
        except ValueError as error:
            raise Unclear(str(error)) from None
        if intent["action"] == "weather":
            turn["weather_query"] = weather_query(text, self.city)
        return intent

    def submit(self, turn, intent, now):
        """纯人脸和仿真模式也使用相同的共享权限。"""
        return self.submit_verified(turn, intent, now)

    def _wifi_write(self, turn, intent, actor, now, private):
        """先核验录入人，展示待核对的值。只有同一成员明确确认才落库。"""
        prev = turn["pending"]
        value = intent.get("text", "")
        if prev and (prev.get("verified") != actor or now > prev["expires"]):
            return response(_EXPIRED)
        if prev and prev["field"] == "wifi_confirm":
            if intent != dict(prev["intent"], confirm_wifi=True):
                return response("未确认，密码没有更改。")
            return None
        if intent.get("confirm_wifi") or intent.get("item") != WIFI_ITEM:
            return response(_EXPIRED)
        if not value and not prev:
            field = "wifi_value"
            prompt = "请再唤醒我，说出要公开的访客密码。这次只在本机听写。"
        elif (
            not isinstance(value, str)
            or not value.strip()
            or not re.fullmatch(r"[ -~]{1,63}", value)
        ):
            return response(
                "没有听清密码。请重新设置，使用数字、英文字母或符号。", local_only=True
            )
        else:
            field = "wifi_confirm"
            prompt = "所有来访者都能看到并听到这个密码。请核对屏幕，再唤醒我说确认公开或取消。"
            if not private:
                prompt = f"听到一个{len(value)}位密码，所有访客都能查询。要公开请再唤醒我说确认公开，否则请说取消。"
        self.pending = dict(
            actor=turn["actor"],
            verified=actor,
            field=field,
            expires=now + 180,
            id=turn["id"],
            intent=dict(intent),
        )
        self.local_next = True
        result = response(prompt, local_only=True, clarify=field)
        if value and private:
            result.update(
                recipient=actor,
                display=["待公开的访客密码", value, "重新唤醒后说确认公开或取消"],
            )
        return result

    def _check_item_reply(self, turn, intent, now, speaker):
        prev = turn["pending"]
        if prev is not self.pending:
            return response(_EXPIRED)
        verified = prev.get("verified", prev["actor"])
        if (
            now > prev["expires"]
            or turn.get("changed")
            or turn["actor"] != prev["actor"]
            or self.core.actor != prev["actor"]
            or (verified and speaker in self.core.names and verified != speaker)
            or (verified and turn.get("seen") not in (None, verified))
        ):
            self.pending = None
            return response(_EXPIRED)
        if intent["action"] == "cancel":
            self.pending = None
            return response("已取消这次操作。")
        draft = prev["intent"]
        if draft["action"] == "remember" and intent == dict(draft, new_item=True):
            return None
        item = intent.get("item")
        if item in prev["choices"] and intent == dict(draft, item=item):
            return None
        # 保留原候选、请求编号和原截止时间。无效回答不交给数据库。
        return response(
            "还没选定。候选有"
            + "、".join(prev["choices"])
            + "。"
            + _item_hint(draft["action"], prev["choices"]),
            clarify="item",
            choices=list(prev["choices"]),
        )

    def submit_verified(self, turn, intent, now, speaker=None, count=1):
        """先分离公开操作，再核对定向操作的本人身份和现场人数。"""
        self.price_context = None
        self.recent_family = None
        if turn["pending"] and turn["pending"] is not self.pending:
            return response(_EXPIRED)
        if turn["pending"] and turn["pending"]["field"].startswith("wifi_"):
            if turn["pending"] is not self.pending:
                return response(_EXPIRED)
            if intent["action"] == "cancel":
                self.pending = None
                return response("已取消，密码没有更改。", local_only=True)
            if intent.get("kind") != "wifi" or intent["action"] != "publish":
                self.pending = None
                return response(_EXPIRED)
        if turn["pending"] and turn["pending"].get("choices"):
            error = self._check_item_reply(turn, intent, now, speaker)
            if error:
                return error
        elif "new_item" in intent:
            return response("请先说出要记录的物品和位置。")
        self.pending = None
        if intent["action"] == "weather":
            answer = weather_answer(
                self.forecast, turn.get("weather_query", {}), self.city, now
            )
            actor = turn["actor"]
            if (
                answer["ok"]
                and actor
                and self.core.actor == actor
                and count == 1
                and not turn.get("multiple")
                and not turn.get("changed")
                and not turn.get("camera_failed")
                and speaker in (None, actor)
            ):
                name = self.core.addresses[actor]
                answer.update(greeting=name, text=addressed(name, answer["text"]))
            return answer

        initial, current = turn["actor"], self.core.actor
        if shared(intent):
            actor = None
            if not turn.get("changed") and not turn.get("multiple") and count in (0, 1):
                if initial and initial == current and speaker in (None, initial):
                    actor = initial
                elif (
                    speaker in self.core.names
                    and initial in (None, speaker)
                    and current in (None, speaker)
                ):
                    actor = speaker
            return self._commit(
                turn, intent, now, actor, speaker=speaker if speaker == actor else None
            )
        switched = bool(initial and current and initial != current)
        if speaker and turn.get("seen") not in (None, speaker):
            switched = True
        actor, reason = resolve_actor(
            initial, speaker, count, conflicted=bool(turn.get("changed") or switched)
        )
        if actor is None:
            if reason in ("unknown", "multiple") and intent["action"] in (
                "remember",
                "publish",
                "note",
                "message",
                "family",
                "family_again",
            ):
                return response(
                    "访客可以查询。添加资料或留言，请用已登记的人脸或声音再说一遍。"
                )
            return response(_REJECT[reason])
        if current and current != actor:
            return response(_REJECT["conflict"])
        if actor not in self.core.enrolled:
            return response(_REJECT["unknown"])

        # 说话人可以不在画面内。声纹结果只用于本轮，不写入人脸或在场状态。
        private = count == 1 and current == actor
        if (
            intent["action"] == "publish"
            and intent.get("kind") == "price"
            and not intent.get("text")
            and not turn["pending"]
        ):
            self.pending = dict(
                actor=self.core.actor,
                verified=actor,
                id=turn["id"],
                intent=dict(intent),
                field="price_value",
                expires=now + 90,
            )
            return response(
                f"{intent['item']}现在卖多少呢？再喊我说单价就好。", clarify="price_value"
            )
        if intent["action"] == "publish" and intent.get("kind") == "wifi":
            check = self._wifi_write(turn, intent, actor, now, private)
            if check is not None:
                return check
            intent = dict(turn["pending"]["intent"])
        if intent["action"] in ("remember", "publish") and turn["pending"]:
            if turn["pending"].get("verified", actor) != actor:
                return response(_EXPIRED)
        if intent["action"] in ("inbox", "notes") and speaker:
            # 声纹只在这一轮有效。零人画面也可领信，遇到多人、换人或失效画面不读私信。
            if (
                count not in (0, 1)
                or turn.get("multiple")
                or turn.get("camera_failed")
                or not self.core.voice_allowed(actor, now, inbox=True)
            ):
                return response(_PRIVATE_QUERY)
            # 本轮声纹已核实，即使此刻也能认脸，也使用同一份声纹凭据。
            # 这样收听时低头不会中断，屏幕一直隐藏正文。
            return self._commit(turn, intent, now, actor, speaker=speaker, voice_only=True)
        if intent["action"] in ("inbox", "notes", "reminders"):
            # 旧版调用没有连续单人标记，仍只能凭已稳定的人脸查询。
            if turn.get("multiple") or turn.get("solo_continuous") is False:
                return response(_PRIVATE_QUERY)
            if not private:
                if (
                    count != 1
                    or not speaker
                    or turn.get("solo_continuous") is not True
                    or not self.core.voice_allowed(actor, now)
                ):
                    return response(_PRIVATE_QUERY)
                return self._commit(turn, intent, now, actor, speaker=speaker, voice_only=True)
        if not private and not speaker:
            return response(_PRIVATE_QUERY)
        return self._commit(turn, intent, now, actor, speaker=speaker, private=private)

    def _commit(
        self, turn, intent, now, actor, *, speaker=None, private=True, voice_only=False
    ):
        action = intent["action"]
        if action == "cancel":
            return response("已取消这次操作。")
        prev = turn["pending"]
        if (
            prev
            and not prev.get("choices")
            and (prev.get("verified", prev["actor"]) != actor or now > prev["expires"])
        ):
            return response(_EXPIRED)
        if not private and action not in _WRITE_ACK:
            # 不领取播放凭据，避免把未读消息误标为已读。
            return response(_PRIVATE_QUERY)
        request = prev["id"] if prev else turn["id"]
        if voice_only:
            # 声纹只绑定当次语音。即使有歧义也重新提问，不能继承本轮身份。
            result = self.core.execute(
                request, actor, intent, now, verified_speaker=speaker, voice_only=True
            )
            if result.get("voice_only"):
                result["text"] = addressed(self.core.addresses[actor], result["text"])
            return result
        if speaker:
            result = self.core.execute(request, actor, intent, now, verified_speaker=speaker)
        else:
            result = self.core.execute(request, actor, intent, now)
        if result.get("ok") and action == "family" and intent.get("due") is None:
            self.recent_family = request
        if result.get("price_item"):
            self.price_context = (result["price_item"], now + 90)
        public_result = shared(intent) or action in ("remember", "publish")
        if not public_result and (not private or (speaker and self.core.actor != actor)):
            # 只返回固定文本，不能把姓名、候选人列表、时间或正文交给播放器。
            if action not in _WRITE_ACK:
                return response(_PRIVATE_QUERY)
            if result["ok"]:
                if action == "message" and result.get("waiting_enrollment"):
                    return result
                line = _WRITE_ACK[action]
                if action == "family" and intent.get("due") is not None:
                    line += "也设置了到点广播。"
                return {"ok": True, "text": line}
            if action in ("family", "family_again"):
                return response(result["text"])
            if result.get("clarify") == "recipient":
                return response("收件人不明确，请重新唤醒，用完整姓名再说一遍。")
            if result.get("clarify") == "time":
                return response("时间不明确，请重新唤醒，说出未来的具体时间和提醒内容。")
            return response("没有保存，请重新唤醒并说出完整指令。")
        if result.get("clarify"):
            draft = dict(intent)
            draft.pop("synonyms", None)
            draft.pop("new_item", None)
            self.pending = dict(
                actor=actor,
                id=request,
                expires=now + 45,
                intent=draft,
                field=result["clarify"],
            )
            if result["clarify"] == "item":
                # 运行层按画面中的人清理追问。镜头外的声纹只用于检查有无换人。
                self.pending.update(actor=self.core.actor, verified=actor)
                if result.get("choices"):
                    self.pending["choices"] = list(result["choices"])
            result["text"] += "请再喊小松后回答，或说取消。"
        if public_result:
            # 称呼不等于收件人。即使人走开，也不能取消共享结果的朗读。
            if actor and private and not result.get("local_only"):
                result["greeting"] = self.core.addresses[actor]
            else:
                actor = None
        else:
            result["recipient"] = actor
        result["text"] = addressed(self.core.addresses.get(actor), result["text"])
        return result
