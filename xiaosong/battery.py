"""松果 CAM 的只读电池信息与离线提醒。次数按设备计算，家庭和办公室共用。"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

log = logging.getLogger("xiaosong")
INTERVAL = 10
STABLE = 3


@dataclass(frozen=True)
class Reading:
    percent: int
    status: str
    usb: bool

    @property
    def level(self):
        if self.status not in ("Discharging", "Not charging"):
            return 0
        return 2 if self.percent <= 10 else 1 if self.percent <= 20 else 0


def _read(path):
    try:
        return path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return ""


def read_battery(root=Path("/sys/class")) -> Reading | None:
    """USB 数据连接只能说明插着线，不能据此推断电池正在充电。"""
    battery = root / "power_supply/cw2015-battery"
    if _read(battery / "present") != "1":
        return None
    try:
        percent = int(_read(battery / "capacity"))
        voltage = int(_read(battery / "voltage_now"))
    except ValueError:
        return None
    if not 0 <= percent <= 100 or not 2_000_000 <= voltage <= 5_000_000:
        return None
    status = _read(battery / "status")
    if status not in ("Discharging", "Not charging", "Charging", "Full"):
        return None
    flags = _read(root / "extcon/extcon0/state").splitlines()
    udc = _read(root / "udc/8000000.dwc3/state")
    usb = "USB=1" in flags or udc in (
        "attached",
        "powered",
        "default",
        "addressed",
        "configured",
        "suspended",
    )
    if not usb and "USB=0" not in flags:
        # 只看到设备控制器离线，仍可能在使用没有数据线的电源。
        return None
    return Reading(percent, status, usb)


class BatteryMonitor:
    """连续采样才提醒。仅在完整播出或恢复后保存档位，不保存读数历史。"""

    def __init__(self, data_dir, reader=read_battery):
        self.reader = reader
        self.path = Path(data_dir) / "battery.level"
        saved = _read(self.path)
        self.announced = int(saved) if saved in ("1", "2") else 0
        self.next_poll = self.next_check = self.retry = self.last_drop = 0
        self.latest = None
        self.stable = self.recovered = self.drops = 0

    def _save(self, level):
        if level == self.announced:
            return
        self.announced = level
        try:
            with TemporaryDirectory(dir=self.path.parent) as temp:
                draft = Path(temp) / self.path.name
                with draft.open("wb") as f:
                    f.write(str(level).encode("ascii"))
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(draft, self.path)
        except OSError:
            log.warning("无法保存电量提醒档位，本次运行仍会去重")

    def _sample(self, now):
        previous, current = self.latest, self.reader()
        self.latest = current
        self.next_poll = now + INTERVAL
        if not current:
            self.stable = self.recovered = self.drops = 0
            return
        self.recovered = self.recovered + 1 if current.percent > 25 else 0
        if self.recovered >= STABLE:
            self._save(0)
        if not current.level:
            self.stable = self.drops = 0
            return
        same_source = previous and previous.level and current.usb == previous.usb
        if not same_source or current.level != previous.level:
            self.stable = 0
            self.retry = 0
        self.stable += 1
        # 插线时同一低电区间内须有两次独立下降。单次跳变、回弹或长期持平不算。
        if not same_source or current.percent > previous.percent or now - self.last_drop > 600:
            self.drops = 0
        if same_source and current.usb and current.percent < previous.percent:
            self.drops += 1
            self.last_drop = now

    def poll(self, now, *, playing=False):
        if now >= self.next_poll or now < self.next_poll - INTERVAL:
            if abs(now - self.next_poll) > 2 * INTERVAL:
                self.latest = None
                self.recovered = 0
            self._sample(now)
        elif playing and now >= self.next_check:
            self._verify(now)

    def _verify(self, now):
        # 额外检查只会撤销提醒，不计入稳定次数或 USB 下降次数。
        self.next_check = now + 1
        current = self.reader()
        if (
            not current
            or not self.latest
            or (current.level, current.usb) != self.alert
            or (current.usb and current.percent > self.latest.percent)
        ):
            if (
                not current
                or not current.level
                or not self.latest
                or current.usb != self.latest.usb
            ):
                self.latest = None
                self.drops = 0
            self.stable = 0
            self.next_poll = now
            return None
        return current

    @property
    def alert(self):
        r = self.latest
        if self.stable < STABLE or not r or not r.level or (r.usb and self.drops < 2):
            return None
        return r.level, r.usb

    @property
    def hint(self):
        if self.alert:
            action = "请检查供电" if self.latest.usb else "请给小松充电"
            return f"电量 {self.latest.percent}% · {action}"
        return ""

    def ready(self, now):
        return bool(self.alert and self.alert[0] > self.announced and now >= self.retry)

    def prepare(self, now):
        """轮到播报时再核实一次，不能把等待期间已接上电源的提示读出来。"""
        if not self.ready(now):
            return None
        current = self._verify(now)
        if not current:
            return None
        if current.usb:
            text = f"电量还在下降，只剩{current.percent}%了，请检查一下供电哦。"
        elif current.level == 2:
            text = f"小松只剩{current.percent}%的电了，请尽快帮我充电吧。"
        else:
            text = f"小松还有{current.percent}%的电，方便时帮我充个电吧。"
        return dict(battery=self.alert, text=text, category="电量提醒", local_only=True)

    def finish(self, alert, done, now):
        if alert != self.alert:
            return
        if done:
            self._save(max(self.announced, alert[0]))
        else:
            self.retry = now + 60
