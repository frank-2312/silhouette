"""「那你说的是什么时候来着」——用户明确给了时间才用的工具。

默认关闭（``tools.enableCronTool``）。开放给模型时也只做一件事：把他亲口说的
时间记下来，到点再说一次。不允许它自己挑时间关心人——那是 ``ProactiveService``
的活，两条主动源会打乱配额，也会让它显得像闹钟。
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Any, Iterator

from silhouette.agent.tools.base import Tool
from silhouette.cron.service import CronService, now_ms
from silhouette.cron.types import CronSchedule
from silhouette.utils import TZ_CN


def _describe_when(job: Any, now: int) -> str:
    target = job.state.next_run_at_ms
    if target is None:
        return "已停"
    minutes = max(0, round((target - now) / 60_000))
    if minutes < 60:
        return f"{minutes} 分钟后"
    return f"{round(minutes / 60, 1)} 小时后"


class CronTool(Tool):
    name = "cron"
    description = (
        "只在他说出一个明确时间时才用：记一件到点再说的话。"
        "比如他说「半小时后提醒我」「明早九点问我一句」。"
        "不要自己给自己排时间，也不要因为他睡眠不好就定提醒——那会像闹钟。"
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["add", "list", "remove"],
                "description": "add 记一件 / list 看已记的 / remove 取消",
            },
            "message": {"type": "string", "description": "到点要说的话，短一点"},
            "in_minutes": {
                "type": "integer",
                "description": "多少分钟后；只有他说了「N 分钟后」才填",
            },
            "at": {
                "type": "string",
                "description": "ISO 时刻，如 2026-11-26T09:00；只有他给了具体时刻才填",
            },
            "job_id": {"type": "string", "description": "remove 用的编号"},
        },
        "required": ["action"],
    }

    def __init__(self, service: CronService):
        self.service = service
        self._channel = ""
        self._chat_id = ""
        self._in_job: ContextVar[bool] = ContextVar("sil_cron_in_job", default=False)

    def set_context(self, channel: str, chat_id: str) -> None:
        self._channel = channel
        self._chat_id = chat_id

    @contextmanager
    def in_job(self) -> Iterator[None]:
        """任务执行期间不能再建任务，否则会自我繁殖。"""
        token = self._in_job.set(True)
        try:
            yield
        finally:
            self._in_job.reset(token)

    # ------------------------------------------------------------------ #

    @staticmethod
    def _parse_at(value: str) -> int:
        try:
            moment = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("时刻格式不对，用 2026-11-26T09:00 这种") from exc
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=TZ_CN)
        return int(moment.timestamp() * 1000)

    def _schedule(self, in_minutes: int | None, at: str) -> tuple[CronSchedule | None, str]:
        """「N 分钟后」是一次性的，不是每 N 分钟重复。"""
        if at:
            try:
                return CronSchedule(kind="at", at_ms=self._parse_at(at)), ""
            except ValueError as exc:
                return None, f"（{exc}）"
        if in_minutes is None or in_minutes <= 0:
            return None, "（他没说什么时候，别自己定）"
        return CronSchedule(kind="at", at_ms=now_ms() + int(in_minutes) * 60_000), ""

    async def execute(
        self,
        action: str = "",
        message: str = "",
        in_minutes: int | None = None,
        at: str = "",
        job_id: str = "",
        **kwargs: Any,
    ) -> str:
        if action == "list":
            jobs = self.service.list_jobs()
            if not jobs:
                return "（没记着要等的事）"
            now = now_ms()
            return "\n".join(
                f"- {job.id}：{job.payload.message}（{_describe_when(job, now)}）"
                for job in jobs
            )

        if action == "remove":
            if not job_id:
                return "（要说清楚取消哪个）"
            return "（取消了）" if self.service.remove_job(job_id) else "（没找到这个）"

        if action != "add":
            return f"（不认识的 action：{action}）"

        if self._in_job.get():
            return "（等话的时候别再定新的）"
        if not message.strip():
            return "（得说清楚到点要说什么）"
        if not self._channel or not self._chat_id:
            return "（不知道该发去哪）"

        schedule, error = self._schedule(in_minutes, at)
        if schedule is None:
            return error

        try:
            job = self.service.add_job(
                name=message[:40],
                schedule=schedule,
                message=message.strip(),
                channel=self._channel,
                to=self._chat_id,
                delete_after_run=True,
            )
        except ValueError as exc:
            return f"（没记成：{exc}）"
        return f"（记下了：{message.strip()[:20]}，{_describe_when(job, now_ms())}）"
