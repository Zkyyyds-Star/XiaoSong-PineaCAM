"""板端主循环。视觉和 SQLite 在主线程，录音和播放串行，网络请求不占用摄像头线程。"""

from __future__ import annotations

import logging
import os
import re
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Lock
from time import monotonic, sleep, time

from .audio import Audio, AudioError, DepartureStop, followup_speech
from .battery import BatteryMonitor
from .cloud import GENERIC, CloudError, MapClient
from .core import Core, shared
from .intent import Unclear
from . import delivery, local_voice
from .maintenance import DailyCleanup
from .replies import Request, render
from .session import Session, response
from .speaker import identify, prompt, voice_path
from .touch import PRIVATE_ACTIONS, Touch, TouchFeed
from .vision import Vision
from .weather import forecast
from .wording import PROMPTS, addressed, line_for, sentence

log = logging.getLogger("xiaosong")


def _dictation(text):
    # 对话模型有时会替助手作答。确认语不能成为一条新指令。
    from .personal import incomplete_plan

    if not text or incomplete_plan(text) or re.search(
        r"^(?:好的|好[的啊呀啦，,]|当然|没问题|收到|可以的|用户|助手|抱歉|对不起|我听到)"
        r"|(?:我会|我将|已为|提醒[你您]|帮[你您]|为[你您]|无法识别|没有听清|听不清|转写结果|逐字重复|下面这句话)",
        text.strip(),
    ):
        raise CloudError("云端未返回原话")
    return text


def play(item, audio, stop, cache):
    """只有固定提示音写入磁盘，定时提醒的预合成音频仅在内存短暂保留。"""
    if stop.is_set():
        return False
    if item.get("_local_clip"):
        wav = local_voice.render_local(item["_local_clip"], item)
        return bool(wav) and not stop.is_set() and audio.play_wav(wav, stop)
    if item.get("local_only"):
        return audio.speak(item.get("speech", item["text"]), stop)
    if item.get("timer_wav"):
        return audio.play_wav(item["timer_wav"], stop)
    if item.get("line_wav"):
        return audio.play_wav(item["line_wav"], stop)
    if "ack" in item:
        return prompt(audio, cache, item["ack"], stop)
    if item["text"] in GENERIC:
        return prompt(audio, cache, GENERIC.index(item["text"]), stop)
    return audio.speak(item["text"], stop)


@dataclass
class _Preview:
    """单条自动留言或出门提醒的短时内存预合成。没有播放权限。"""

    recipient: str
    request: Request
    expiry: float
    started: float
    cancel: Event
    job: Future


