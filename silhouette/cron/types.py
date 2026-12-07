"""定时任务的数据结构。

刻意只支持两种 schedule：

* ``at``    —— 一次性，某个具体时刻
* ``every`` —— 每隔 N 分钟

不支持 cron 表达式，因此不需要 ``croniter`` 依赖。这个产品的定时任务来自
"他明确说了个时间"，不是给模型排班用的；五字段表达式带来的复杂度不划算。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal


@dataclass
class CronSchedule:
    kind: Literal["at", "every"]
    at_ms: int | None = None  # 一次性任务的触发时刻（毫秒）
    every_ms: int | None = None  # 周期任务的间隔（毫秒）


@dataclass
class CronPayload:
    message: str = ""  # 触发时交给Agent的原话
    channel: str = ""  # 投递渠道，空=运行时挑最近活跃的会话
    to: str = ""  # 该渠道下的 chat_id


@dataclass
class CronJobState:
    next_run_at_ms: int | None = None
    last_run_at_ms: int | None = None
    last_status: Literal["ok", "error"] | None = None
    last_error: str = ""
    runs: int = 0


@dataclass
class CronJob:
    id: str
    name: str
    schedule: CronSchedule
    payload: CronPayload = field(default_factory=CronPayload)
    state: CronJobState = field(default_factory=CronJobState)
    enabled: bool = True
    created_at_ms: int = 0
    updated_at_ms: int = 0
    delete_after_run: bool = True


@dataclass
class CronStore:
    version: int = 1
    jobs: list[CronJob] = field(default_factory=list)
