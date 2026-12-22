"""轮询。

白天 30 分钟一次，夜里（0–6 点）2 小时一次——夜里数据不变，多拉只增加风控
风险。一轮的顺序是固定的：

    sync → 取指纹 → 变了才 detect → 入队

指纹不变就完全不做检测、不碰模型。token 过期只告警一次，写
``meta.needs_relogin=1``，不要每半小时刷一遍日志。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import TYPE_CHECKING

from loguru import logger

from silhouette.config.schema import Config
from silhouette.health.events import HealthEvent, Snapshot, detect_events
from silhouette.health.store import HealthStore
from silhouette.health.sync import HealthAuthError, HealthSync
from silhouette.utils import TZ_CN, now_cn

if TYPE_CHECKING:
    from silhouette.health.doctor import DoctorReportService

ReportFn = Callable[[str, str], Awaitable[bool | None]]


class HealthService:
    def __init__(
        self,
        config: Config,
        store: HealthStore,
        sync: HealthSync | None = None,
        *,
        doctor: "DoctorReportService | None" = None,
        on_report: ReportFn | None = None,
        now_fn=now_cn,
    ):
        self.config = config
        self.store = store
        self.sync = sync or HealthSync(config, store)
        self.doctor = doctor
        self.on_report = on_report
        self.now_fn = now_fn
        self._running = False
        self._stop = asyncio.Event()
        self._auth_warned = False

    # ------------------------------------------------------------------ #

    def interval_seconds(self, moment: datetime | None = None) -> int:
        hour = (moment or self.now_fn()).hour
        minutes = (
            self.config.health.night_interval_minutes
            if 0 <= hour < 6
            else self.config.health.day_interval_minutes
        )
        return max(300, int(minutes) * 60)

    async def tick(self, moment: datetime | None = None) -> list[HealthEvent]:
        """同步 + 检测。返回本轮新入队的事件。"""
        now = moment or self.now_fn()
        before = self.store.fingerprint()
        try:
            await self.sync.sync_once()
            self._auth_warned = False
        except HealthAuthError as exc:
            if not self._auth_warned:
                logger.error("手环数据面需要处理：{}", exc)
                self._auth_warned = True
            else:
                logger.debug("手环数据面仍不可用：{}", exc)
            return []
        except Exception:
            logger.exception("同步时未预期异常（下一轮继续）")
            return []

        after = self.store.fingerprint()
        if before == after and before:
            logger.debug("指纹未变（{}），跳过检测", after)
            return []

        curr = Snapshot.from_latest(self.store.all_latest())
        prev = Snapshot.from_dict(self._load_meta_json("prev_snapshot"))
        steps_gap = self._steps_gap_seconds()
        events = detect_events(prev, curr, now, steps_gap_seconds=steps_gap)
        uid = int(self.store.meta("uid", "0") or 0) or self.config.health.relative_uid or 1
        for event in events:
            inserted = self.store.enqueue_event(
                uid=uid,
                kind=event.kind,
                priority=event.priority,
                occurred_at=int(now.timestamp()),
                data_at=event.data_at,
                payload=event.payload,
            )
            if inserted:
                logger.info("事件入队：{}（{}）", event.kind, event.priority)
        # 整轮都没数据时保留旧快照，否则下一轮会把「第一次运行」当成基线
        if curr.steps is not None or curr.hr_ts is not None:
            self.store.set_meta(
                "prev_snapshot", json.dumps(curr.to_dict(), ensure_ascii=False)
            )
        self.store.set_meta("prev_fingerprint", after)
        return events

    def _load_meta_json(self, key: str) -> dict | None:
        raw = self.store.meta(key)
        if not raw:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return None

    def _steps_gap_seconds(self) -> float | None:
        rows = self.store.samples("steps", limit=2)
        if len(rows) < 2:
            return None
        newest = int(rows[0].get("time") or 0)
        older = int(rows[1].get("time") or 0)
        return float(newest - older) if newest and older else None

    # ------------------------------------------------------------------ #

    async def maybe_report(self, moment: datetime | None = None) -> bool:
        """到点且今天还没发过，就生成并投递每日医生报告。"""
        report_cfg = self.config.health.report
        if not report_cfg.enabled or self.doctor is None or self.on_report is None:
            return False
        now = moment or self.now_fn()
        local = now.astimezone(TZ_CN)
        day = local.strftime("%Y-%m-%d")
        if self.store.meta("doctor_report_day", "") == day:
            return False
        if local.time() < report_cfg.report_time:
            return False
        text = await self.doctor.generate(now)
        if not text:
            return False
        sent = await self.on_report(text, day)
        if sent is False:
            return False
        self.store.set_meta("doctor_report_day", day)
        self.store.set_meta("doctor_report_at", str(int(now.timestamp())))
        logger.info(
            "每日医生报告已排队（{}）：{}",
            day,
            text[:40].replace("\n", " "),
        )
        return True

    async def run(self) -> None:
        if not self.config.health.enabled:
            logger.info("手环数据面未启用")
            return
        self._running = True
        logger.info(
            "手环数据面已启动（白天 {} 分钟 / 夜间 {} 分钟）",
            self.config.health.day_interval_minutes,
            self.config.health.night_interval_minutes,
        )
        while not self._stop.is_set():
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("手环轮询出错")
            try:
                await self.maybe_report()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("每日医生报告出错（下一轮再试）")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_seconds())
            except asyncio.TimeoutError:
                continue
        self._running = False

    def stop(self) -> None:
        self._stop.set()