class Device:
    def __init__(self, cfg, vision, audio, *, enrolled=None):
        self.cfg, self.vision, self.audio = cfg, vision, audio
        self.core = Core(cfg, enrolled=enrolled)
        self.cleanup = DailyCleanup(self.core)
        self.offline_until = {}
        self.battery = BatteryMonitor(cfg["data_dir"])
        self.dialog = Session(cfg, self.core)
        self.client = MapClient(cfg)
        self.sound = ThreadPoolExecutor(1, "voice")
        self.alarm = ThreadPoolExecutor(1, "alarm")
        self.net = ThreadPoolExecutor(2, "network")
        self.cache = Path(cfg["data_dir"]) / "prompts"
        self.stop = Event()
        self.mode = "idle"
        self.job = self.weather_job = self.pending = self.turn = None
        self.last_screen = self.active = None
        self.next_weather = self.retry = self.retry_play = 0
        self.deadline = 0
        self.notice = ""
        self.hold = 0
        self.last_frame = None
        self.frame_limit = float(cfg.get("frame_timeout", 1.5))
        self.last_poll = 0
        self.warmed = False
        self.touch = None
        self.touch_feed = None
        self.touched = False
        self.manual = False
        self.menu = (
            Touch(self)
            if hasattr(vision, "render_menu") and getattr(vision, "_star", True) is not None
            else None
        )
        self.direct = self.control = self.queued_plan = self.record_plan = None
        self.exit_tap = False
        self.count = -1
        self.cue = Event()
        self.awake = Event()
        self.lines = {}
        self.cue_text = line_for(4)
        self.cue_actor = None
        self.ready = Event()
        self.face_in_frame = None
        self.timer = self.timer_wav = self.timer_job = self.ringing = None
        self.timer_cloud = self.timer_line = None
        self.timer_cancel = Event()
        self.reply_deadline = 0
        self.recheck_until = 0
        self.voice_window = self.last_interruption = 0
        self.receipt = None
        self.preview = None
        self.departures = {}
        self.announced = {}
        self.mail = {}
        self.mail_stamp = None
        self.wake_notified = None
        self.checking_voice = Event()
        self.wake_message = ""
        self.output_lock = Lock()
        self.timer_stop = Event()
        self.guided = hasattr(audio, "on_wake")
        self.voices = cfg.get("speaker", {}).get("enabled", True) and any(
            voice_path(cfg, m["id"]).is_file() for m in cfg["members"]
        )
        if self.guided:
            if hasattr(audio, "on_detected"):
                audio.on_detected = self.awake.set
            if hasattr(audio, "need_wake_voice"):
                audio.need_wake_voice = lambda: self.voices and bool(self.mail)
            audio.on_wake = self.on_wake
            audio.on_ready = self.ready.set

    def say(self, index, stop, name=None):
        try:
            with self.output_lock:
                clip = self.lines.get((index, name)) or self.lines.get((index, None))
                if clip:
                    return self.audio.play_wav(clip, stop)
                return prompt(self.audio, self.cache, index, stop)
        except (OSError, AudioError):
            log.warning("提示音未播放，请看屏幕")
            return False

    def prepare(self):
        # 只预读小松的固定音包，缺少提示音时继续监听。
        if hasattr(self.audio, "play_wav"):
            from .starlight import fixed_clip

            for index in (*PROMPTS, 25):
                if self.stop.is_set():
                    return
                clip = fixed_clip(index, self.cache)
                if clip:
                    self.lines[index, None] = clip
            if (25, None) not in self.lines:
                log.warning("开场提示音不可用，继续监听")
                return
        if not self.stop.is_set():
            self.say(25, self.stop)

    def refresh_mail(self, now):
        stamp = self.mail_stamp
        if not stamp or stamp[0] != self.core.db.total_changes or not 0 <= now - stamp[1] < 0.2:
            # 没有登记能力的收件人无法触发身份核验，不应拖慢所有人的公开查询。
            self.mail = {
                member: counts for member, counts in self.core.wake_inbox(now).items()
                if member in self.core.enrolled
            }
            self.mail_stamp = (self.core.db.total_changes, now)

    def wake_member(self, now):
        if (
            self.count == 1
            and self.last_frame is not None
            and 0 <= now - self.last_frame <= self.frame_limit
        ):
            return self.core.actor
        return None

    def can_notify(self, member, now, turn=None):
        if (
            member not in self.mail
            or self.last_frame is None
            or not 0 <= now - self.last_frame <= self.frame_limit
            or self.count < 0
            or self.face_in_frame not in (None, member)
            or self.core.actor not in (None, member)
        ):
            return False
        if turn and (
            turn.get("changed")
            or turn.get("camera_failed")
            or turn.get("seen") not in (None, member)
            or turn["actor"] not in (None, member)
        ):
            return False
        return True

    def notify_unread(self, member, stop, turn=None):
        # 仅提示有信，不领正文、不继承身份。被中断时下次唤醒仍会提醒。
        if stop.is_set() or not self.can_notify(member, time(), turn):
            return False
        count, expiry = self.mail.get(member, (0, None))
        if not count or (expiry is not None and time() >= expiry):
            return False
        index = 0 if count == 1 else 28
        self.wake_message = GENERIC[index]
        try:
            ok = self.say(index, stop)
        finally:
            self.wake_message = ""
        if ok and not stop.is_set():
            self.announced[member] = time() + 60
            return True
        return False

    def on_wake(self, stop, verify_wake=None):
        self.awake.set()
        self.wake_notified = None
        self.cue_actor = None
        self.cue.set()
        try:
            actor = self.wake_member(time())
            member = actor
            if not actor and self.mail and verify_wake and not stop.is_set():
                self.checking_voice.set()
                try:
                    member = verify_wake(self.cfg)
                except Exception as exc:
                    log.warning("将用指令确认收件人 %s", type(exc).__name__)
                finally:
                    self.checking_voice.clear()
            if member and self.notify_unread(member, stop):
                self.wake_notified = True
            if stop.is_set():
                return
            # 提示音后重新看现场，不能用热词匹配结果作为命令的身份凭据。
            self.cue_actor = self.wake_member(time())
            if self.record_plan:
                self.cue_text = self.record_plan.cue
                try:
                    with self.output_lock:
                        if self.record_plan.kind == "member_name" and hasattr(self.audio, "play_wav"):
                            clip = local_voice.word("member_name")
                            if clip and self.audio.play_wav(clip, stop):
                                return
                        elif self.audio.speak(self.cue_text, stop):
                            return
                except (AudioError, OSError):
                    log.warning("菜单语音不可用，改为通用提示")
            name = self.core.addresses.get(self.cue_actor)
            self.cue_text = line_for(4, name)
            self.say(4, stop, name)
        finally:
            self.cue.clear()
            self.cue_text = line_for(4)
            self.cue_actor = None

    def command_speaker(self, pcm):
        try:
            return identify(self.cfg, pcm)
        except Exception as exc:
            log.warning("声纹不可用 %s", type(exc).__name__)
            return None

    def acknowledgement(self, answer, intent, turn):
        index = {"remind": 21, "remember": 2, "message": 22}[intent["action"]]
        person = answer.get("recipient")
        if intent["action"] == "remind" and intent.get("when") != "return":
            index = 24 if intent.get("public") else 23
            person = person or turn.get("speaker")
            answer.pop("recipient", None)
        if self.count > 1 or self.count < 0 or turn.get("multiple"):
            person = None
        name = answer.get("greeting") or self.core.addresses.get(person)
        answer["text"] = line_for(index, name)
        answer["ack"] = index
        answer["line_wav"] = self.lines.get((index, name)) or self.lines.get((index, None))

    def request_for(self, answer, intent, turn):
        """仅在本地鉴权及提交后调用。主线程提取最小的本轮事实。"""
        action = intent["action"]
        if (
            not answer.get("ok")
            or not self.client.replies
            or answer.get("local_only")
            or intent.get("kind") == "wifi"
        ):
            return None
        if action == "recall" and answer.get("info_kind"):
            action = "lookup"
        if action in ("publish", "lookup") and not answer.get("facts"):
            return None
        if action in (
            "inbox",
            "recall",
            "reminders",
            "weather",
            "publish",
            "lookup",
            "note",
            "notes",
            "family",
            "family_again",
        ):
            name = answer.get("greeting") or self.core.addresses.get(
                answer.get("recipient"), ""
            )
            return Request(
                action,
                answer["text"],
                name,
                answer.get("required", ()),
                context=answer.get("facts"),
            )
        if action not in ("message", "remember", "remind"):
            return None
        # 多人确认不能把姓名、内容或收件人重新加回去。
        if not shared(intent) and (self.count not in (0, 1) or turn.get("multiple")):
            return None
        person = answer.get("recipient") or turn.get("speaker")
        name = answer.get("greeting") or self.core.addresses.get(person, "")
        if action == "remind":
            body = intent["text"]
            if intent["when"] == "return":
                if not answer.get("recipient"):
                    return None
                text = addressed(name, "记好了，下次出门会提醒你" + sentence(body))
                return Request("ack_leave", text, name, ("下次出门", body))
            public = intent.get("public", False)
            target = "大家" if public else "你"
            stamp = self.core._date(intent["when"], reminder=True)
            # 相对时间沿用下单时的时长，避免把短倒计时念成一长串日期和秒数。
            delay = intent["when"] - turn["start"]
            if 0 < delay <= 3600 and delay % 60 == 0:
                stamp = f"{int(delay // 60)}分钟后"
            elif 0 < delay < 60 and delay == int(delay):
                stamp = f"{int(delay)}秒后"
            text = addressed(name, f"记好了，{stamp}提醒{target}" + sentence(body))
            return Request(
                "ack_public" if public else "ack_timer",
                text,
                name,
                (stamp, "提醒" + target, body),
            )
        if action == "message" and not answer.get("recipient"):
            return None
        # 留言确认只带已解析的收件人，不再次传送留言原文。
        return Request(
            "ack_message" if action == "message" else "ack_memo",
            answer["text"],
            name,
            context=answer.get("facts"),
        )

    def check_touch(self, now=None):
        """待机时轻触唤醒。启动、切换和播放中忽略残留触点。"""
        if self.touch is None:
            return
        if now is None:
            now = time()
        if isinstance(self.touch_feed, TouchFeed):
            queued = self.touch_feed.drain()
            while queued:
                stamp, epoch, x, y, pressed = queued.popleft()
                age = monotonic() - stamp
                reason = None
                if epoch is None:
                    reason = "interrupted"
                elif epoch != self.menu.epoch:
                    reason = "page_changed"
                elif age > 0.55 and not self.menu.delayed_navigation(
                    stamp, age, x, y, pressed, queued
                ):
                    reason = "expired"
                if reason:
                    self.menu.pressed = None
                    if pressed != self.touched:
                        print(
                            "XS_TOUCH_DOWN" if pressed else "XS_TOUCH_RELEASE",
                            reason,
                            flush=True,
                        )
                else:
                    self.menu.handle(x, y, pressed, now)
                self.touched = pressed
            return
        x, y, pressed = self.touch.read()
        if isinstance(self.menu, Touch):
            self.menu.handle(x, y, pressed, now)
            self.touched = bool(pressed)
            return
        # 图像资源不可用时只保留触屏唤醒，不恢复旧版免核验退出热区。
        if (
            pressed
            and not self.touched
            and self.mode in ("listen", "idle")
            and not self.turn
            and not self.audio.listening.is_set()
            and not self.cue.is_set()
            and not self.pending
        ):
            self.manual = True
            if self.mode == "listen":
                self.stop.set()
        self.touched = bool(pressed)

    def screen(self, title, lines, private=False):
        if self.menu:
            self.menu.hide()
        state = (title, tuple(lines), private, self.core.actor if private else None)
        if self.last_screen != state:
            self.vision.render(title, lines, private)
            self.last_screen = state

    def update_weather(self, now):
        if self.weather_job and self.weather_job.done():
            try:
                result = self.weather_job.result()
                self.dialog.update_weather(result, now)
                self.next_weather = min(now + 900, result["expires_at"])
            except Exception as exc:
                log.warning("天气未更新 %s", type(exc).__name__)
                self.next_weather = now + 300
            self.weather_job = None
        if (
            self.cfg["weather"].get("enabled")
            and not self.weather_job
            and now >= self.next_weather
        ):
            self.weather_job = self.net.submit(forecast, self.cfg, now)

    def wait_for_weather(self, now):
        """询问时若缓存失效，复用正在进行的请求或立刻补查一次。主线程继续取帧。"""
        query = self.turn.get("weather_query", {})
        if not self.cfg["weather"].get("enabled") or query.get("period") in (
            "other_city",
            "unsupported",
        ):
            return False
        cache = self.dialog.forecast
        if cache and cache.get("fetched_at", 0) <= now < cache["expires_at"]:
            current = cache.get("current")
            if (
                query.get("period") != "now"
                or self.cfg["weather"].get("provider") == "qweather"
            ):
                return False
            if current and -60 <= now - current["at"] <= 1800:
                return False
            if (
                not current
                and self.weather_job is None
                and now - cache.get("fetched_at", 0) < 60
            ):
                return False
        if "weather_until" not in self.turn:
            self.turn["weather_until"] = now + 8
            if self.weather_job is None:
                self.weather_job = self.net.submit(forecast, self.cfg, now)
        return self.weather_job is not None and now < self.turn["weather_until"]

    def frame(self):
        try:
            ids, count = self.vision.observe()
        except RuntimeError:
            ids, count = [], -1
        now = time()
        if self.last_frame is not None and now - self.last_frame > self.frame_limit:
            self.core.observe([], -1, now)
            if self.turn:
                self.turn["solo_continuous"] = False
                self.turn["camera_failed"] = True
        self.last_frame = now
        self.count = count
        self.face_in_frame = ids[0] if count == 1 and len(ids) == 1 else None
        self.core.observe(ids, count, now)
        if self.menu:
            if isinstance(self.menu, Touch):
                self.menu.advice.observe(self, now)
            self.menu.observe(now)
        if self.direct:
            queued = self.direct[0]
            if queued["actor"] and queued["actor"] != self.core.actor:
                queued["changed"] = True
        self.refresh_mail(now)
        for key, pending in list(self.departures.items()):
            if not pending.started <= now < pending.expiry:
                self.drop_departure(key)
        if self.preview and (
            # 出门提醒遇到空帧只保留短时合成缓存，不保留播放权限。
            # 多人、换人、相机故障、超时照常清除。留言仍在空帧时立即清除。
            (count != 1 and not (count == 0 and self.preview.request.kind == "leave"))
            or self.face_in_frame not in (None, self.preview.recipient)
            or not self.preview.started <= now < self.preview.expiry
        ):
            self.clear_preview()
        if self.pending and not self.allowed(self.pending):
            self.complete(self.pending, False, now)
            self.pending = None
        if self.turn:
            # 短暂低头不会把已确认的身份改成别人。换人时禁止沿用前一位的请求。
            if count < 0:
                self.turn["camera_failed"] = True
            if count != 1:
                self.turn["solo_continuous"] = False
            if self.face_in_frame:
                previous = self.turn.get("seen") or self.turn["actor"]
                if previous and previous != self.face_in_frame:
                    self.turn["changed"] = True
                self.turn["seen"] = self.face_in_frame
            if count > 1:
                self.turn["multiple"] = True
        if self.active and not self.allowed(self.active):
            self.stop.set()
        if self.dialog.pending:
            if self.dialog.wifi_pending():
                if now > self.dialog.pending["expires"]:
                    self.dialog.pending = None
            elif self.dialog.pending["actor"] != self.core.actor:
                self.dialog.pending = None
        return now, count

    def complete(self, item, done, now):
        hint = item.get("_local_clip")
        if hint in ("private", "leave") and (item.get("id") or item.get("delivery_id")):
            # 播放“稍后再听”没有转达正文，不签已读回执。网络恢复后重新核验再试。
            token = item.get("delivery_id") or item["id"]
            self.core.finish(token, False, now)
            self.clear_preview()
            self.drop_departure(item.get("departure_id"))
            if item.get("recipient"):
                self.offline_until[item["recipient"]] = now + 60
            return
        if done and hint in ("screen", "timer", "detail") and not (
            item.get("recipient") or item.get("voice_only") or item.get("display")
        ):
            # 念完短提示后留出看屏幕的时间。这里不保留私人内容和访客密码。
            self.notice = item["text"]
            self.hold = now + 4
        if "arrival" in item:
            # 通用提示音从来不领取已读凭据。将接下来的短时间留给同一条正文。
            if done and self.preview:
                self.recheck_until = min(self.preview.started + 8, now + 2.5)
            return
        if "battery" in item:
            self.battery.finish(item["battery"], done, now)
            return
        token = item.get("delivery_id") or item.get("id")
        if token:
            self.core.finish(token, done, now)
        if not item.get("recipient"):
            return
        if done and (item.get("id") or item.get("delivery_id")):
            self.offline_until.pop(item["recipient"], None)
            self.drop_departure(item.get("departure_id"))
            self.last_interruption = self.voice_window = self.recheck_until = 0
            self.receipt = None
            self.clear_preview()
        elif not done and self.receipt and self.receipt is item.get("_receipt"):
            # 短暂丢失人脸时不连续从头播放。只有本人重新核验后主动点击才算已听完。
            self.voice_window = now + 30
            self.recheck_until = self.last_interruption = 0
            self.clear_preview()
        elif not done and item.get("id"):
            if self.last_interruption and 0 <= now - self.last_interruption < 30:
                # 反复切换麦克风会让用户一直喊不醒。留出一段可主动领信的时间。
                self.recheck_until = 0
                self.voice_window = now + 18
                self.last_interruption = 0
            else:
                self.last_interruption = now
                self.recheck_until = now + self.core.stable + 0.8

    def clear_preview(self):
        if self.preview:
            self.preview.cancel.set()
            self.preview.job.cancel()
            self.preview = None

    def drop_departure(self, key):
        pending = self.departures.pop(key, None)
        if pending:
            pending.cancel.set()
            pending.job.cancel()

    def prepare_departure(self, turn, actor, now):
        # 只缓存本次已授权并落库的提醒。没有可播放的令牌，缓存不落盘。
        if not self.client.replies or not actor:
            return
        record = self.core.new_departure((turn.get("pending") or turn)["id"], actor, now)
        if not record:
            return
        key, request = record
        if key in self.departures:
            return
        if len(self.departures) >= 3:
            self.drop_departure(next(iter(self.departures)))
        cancel = Event()
        self.departures[key] = _Preview(
            actor, request, now + 12 * 3600, now, cancel,
            self.net.submit(render, self.client, request, cancel),
        )

    def prepare_message(self, item, now):
        """有稳定收件人才发起。生成期间归还播放凭据，保持唤醒和定时可用。"""
        request = item.get("reply")
        if not (
            self.client.replies
            and item.get("recipient")
            and request
            and request.kind in ("message", "leave")
            and (self.mode == "listen" or self.warmed)
        ):
            return False
        if not self.allowed(item):
            self.core.finish(item["id"], False, now)
            return True
        key = item.get("departure_id")
        cached = self.departures.get(key)
        if cached:
            if (
                cached.recipient == item["recipient"] and cached.request == request
                and cached.started <= now < cached.expiry
            ):
                if not cached.job.done() and now - cached.started < 15:
                    self.core.finish(item["id"], False, now)
                    return True
                # 已等过本轮的云端任务。超时或只有文字时使用小松的本地提示，
                # 不因取消一个仍阻塞的请求再让本人等第二轮。
                if cached.job.done():
                    try:
                        ready = cached.job.result()
                    except Exception:
                        ready = None
                    if ready:
                        item["text"], item["line_wav"] = ready
                item.pop("reply")
                if not item.get("line_wav"):
                    self.drop_departure(key)
                return False
            self.drop_departure(key)
        if self.preview and (
            self.preview.recipient != item["recipient"]
            or self.preview.request != request
            or not self.preview.started <= now < self.preview.expiry
        ):
            self.clear_preview()
        if not self.preview:
            cancel = Event()
            self.preview = _Preview(
                item["recipient"],
                request,
                min(item.get("expiry", now + 30), now + 30),
                now,
                cancel,
                self.net.submit(render, self.client, request, cancel),
            )
        p = self.preview
        wait = 15 if request.kind == "leave" else 8
        if not p.job.done() and now - p.started < wait:
            self.core.finish(item["id"], False, now)
            return True
        # 只有再次领到同一人的同一内容才可使用结果。后续仍然逐帧检验新凭据。
        item.pop("reply")
        if p.job.done():
            try:
                result = p.job.result()
                if result:
                    item["text"], item["line_wav"] = result
            except Exception:
                log.warning("自动播报改用小松提示音")
        else:
            p.cancel.set()
            p.job.cancel()
        return False

    def arrival_prompt(self, now):
        p = self.preview
        if (
            not p
            or p.request.kind != "message"
            or not self.guided
            or not self.warmed
            or self.awake.is_set()
            or self.core.actor != p.recipient
            or now < self.announced.get(p.recipient, 0)
            or (self.timer and self.timer[1] - now < 6)
        ):
            return None
        # 首次确认有信就给一个不含人名、正文的反馈。识别起伏不能反复打扰。
        self.announced[p.recipient] = now + 60
        return dict(text=GENERIC[0], arrival=p.recipient, expiry=p.expiry)

    def allowed(self, item):
        if "arrival" in item:
            return (
                time() < item["expiry"]
                and self.count == 1
                and self.face_in_frame in (None, item["arrival"])
            )
        token = item.get("delivery_id") or item.get("id")
        if token and not self.core.delivery_valid(token, time()):
            return False
        if token and item.get("departure_id"):
            # 凭据在首帧写入前持续核验本人，之后仅允许播完这一条。
            return True
        if "battery" in item:
            return item["battery"] == self.battery.alert
        if item.get("voice_only"):
            return self.core.voice_allowed(item["recipient"], time(), item["delivery_id"])
        return not item.get("recipient") or self.core.actor == item["recipient"]

    def start_voice(self, item, now):
        if not self.allowed(item):
            self.complete(item, False, now)
            return
        self.active = item
        if self.timer and item.get("timer_id") == self.timer[0]:
            self.take_timer(item)
        self.stop = Event()
        request = item.pop("reply", None)
        if item.get("local_only"):
            request = None
        if self.client.replies and request and (not self.timer or self.timer[1] - now > 8):
            self.mode = "reply"
            self.reply_deadline = now + 8
            self.job = self.net.submit(render, self.client, request, self.stop)
            return
        self.play_active()

    def play_active(self):
        self.mode = "play"
        item = self.active
        token = item.get("id") or item.get("delivery_id")
        if hasattr(self.audio, "play_wav") and (
            item.get("local_only") or item["text"] not in GENERIC
        ):
            kind = local_voice.route(item)
            if kind:
                item["_local_clip"] = kind
                log.info("使用小松本地音包 %s", kind)
        if item.get("departure_id"):
            signal = self.core.departure_signal(token, time())
            if signal is None or self.stop.is_set():
                self.complete(item, False, time())
                self.job = self.active = None
                self.mode = "idle"
                return
            self.stop = DepartureStop(signal)
        if (token and item.get("recipient") and self.menu and self.touch is not None
                and not item.get("_local_clip")):
            self.receipt = self.core.message_receipt(token, time())
            if self.receipt:
                item["_receipt"] = self.receipt
        self.job = self.sound.submit(play, self.active, self.audio, self.stop, self.cache)

    def take_timer(self, item):
        """到点只取现成音频。迟到的云端结果不能覆盖下一条提醒。"""
        item["timer_wav"] = self.timer_wav
        if not self.timer_wav and hasattr(self.audio, "play_wav"):
            item["_local_clip"] = "timer"
        if self.timer_line:
            item["text"] = self.timer_line
        self.timer_cancel.set()
        self.timer_cloud = self.timer = self.timer_wav = self.timer_line = None

    def poll_timer(self):
        if self.timer_cloud is not None and self.timer_cloud.done():
            try:
                ready = self.timer_cloud.result()
                if ready and ready[1]:
                    self.timer_line, self.timer_wav = ready
            except Exception:
                log.warning("使用本地定时语音")
            self.timer_cloud = None

    def parse_pcm(self, turn, pcm):
        try:
            if turn.get("notified") and not followup_speech(pcm):
                return None
            # 没有从唤醒阶段确认收件人时，先用完整指令在本机比对。
            # 公开问题的提示不会给该问题附加成员权限。
            checked = False
            verified = None
            if (
                self.guided
                and self.mail
                and not turn.get("notified")
                and not self.stop.is_set()
            ):
                member = self.wake_member(time())
                if not member and self.voices:
                    self.checking_voice.set()
                    try:
                        checked = True
                        verified = self.command_speaker(pcm)
                        member = verified
                    finally:
                        self.checking_voice.clear()
                if member and self.notify_unread(member, self.stop, turn):
                    turn["notified"] = True
            plan = turn.get("capture")
            if plan and plan.kind == "verify":
                # 仅比对当前短句，不在云端转写验证语音，不继承唤醒词身份。
                turn["speaker"] = verified if checked else self.command_speaker(pcm)
                if not plan.pending_name and plan.value in PRIVATE_ACTIONS:
                    if not turn["speaker"]:
                        raise Unclear("没有认出声音，请用登记的声音重试。")
                    return dict(action=plan.value)
                return dict(action="touch_access")
            if self.guided:
                self.say(6, self.stop)
            text = None
            if self.client.realtime and not turn.get("local_input"):
                try:
                    text = _dictation(self.client.transcribe(pcm))
                except CloudError:
                    log.warning("未获得可靠的云端听写，使用本地转写")
            online = bool(text)
            if not text:
                if self.guided:
                    self.say(20, self.stop)
                text = self.audio.transcribe(pcm)
            if not text:
                raise Unclear("请再说一遍。")
            # 云端听写偶尔漏掉最后一个词。仅用本轮原音复核，不猜缺失内容。
            if (delivery.unfinished_message(text) and
                    ((plan and plan.kind == "message") or
                     (not plan and re.search(r"留言|留个言|捎句话|留句话|转告|告诉", text)))):
                def compact(line):
                    return re.sub(r"[\s，、,。.!！?？…；;：:]+", "", line)

                if not online:
                    raise Unclear(delivery.INCOMPLETE)
                check = self.audio.transcribe(pcm)
                prefix = compact(text)
                if (not check or not compact(check).startswith(prefix)
                        or len(compact(check)) <= len(prefix) or delivery.unfinished_message(check)):
                    raise Unclear(delivery.INCOMPLETE)
                text = check
            extract = (
                self.client.extract
                if self.client.enabled and not turn.get("local_input")
                else None
            )
            if plan:
                intent = plan.interpret(self.dialog, turn, text, extract)
            else:
                intent = self.dialog.interpret(turn, text, extract)
            if self.voices and not shared(intent) and intent["action"] != "cancel":
                turn["speaker"] = verified if checked else self.command_speaker(pcm)
            return intent
        except Unclear:
            raise
        except (AudioError, CloudError, ValueError) as error:
            log.warning("指令解析未完成 %s", type(error).__name__)
            raise Unclear("这次没能听清，请再喊小松重试。") from None

    def _ring(self, wav, stop, expiry):
        with self.output_lock:
            if not wav or stop.is_set() or (expiry is not None and time() >= expiry):
                return False
            return self.audio.play_wav(wav, stop)

    def _deadline(self, now):
        # 转写使用独立进程，不占用扬声器。到点可以同时放已合成的提醒。
        if self.timer_job:
            if not self.allowed(self.ringing):
                self.timer_stop.set()
            if not self.timer_job.done():
                return True
            try:
                ok = bool(self.timer_job.result()) and not self.timer_stop.is_set()
            except Exception:
                ok = False
            self.complete(self.ringing, ok, now)
            self.ringing = self.timer_job = None
            self.retry = now + 0.28
        if not self.timer:
            return False
        left = self.timer[1] - now
        if left <= 3 and self.active and "battery" in self.active:
            # 电量提醒主动让出扬声器，延后重试。
            self.stop.set()
        if self.mode == "listen" and left <= 1.4 and not (self.awake.is_set() and self.mail):
            self.stop.set()
        if (
            self.mode == "parse"
            and left <= 0
            and (self.timer_wav or hasattr(self.audio, "play_wav"))
            and not self.checking_voice.is_set()
            and not self.wake_message
        ):
            item = self.core.next_delivery(now, timers_only=True)
            if item and item["timer_id"] == self.timer[0]:
                self.ringing = item
                self.take_timer(item)
                self.timer_stop = Event()
                self.timer_job = self.alarm.submit(
                    self._ring, item.pop("timer_wav") or local_voice.timer_hint(),
                    self.timer_stop, item.get("expiry")
                )
                return True
            if item:
                self.complete(item, False, now)
        return False

    def advance(self, now):
        self.poll_timer()
        if self._deadline(now):
            return
        if self.mode == "listen" and self.audio.listening.is_set() and self.turn is None:
            if self.menu and self.menu.owner:
                self.menu.reset()
            self.turn = self.dialog.begin(self.core.actor, now)
            if self.record_plan:
                self.turn["capture"] = self.record_plan
                if self.record_plan.kind in ("verify", "member_name"):
                    self.turn["local_input"] = True
            self.turn["notified"] = bool(self.wake_notified)
            self.wake_notified = None
            self.turn["multiple"] = self.count > 1
            self.turn["camera_failed"] = self.count < 0
            self.turn["solo_continuous"] = self.count == 1
            self.turn["seen"] = self.face_in_frame
        if self.mode in ("play", "reply") and not self.allowed(self.active):
            self.stop.set()
            if "battery" not in self.active:
                self.screen("已暂停", ["请本人单独面对镜头"])
        if self.mode == "reply":
            if self.stop.is_set():
                self.job.cancel()
                self.complete(self.active, False, now)
                self.job = self.active = None
                self.mode = "idle"
            elif self.job.done() or now >= self.reply_deadline:
                if self.job.done():
                    try:
                        generated = self.job.result()
                        if generated:
                            self.active["text"] = generated[0]
                            if generated[1]:
                                self.active["line_wav"] = generated[1]
                    except Exception:
                        log.warning("云端回复出错，使用本地播报")
                else:
                    self.stop.set()
                    self.job.cancel()
                    self.stop = Event()
                self.play_active()
            return
        if self.mode == "parse" and now > self.deadline:
            self.turn["changed"] = True
        if not self.job or not self.job.done():
            return
        job, old = self.job, self.mode
        self.job = None
        self.mode = "idle"
        if old == "play":
            try:
                ok = bool(job.result()) and not self.stop.is_set() and self.allowed(self.active)
            except Exception as exc:
                ok = False
                log.warning("播报失败 %s", type(exc).__name__)
                if "battery" not in self.active:
                    self.notice = "播报失败，未读内容已保留"
                    self.hold = now + 3
                    self.retry_play = now + 12
            if not ok and not self.stop.is_set() and self.active.get("id"):
                # 音包损坏、禁音或驱动拒绝写入时归还凭据，避免抢占麦克风。
                self.retry_play = now + 12
            self.complete(self.active, ok, now)
            # 使用引导音包时，确认句播完就回到监听，无需再次加载合成模型。
            reheat = not self.guided and "ack" in self.active and hasattr(self.audio, "prewarm")
            self.active = None
            self.retry = now + 0.28  # 避免把扬声器尾音识别成唤醒词。
            if reheat and not self.timer_wav:
                self.mode = "warm"
                self.job = self.sound.submit(self.audio.prewarm)
        elif old == "listen":
            self.ready.clear()
            self.awake.clear()
            self.record_plan = None
            try:
                pcm = job.result()
            except Exception as exc:
                log.warning("唤醒服务未就绪 %s", type(exc).__name__)
                self.hold = self.retry = now + 3
                self.notice = "麦克风忙，稍后自动重试"
                pcm = None
            if pcm and not self.stop.is_set() and self.turn is not None:
                self.mode = "parse"
                self.deadline = now + 115
                self.job = self.sound.submit(self.parse_pcm, self.turn, pcm)
            elif (
                not pcm
                and self.turn
                and not self.turn.get("notified")
                and not self.stop.is_set()
                and self.guided
            ):
                self.turn = None
                self.start_voice(
                    response(line_for(26), line_wav=self.lines.get((26, None))), now
                )
            else:
                self.turn = None
        elif old == "parse":
            try:
                intent = job.result()
                if intent is None and self.turn.get("notified"):
                    self.turn = None
                    return
                if now > self.deadline:
                    raise Unclear("本轮识别已超时。")
                if intent["action"] == "weather" and self.wait_for_weather(now):
                    self.mode, self.job = "parse", job
                    return
                speaker = self.turn.get("speaker")
                if speaker and self.turn.get("seen") not in (None, speaker):
                    self.turn["changed"] = True
                if self.turn.get("multiple") and not speaker:
                    self.turn["changed"] = True
                selected = self.turn.get("capture")
                if (
                    selected
                    and selected.kind == "verify"
                    and intent["action"] == "touch_access"
                ):
                    if (
                        self.turn.get("multiple")
                        or self.turn.get("camera_failed")
                        or self.turn.get("changed")
                        or self.turn["actor"] not in (None, speaker)
                    ):
                        speaker = None
                    if selected.pending_name:
                        if not speaker or speaker != selected.owner:
                            self.menu.notice("没认出刚才的成员，姓名未保存", now)
                        else:
                            self.menu.confirm_name(
                                speaker, selected.value or None, selected.pending_name, now,
                                voice=True,
                            )
                    else:
                        self.menu.authorize(selected.value, speaker, now, voice=True)
                    self.turn = None
                    return
                if (selected and selected.kind == "member_name" and not speaker
                        and self.turn["actor"] is None and selected.owner in self.core.enrolled
                        and not any(self.turn.get(k) for k in ("multiple", "changed", "camera_failed"))
                        and self.turn.get("seen") in (None, selected.owner)
                        and self.count in (0, 1) and intent["action"] == "member_name"):
                    self.menu.verify_short_name(selected, intent["text"], now)
                    self.turn = None
                    return
                if (
                    selected
                    and selected.owner
                    and (
                        self.turn.get("changed")
                        or self.turn.get("camera_failed")
                        or self.turn["actor"] not in (None, selected.owner)
                        or self.turn.get("seen") not in (None, selected.owner)
                        or (speaker or self.turn["actor"]) != selected.owner
                    )
                ):
                    raise Unclear("操作人变了，请重新验证身份。")
                if selected and selected.kind == "member_name":
                    if (
                        intent["action"] != "member_name"
                        or selected.owner not in self.core.enrolled
                        or self.turn.get("multiple")
                        or self.count not in (0, 1)
                        or (speaker != selected.owner and self.wake_member(now) != selected.owner)
                    ):
                        raise Unclear("请由刚才的登记成员单独操作。")
                    self.menu.confirm_name(
                        selected.owner, selected.value or None, intent["text"], now,
                        voice=speaker == selected.owner,
                    )
                    self.turn = None
                    return
                answer = self.dialog.submit_verified(
                    self.turn, intent, now, speaker=speaker, count=self.count
                )
                if answer.get("ok"):
                    category = {
                        "publish": "公开资料",
                        "lookup": "公开资料",
                        "remember": "物品与共享备忘",
                        "recall": "公开资料" if answer.get("info_kind") else "物品与共享备忘",
                        "note": "个人备忘",
                        "notes": "个人备忘",
                        "message": "定向留言",
                        "family_again": "追加公共广播",
                        "family": "全家留言与广播"
                        if intent.get("due") is not None
                        else "全家留言",
                        "inbox": "定向留言",
                    }.get(intent["action"])
                    if category:
                        answer["category"] = category
                log.info(
                    "本轮操作 %s %s",
                    intent["action"],
                    "完成" if answer.get("ok") else "待确认或未执行",
                )
            except Unclear as exc:
                log.info("本轮未能确认操作，未保存")
                answer = response(str(exc))
                # 屏幕保留具体原因，普通听写失败优先使用现有精灵女声。
                if (not self.turn.get("local_input") and self.lines.get((26, None))
                        and re.search("听清|听懂|换一种说法|重新说一条|再说一遍|请说清", str(exc))):
                    answer["line_wav"] = self.lines[26, None]
            except Exception as exc:
                log.warning("指令未完成 %s", type(exc).__name__)
                answer = response("这次处理遇到问题，请稍后查询。")
            if answer.get("ok"):
                if intent.get("action") in ("publish", "note", "family", "family_again",
                                            "remind", "message", "remember"):
                    answer["_written"] = True
                request = self.request_for(answer, intent, self.turn)
                if request:
                    answer["reply"] = request
                if (intent.get("action") in ("remind", "remember", "message") and self.guided
                        and not answer.get("waiting_enrollment")):
                    self.acknowledgement(answer, intent, self.turn)
            turn, self.turn = self.turn, None
            self.start_voice(answer, now)
            if (answer.get("ok") and intent.get("action") == "remind"
                    and intent.get("when") == "return"):
                try:
                    self.prepare_departure(turn, answer.get("recipient") or speaker, now)
                except Exception:
                    log.warning("出门提醒留到本人返回后准备")
        elif old == "prepare_timer":
            try:
                local_wav = job.result()
                if not self.timer_line:
                    self.timer_wav = local_wav
            except Exception as exc:
                log.warning("定时提醒改用小松提示音 %s", type(exc).__name__)
        elif old == "warm":
            try:
                job.result()
            except Exception as exc:
                log.warning("预加载失败 %s", type(exc).__name__)

    def _battery_ready(self, now):
        return (
            self.battery.ready(now)
            and self.warmed
            and not self.awake.is_set()
            and not self.manual
            and now >= self.recheck_until
            and (not self.dialog.pending or now > self.dialog.pending["expires"])
        )

    def auto_delivery(self, now):
        paused = self.offline_until.get(self.core.actor, 0)
        return self.core.next_delivery(now, timers_only=now < self.voice_window,
                                       defer_private=now < paused)

    def schedule(self, now):
        if self.ringing:
            return
        if self.direct:
            # 先让被动监听任务退出，复用语音的提交、授权、回复及播完回执。
            if self.mode == "idle":
                self.turn, intent = self.direct
                self.direct = None
                self.mode, self.job, self.deadline = "parse", Future(), now + 12
                self.job.set_result(intent)
            return
        # 从关键词命中到录音器关闭都是本轮的时间，包括提示音后的短暂停顿。
        if self.mode == "listen" and (
            self.audio.listening.is_set()
            or self.cue.is_set()
            or self.awake.is_set()
            or self.manual
            or self.stop.is_set()
        ):
            return
        if (
            not self.pending
            and not self.manual
            and self.mode in ("idle", "listen")
            and not self.turn
            and now >= self.retry_play
            and (
                now - self.last_poll >= 0.15
                or (self.timer and now >= self.timer[1])
                or (self.mode == "idle" and self._battery_ready(now))
            )
        ):
            self.last_poll = now
            self.pending = self.auto_delivery(now)
            if self.pending and self.prepare_message(self.pending, now):
                self.pending = self.arrival_prompt(now)
            if (
                not self.pending
                and self._battery_ready(now)
                and not (self.preview and self.preview.request.kind == "message")
                and now >= self.voice_window
            ):
                # 先让到期计时、留言及其重试使用扬声器。只停止被动唤醒监听。
                timer = self.core.next_timer()
                if not timer or (timer == self.timer and timer[1] - now > 15):
                    if self.mode == "listen":
                        if (
                            not self.stop.is_set()
                            and self.battery.prepare(now)
                            and not self.awake.is_set()
                        ):
                            self.stop.set()
                    elif item := self.battery.prepare(now):
                        self.start_voice(item, now)
                        return
        if self.pending:
            if self.mode == "listen":
                self.stop.set()
            elif self.mode == "idle":
                item, self.pending = self.pending, None
                self.start_voice(item, now)
        elif self.mode == "idle" and (now >= self.retry or self.manual):
            # 刚做完本机核验，先显示操作页。加载唤醒模型会阻塞触屏并挤占镜头的推理时间。
            if (not self.manual and self.menu and self.menu.owner
                    and self.menu.page in ("members", "methods", "name_confirm")):
                return
            if now < self.recheck_until and not self.manual:
                return
            if self.warmed and hasattr(self.audio, "prepare_timer"):
                first = self.core.next_timer()
                if first != self.timer:
                    self.timer_cancel.set()
                    self.timer_cancel = Event()
                    self.timer_cloud = self.timer_line = None
                    self.timer = first
                    self.timer_wav = None
                    if first:
                        if self.client.replies and first[1] - now > 5:
                            self.timer_cloud = self.net.submit(
                                render, self.client, first[3], self.timer_cancel
                            )
                        self.mode = "prepare_timer"
                        self.job = self.sound.submit(self.audio.prepare_timer, first[2])
                        return
                # 不在到点前几秒重新打开麦克风，驱动初始化会暂停画面更新。
                if self.timer and self.timer[1] - now <= 5 and now >= self.retry_play:
                    return
            if not self.warmed and hasattr(self.audio, "prewarm"):
                self.warmed = True
                self.mode = "warm"
                self.job = self.sound.submit(
                    self.prepare if self.guided else self.audio.prewarm
                )
            else:
                self.stop = Event()
                self.mode = "listen"
                fn = self.audio.capture if self.manual else self.audio.wait_command
                self.record_plan, self.queued_plan = (
                    self.queued_plan if self.manual else None,
                    None,
                )
                if self.manual:
                    self.awake.set()
                self.manual = False
                self.job = self.sound.submit(fn, self.stop)

    def camera_hint(self, count):
        """待机引导只用本帧状态，不显示姓名、分数或相机画面。"""
        if count < 0:
            return "镜头暂不可用，稍后再试"
        if count == 0:
            return "访客可查资料，添加需登记"
        if count > 1:
            return "有多人在场，私信稍后再读"
        if self.core.actor:
            return "已认出成员，说内容就能记"
        if self.face_in_frame:
            return "正在核对，请保持正对镜头"
        if not getattr(self.vision, "face_present", False):
            return "没拍到脸，请靠近并看向镜头"
        return "还没认出，可用登记的声音提问"

    def show(self, now, count):
        if self.ringing and not self.timer_stop.is_set() and self.allowed(self.ringing):
            self.screen("小松 · 定时提醒", [self.ringing["text"]])
        elif self.wake_message:
            self.screen("小松 · 新留言", [self.wake_message, "提示不会把留言标成已读"])
        elif self.checking_voice.is_set():
            self.screen("小松 · 我在", ["正在本机核对声音，请稍等"])
        elif self.mode == "listen" and self.pending and not self.awake.is_set():
            self.screen("小松 · 准备播报", ["请稍等，正在切换到扬声器"])
        elif self.mode == "idle" and now < self.recheck_until:
            self.screen("小松 · 播报暂停", ["请本人单独正对镜头", "认出你后会自动重试"])
        elif self.direct:
            if self.direct[1]["action"] == "weather":
                self.screen("小松 · 查询天气", ["正在查询最新天气，请稍等"])
            else:
                self.screen("小松 · 查询中", ["正在处理你的选择，请稍等"])
        elif (
            self.mode == "reply"
            and not self.stop.is_set()
            and not (self.active and self.active.get("weather"))
        ):
            self.screen("小松 · 准备回答", ["正在生成语音，请稍等"])
        elif self.active and not self.stop.is_set():
            item = self.active
            if "arrival" in item:
                self.screen("小松 · 有新留言", ["请保持正对镜头", "准备好就读给你听"])
                return
            if item.get("display") and item.get("local_only"):
                title = "访客 WiFi 密码" if item.get("ok") else "小松 · 核对密码"
                self.screen(title, item["display"], bool(item.get("recipient")))
                return
            if item.get("voice_only"):
                if item.get("_local_clip"):
                    self.screen("小松 · 语音暂不可用", ["内容已隐藏，请稍后再问"])
                else:
                    self.screen("小松 · 正在播报", ["已通过声纹识别", "正在播报私人内容"])
                return
            if item.get("departure_id") and self.core.actor != item.get("recipient"):
                self.screen("小松 · 出门提醒", ["正在播报，祝你一路顺风"])
                return
            lines = [item["text"]]
            if item.get("weather") and self.dialog.forecast:
                lines.extend(self.dialog.forecast.get("attributions", []))
            title = (
                "小松 · 低电量提醒"
                if "battery" in item
                else "小松 · 天气"
                if item.get("weather")
                else "小松 · " + item.get("category", "正在播报")
            )
            self.screen(title, lines, bool(item.get("recipient")))
        elif self.mode == "parse" and self.turn and "weather_query" in self.turn:
            self.screen("小松 · 查询天气", ["正在查询最新天气，请稍等"])
        elif (self.mode == "parse" and self.turn and self.turn.get("capture")
              and self.turn["capture"].kind == "member_name"):
            self.screen("小松 · 核对姓名", ["正在本机听写，请稍等", "看到姓名后，请核对每一个字"])
        elif self.mode == "parse":
            self.screen("小松 · 正在理解", ["正在识别你的指令", "请稍等，我会告诉你结果"])
        elif self.mode == "prepare_timer" or (
            self.mode == "idle" and self.timer and self.timer[1] - now <= 5
        ):
            self.screen("小松 · 定时提醒", ["已设置，正在准备播报"])
        elif self.mode == "warm":
            self.screen("小松 · 准备中", ["正在加载本地中文语音", "首次启动请稍候"])
        elif self.cue.is_set():
            self.screen(
                "小松 · 我在",
                [
                    self.record_plan.cue
                    if self.record_plan
                    else self.cue_text
                    if self.core.actor == self.cue_actor
                    else line_for(4),
                    "等我说完，再讲一句话吧",
                ],
            )
        elif self.audio.listening.is_set():
            local = (
                (self.turn or {}).get("local_input")
                or (self.record_plan and self.record_plan.kind in ("verify", "member_name"))
                or self.dialog.local_next
                or self.dialog.wifi_pending()
            )
            policy = (
                "本次指令可发送至云端"
                if self.client.realtime and not local
                else "语音在板上转写"
            )
            if self.record_plan and self.record_plan.kind == "verify":
                policy = "仅在本机核验声纹"
            hint = self.record_plan.cue if self.record_plan else "正在收音，说完请稍停顿"
            self.screen("小松 · 请说", [hint, policy])
        elif self.hold > now:
            self.screen("小松 · 提示", [self.notice])
        elif self.guided and self.mode == "listen" and not self.ready.is_set():
            self.screen("小松 · 准备中", ["正在打开麦克风", "稍后喊“小松小松”或点我说话"])
        elif self.mode == "listen" and (self.manual or self.awake.is_set()):
            self.screen("小松 · 我在", ["等我说完“请说”再开口"])
        elif (self.mode == "listen" and now < self.voice_window and self.receipt
              and self.menu and self.touch is not None and not self.dialog.pending):
            self.menu.show_receipt(now)
        elif self.mode == "listen" and now < self.voice_window:
            self.screen(
                "小松 · 可以唤醒",
                [
                    "刚才没播完，已经为你保留",
                    "喊“小松小松”或轻按屏幕",
                    "可以问我有哪些提醒或留言",
                ],
            )
        elif (
            self.mode == "listen" and self.preview and self.core.actor == self.preview.recipient
        ):
            self.screen(
                "小松 · 出门提醒" if self.preview.request.kind == "leave" else "小松 · 有新留言",
                ["请保持正对镜头，准备好就读给你听", "也可轻按屏幕，等我说完再问"],
            )
        elif self.dialog.wifi_pending():
            hint = (
                "只说要公开的访客密码"
                if self.dialog.pending["field"] == "wifi_value"
                else "请说“确认公开”或“取消”"
            )
            self.screen(
                "小松 · 可以唤醒",
                [
                    "访客 WiFi · 本机听写",
                    "重新唤醒，等“请说”后",
                    hint,
                    "需要同一位登记成员确认",
                ],
            )
        elif self.menu and self.touch is not None:
            self.menu.show(now)
        else:
            state = self.camera_hint(count)
            self.screen(
                "小松  /  可以唤醒",
                [
                    self.battery.hint or state,
                    "喊“小松小松”或轻点屏幕",
                    "听到“我在呢，请说”再开口",
                    "本句语音与本次播报可上云"
                    if self.client.realtime
                    else "语音本地转写，疑难句联网",
                    "可以问我：现在气温多少度？"
                    if self.cfg["weather"].get("enabled")
                    else "一分钟后提醒我喝水",
                    "可说“给自己记一条……”" if self.core.actor else "还可以问价格、访客 WiFi",
                ],
            )

    def run(self):
        try:
            try:
                from maix import touchscreen

                self.touch = touchscreen.TouchScreen()
                self.touch.clear()
                self.vision.show_exit = False
                if self.menu and isinstance(getattr(touchscreen, "__name__", None), str):
                    feed = TouchFeed(self.touch, self.menu)
                    try:
                        feed.start()
                        self.touch_feed = feed
                    except RuntimeError:
                        log.warning("触摸采集改用主循环")
            except (ImportError, RuntimeError, OSError):
                self.touch = None
            while not self.vision.check_exit():
                now, count = self.frame()
                self.battery.poll(now, playing=bool(self.active and "battery" in self.active))
                self.update_weather(now)
                self.advance(now)
                # 按下、抬手和显示共用本帧时间。否则新页面会因负时差而立即复位。
                self.check_touch(now)
                if self.exit_tap:
                    self.stop.set()
                    self.screen("小松 · 请稍候", ["正在切换设备，请稍等"])
                    break
                self.schedule(now)
                self.show(now, count)
                if (self.mode in ("idle", "listen") and self.warmed
                        and not (self.turn or self.pending or self.active or self.ringing
                                 or self.manual or self.direct or self.preview or self.touched)
                        and not self.stop.is_set() and not self.awake.is_set()
                        and not self.audio.listening.is_set() and not self.cue.is_set()
                        and (not self.timer or self.timer[1] - now > 10)):
                    self.cleanup.poll(now)
                sleep(0.024 if count >= 0 else 0.15)
        finally:
            self.stop.set()
            self.timer_stop.set()
            self.timer_cancel.set()
            self.clear_preview()
            for key in list(self.departures):
                self.drop_departure(key)
            if self.touch_feed:
                self.touch_feed.close()
            if self.touch:
                self.touch.close()
            self.sound.shutdown(wait=True, cancel_futures=True)
            self.alarm.shutdown(wait=True, cancel_futures=True)
            self.net.shutdown(wait=True, cancel_futures=True)
            self.audio.close()
            self.core.close()
        return self.control


