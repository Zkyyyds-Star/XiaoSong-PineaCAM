"""小松空闲时按场景当地时间清理。只在主线程使用现有数据库连接。"""

import logging
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic

from .retention import cleanup

log = logging.getLogger("xiaosong")
_SYNC = Path("/run/systemd/timesync/synchronized")
_LIMIT = 64


class DailyCleanup:
    """每天 03:00 后做一轮，重启后补扫最近一轮。重复执行不会重复删除。"""

    def __init__(self, core):
        self.core = core
        self._next = 0
        self._done = None
        self._offset = None
        self._require_sync_after = 0

    def poll(self, now):
        """主循环只在空闲时调用。每次最多一个短事务，等待时间使用单调时钟。"""
        tick = monotonic()
        if tick < self._next:
            return
        self._next = tick + 5
        if type(now) not in (int, float) or not 0 <= now <= 253402214399:
            return

        # 屏蔽冷启动和时钟突跳。跳变后即便旧校时文件还在，也要等新的校时。
        offset = now - tick
        previous, self._offset = self._offset, offset
        if previous is None:
            return
        if abs(offset - previous) > 2:
            self._require_sync_after = now
            return

        try:
            core = self.core
            local = datetime.fromtimestamp(now, core.tz)
            slot = local.date() - timedelta(days=int(local.hour < 3))
            if self._done is not None and slot <= self._done:
                return
            # /run 每次开机重新创建。Linux 的单调时钟从开机起算，拒绝早于
            # 本次启动或来自未来的标记，避免无网络开机时按错误日期清库。
            self._next = tick + 60
            try:
                stamp = _SYNC.stat().st_mtime
            except OSError:
                return
            if not max(offset, self._require_sync_after) - 2 <= stamp <= now + 2:
                return
            counts = cleanup(core.db, core.scene, now, core.tz, limit=_LIMIT)
            log.info(
                "本地清理 提醒 %d 留言 %d 个人备忘 %d",
                counts["reminders"], counts["messages"], counts["personal_notes"],
            )
            if sum(counts.values()) < _LIMIT:
                self._done = slot
            self._next = tick + 5
        except Exception:
            # 后台维护失败不能打断唤醒或播报，日志不包含数据库异常原文。
            self._next = tick + 60
            log.warning("本地清理未完成，一分钟后空闲时重试")
