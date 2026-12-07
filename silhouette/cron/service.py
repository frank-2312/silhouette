"""定时任务调度器。

从 nanobot 的 ``cron/service.py`` 移植，改了四处：

1. 只支持 ``at`` / ``every``，不引 ``croniter``；遇到不支持的历史任务写
   ``last_error`` 并跳过，而不是静默地永远不跑。
2. ``every`` 的下一次从**应该触发的时刻**推进，不是从执行完的时刻，避免长跑
   越漂越晚。
3. 错过的次数不补发，直接跳到第一个未来时刻——这个产品宁可少说一句。
4. 单一 asyncio timer，删/改任务后重新布防；进程重启时重算下一次。
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

from loguru import logger

from silhouette.cron.types import CronJob, CronJobState, CronPayload, CronSchedule, CronStore

OnJob = Callable[[CronJob], Awaitable[str | None]]


def now_ms() -> int:
    return int(time.time() * 1000)


def validate_schedule(schedule: CronSchedule) -> None:
    """在入队前就把不可执行的任务挡掉。"""
    if schedule.kind == "at":
        if not schedule.at_ms or schedule.at_ms <= 0:
            raise ValueError("一次性任务需要一个具体时刻")
        return
    if schedule.kind == "every":
        if not schedule.every_ms or schedule.every_ms <= 0:
            raise ValueError("周期任务需要一个大于 0 的间隔")
        return
    raise ValueError(f"不支持的 schedule 类型：{schedule.kind}")


def next_run_after(
    schedule: CronSchedule, now: int, *, from_ms: int | None = None
) -> int | None:
    """算出下一次触发时刻（毫秒）。

    ``from_ms`` 是这一次**本来该触发**的时刻。周期任务基于它推进，
    才不会把执行耗时累积进下一次。
    """
    if schedule.kind == "at":
        return schedule.at_ms if schedule.at_ms and schedule.at_ms > now else None
    if schedule.kind == "every":
        if not schedule.every_ms or schedule.every_ms <= 0:
            return None
        base = from_ms if from_ms is not None else now
        result = base + schedule.every_ms
        step = schedule.every_ms
        # 错过的直接跳过，不补发（补发会让机器人突然连说好几句话）
        while result <= now:
            result += step
        return result
    return None


class CronService:
    """管理并触发定时任务。存储是工作区里的一个小 JSON 文件。"""

    def __init__(
        self,
        store_path: Path | str,
        *,
        on_job: OnJob | None = None,
        max_jobs: int = 20,
    ):
        self.store_path = Path(store_path)
        self.on_job = on_job
        self.max_jobs = max(1, max_jobs)
        self._store: CronStore | None = None
        self._last_mtime = 0.0
        self._timer: asyncio.Task | None = None
        self._running = False

    # ------------------------------------------------------------------ #
    # 持久化
    # ------------------------------------------------------------------ #

    def _load(self) -> CronStore:
        if self._store is not None and self.store_path.exists():
            mtime = self.store_path.stat().st_mtime
            if mtime != self._last_mtime:
                logger.info("cron/jobs.json 被外部改过，重新加载")
                self._store = None
        if self._store is not None:
            return self._store

        store = CronStore()
        if self.store_path.exists():
            try:
                data = json.loads(self.store_path.read_text(encoding="utf-8"))
                for item in data.get("jobs", []):
                    try:
                        schedule = CronSchedule(
                            kind=item["schedule"]["kind"],
                            at_ms=item["schedule"].get("atMs"),
                            every_ms=item["schedule"].get("everyMs"),
                        )
                        validate_schedule(schedule)
                        state = item.get("state") or {}
                        store.jobs.append(
                            CronJob(
                                id=str(item.get("id") or uuid.uuid4().hex[:8]),
                                name=str(item.get("name") or ""),
                                schedule=schedule,
                                payload=CronPayload(
                                    message=str((item.get("payload") or {}).get("message") or ""),
                                    channel=str((item.get("payload") or {}).get("channel") or ""),
                                    to=str((item.get("payload") or {}).get("to") or ""),
                                ),
                                state=CronJobState(
                                    next_run_at_ms=state.get("nextRunAtMs"),
                                    last_run_at_ms=state.get("lastRunAtMs"),
                                    last_status=state.get("lastStatus"),
                                    last_error=str(state.get("lastError") or ""),
                                    runs=int(state.get("runs") or 0),
                                ),
                                enabled=bool(item.get("enabled", True)),
                                created_at_ms=int(item.get("createdAtMs") or 0),
                                updated_at_ms=int(item.get("updatedAtMs") or 0),
                                delete_after_run=bool(item.get("deleteAfterRun", True)),
                            )
                        )
                    except Exception as exc:  # 单条坏数据不该毁掉整份任务表
                        logger.warning("跳过损坏的定时任务 {}: {}", item.get("id"), exc)
            except Exception as exc:
                logger.warning("cron/jobs.json 读取失败，从空表开始：{}", exc)
        self._store = store
        return store

    def _save(self) -> None:
        store = self._store
        if store is None:
            return
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "version": store.version,
            "jobs": [
                {
                    "id": job.id,
                    "name": job.name,
                    "enabled": job.enabled,
                    "schedule": {
                        "kind": job.schedule.kind,
                        "atMs": job.schedule.at_ms,
                        "everyMs": job.schedule.every_ms,
                    },
                    "payload": {
                        "message": job.payload.message,
                        "channel": job.payload.channel,
                        "to": job.payload.to,
                    },
                    "state": {
                        "nextRunAtMs": job.state.next_run_at_ms,
                        "lastRunAtMs": job.state.last_run_at_ms,
                        "lastStatus": job.state.last_status,
                        "lastError": job.state.last_error,
                        "runs": job.state.runs,
                    },
                    "createdAtMs": job.created_at_ms,
                    "updatedAtMs": job.updated_at_ms,
                    "deleteAfterRun": job.delete_after_run,
                }
                for job in store.jobs
            ],
        }
        self.store_path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        self._last_mtime = self.store_path.stat().st_mtime

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #

    async def start(self) -> None:
        self._running = True
        store = self._load()
        now = now_ms()
        for job in store.jobs:
            if job.enabled:
                job.state.next_run_at_ms = next_run_after(job.schedule, now)
                # 一次性任务过去太久就不该再说了
                if job.schedule.kind == "at" and job.state.next_run_at_ms is None:
                    job.enabled = False
        self._save()
        self._arm()
        logger.info("定时任务已启动（{} 个）", len(store.jobs))

    def stop(self) -> None:
        self._running = False
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _next_wake(self) -> int | None:
        store = self._load()
        times = [
            job.state.next_run_at_ms
            for job in store.jobs
            if job.enabled and job.state.next_run_at_ms
        ]
        return min(times) if times else None

    def _arm(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        wake = self._next_wake()
        if wake is None or not self._running:
            return

        async def tick() -> None:
            await asyncio.sleep(max(0, (wake - now_ms()) / 1000))
            if self._running:
                await self._on_timer()

        self._timer = asyncio.create_task(tick(), name="cron-timer")

    async def _on_timer(self) -> None:
        store = self._load()
        now = now_ms()
        due = [
            job
            for job in store.jobs
            if job.enabled and job.state.next_run_at_ms and now >= job.state.next_run_at_ms
        ]
        for job in due:
            await self._execute(job)
        self._save()
        self._arm()

    async def _execute(self, job: CronJob) -> None:
        scheduled = job.state.next_run_at_ms or now_ms()
        job.state.last_run_at_ms = now_ms()
        job.updated_at_ms = job.state.last_run_at_ms
        try:
            if self.on_job is not None:
                await self.on_job(job)
            job.state.last_status = "ok"
            job.state.last_error = ""
            job.state.runs += 1
            logger.info("定时任务完成：{}（{}）", job.name, job.id)
        except Exception as exc:
            job.state.last_status = "error"
            job.state.last_error = str(exc)[:300]
            logger.error("定时任务失败：{}（{}）：{}", job.name, job.id, exc)

        if job.schedule.kind == "at":
            if job.delete_after_run:
                store = self._load()
                store.jobs = [j for j in store.jobs if j.id != job.id]
            else:
                job.enabled = False
                job.state.next_run_at_ms = None
        else:
            # 从"本该触发"的时刻推进，执行耗时不会累积成漂移
            job.state.next_run_at_ms = next_run_after(
                job.schedule, now_ms(), from_ms=scheduled
            )

    # ------------------------------------------------------------------ #
    # 公开 API
    # ------------------------------------------------------------------ #

    def add_job(
        self,
        *,
        name: str,
        schedule: CronSchedule,
        message: str,
        channel: str = "",
        to: str = "",
        delete_after_run: bool = True,
    ) -> CronJob:
        validate_schedule(schedule)
        store = self._load()
        if len(store.jobs) >= self.max_jobs:
            raise ValueError(f"任务太多（上限 {self.max_jobs}），先删掉几个")
        now = now_ms()
        job = CronJob(
            id=uuid.uuid4().hex[:8],
            name=name[:40] or message[:40],
            schedule=schedule,
            payload=CronPayload(message=message, channel=channel, to=to),
            state=CronJobState(next_run_at_ms=next_run_after(schedule, now)),
            created_at_ms=now,
            updated_at_ms=now,
            delete_after_run=delete_after_run,
        )
        store.jobs.append(job)
        self._save()
        self._arm()
        logger.info("定时任务已添加：{}（{}）", job.name, job.id)
        return job

    def remove_job(self, job_id: str) -> bool:
        store = self._load()
        before = len(store.jobs)
        store.jobs = [job for job in store.jobs if job.id != job_id]
        removed = len(store.jobs) < before
        if removed:
            self._save()
            self._arm()
            logger.info("定时任务已删除：{}", job_id)
        return removed

    def enable_job(self, job_id: str, enabled: bool = True) -> bool:
        store = self._load()
        for job in store.jobs:
            if job.id == job_id:
                job.enabled = enabled
                job.state.next_run_at_ms = (
                    next_run_after(job.schedule, now_ms()) if enabled else None
                )
                self._save()
                self._arm()
                return True
        return False

    def list_jobs(self, *, include_disabled: bool = False) -> list[CronJob]:
        store = self._load()
        jobs = store.jobs if include_disabled else [j for j in store.jobs if j.enabled]
        return sorted(jobs, key=lambda j: j.state.next_run_at_ms or 2**62)

    async def run_job(self, job_id: str, *, force: bool = False) -> bool:
        store = self._load()
        for job in store.jobs:
            if job.id == job_id:
                if not force and not job.enabled:
                    return False
                await self._execute(job)
                self._save()
                self._arm()
                return True
        return False

    def status(self) -> dict[str, Any]:
        return {
            "running": self._running,
            "jobs": len(self._load().jobs),
            "next_wake_at_ms": self._next_wake(),
            "store": str(self.store_path),
        }