def _run_once(cfg, note):
    vision = Vision(cfg)
    try:
        enrolled = set(vision.templates)
        if cfg.get("speaker", {}).get("enabled", True):
            enrolled.update(
                m["id"] for m in cfg["members"] if voice_path(cfg, m["id"]).is_file()
            )
        device = Device(cfg, vision, Audio(cfg), enrolled=enrolled)
        if note:
            device.notice = note
            device.hold = time() + 6
            device.screen("小松 · 提示", [note])
        return device.run()
    finally:
        vision.close()


def run(cfg):
    from .menu import _registered, enroll, switch_scene
    from .member_names import apply_saved
    from .settings import ROOT, load_active

    os.umask(0o077)
    cfg = apply_saved(cfg)
    note = ""
    while True:
        control = _run_once(cfg, note)
        if not control or control[0] == "exit":
            return
        if control[0] == "names":
            _, cfg, created = control
            note = "姓名已保存，请到成员管理登记人脸或声纹" if created else "姓名已更新"
        elif control[0] == "switch":
            target = load_active(ROOT / "config" / (control[1] + ".json"))
            cfg, note = switch_scene(cfg, target)
        elif control[0] == "enroll":
            _, mode, member, owner = control
            registered = _registered(cfg)
            if (registered and owner not in registered) or (
                member in registered and member != owner
            ) or (mode == "supplement" and (owner != member or member not in registered)):
                note = "需要登记成员核验，已有身份须本人重录"
            else:
                note = enroll(cfg, mode, member)
        else:
            return
