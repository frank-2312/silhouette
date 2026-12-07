"""手环事件检测——纯函数，无网络、无模型。

宁可少报不要误报：每一条误报都会变成一条用户不想收的消息。所以：
* ``prev`` 为空（第一次运行）时一律不产生事件
* ``woke_up`` 要求步数跨过 50→200，且落在 5:00–11:00，且距上一条步数记录 ≥5h
* ``still_awake`` 只在 00:00–05:00 且数据是 2 小时内新的才算
* ``goal_reached`` 必须真的跨过目标线，不是「已经超过」
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from silhouette.utils import TZ_CN

HIGH = "high"
NORMAL = "normal"
LOW = "low"


@dataclass
class Snapshot:
    """一次同步后的「当前状态」，只留检测需要的字段。"""

    steps: int | None = None
    goal: int | None = None
    steps_ts: int | None = None
    hr_bpm: int | None = None
    hr_ts: int | None = None

    @classmethod
    def from_latest(cls, latest: dict[str, tuple[int, dict[str, Any]]]) -> "Snapshot":
        snapshot = cls()
        steps = latest.get("steps")
        if steps:
            ts, payload = steps
            snapshot.steps_ts = int(ts)
            snapshot.steps = int(payload.get("steps") or 0)
            goal = payload.get("goal")
            snapshot.goal = int(goal) if goal else None
        heart = latest.get("heart_rate")
        if heart:
            ts, payload = heart
            snapshot.hr_ts = int(ts)
            bpm = payload.get("bpm") or payload.get("avg_rhr") or payload.get("avg_hr")
            snapshot.hr_bpm = int(bpm) if bpm else None
        return snapshot

    def to_dict(self) -> dict[str, Any]:
        return {
            "steps": self.steps,
            "goal": self.goal,
            "steps_ts": self.steps_ts,
            "hr_bpm": self.hr_bpm,
            "hr_ts": self.hr_ts,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "Snapshot | None":
        if not data:
            return None
        return cls(
            steps=data.get("steps"),
            goal=data.get("goal"),
            steps_ts=data.get("steps_ts"),
            hr_bpm=data.get("hr_bpm"),
            hr_ts=data.get("hr_ts"),
        )


@dataclass
class HealthEvent:
    kind: str
    priority: str
    data_at: int
    payload: dict[str, Any] = field(default_factory=dict)


def _hour(ts: int) -> int:
    return datetime.fromtimestamp(ts, tz=TZ_CN).hour


def detect_events(
    prev: Snapshot | None,
    curr: Snapshot,
    now: datetime,
    *,
    steps_gap_seconds: float | None = None,
) -> list[HealthEvent]:
    if prev is None:
        return []

    events: list[HealthEvent] = []
    now_ts = int(now.timestamp())

    # 醒来：夜里几乎没动，忽然有两百步，而且中间隔了五个小时以上
    if (
        curr.steps is not None
        and prev.steps is not None
        and prev.steps < 50
        and curr.steps >= 200
        and curr.steps_ts
        and 5 <= _hour(curr.steps_ts) <= 11
    ):
        gap = steps_gap_seconds
        if gap is None:
            gap = float((curr.steps_ts or 0) - (prev.steps_ts or 0))
        if gap >= 5 * 3600:
            events.append(
                HealthEvent(
                    kind="woke_up",
                    priority=HIGH,
                    data_at=curr.steps_ts,
                    payload={"steps": curr.steps},
                )
            )

    # 还没睡：凌晨还在有心率采样，而且这条数据是新的
    if curr.hr_ts and now_ts - curr.hr_ts <= 2 * 3600 and 0 <= _hour(curr.hr_ts) < 5:
        newer = prev.hr_ts is None or curr.hr_ts > prev.hr_ts
        if newer:
            events.append(
                HealthEvent(
                    kind="still_awake",
                    priority=NORMAL,
                    data_at=curr.hr_ts,
                    payload={"bpm": curr.hr_bpm},
                )
            )

    # 达标：跨过那条线才算
    if (
        curr.goal
        and curr.goal > 0
        and curr.steps is not None
        and prev.steps is not None
        and prev.steps < curr.goal <= curr.steps
        and curr.steps_ts
    ):
        events.append(
            HealthEvent(
                kind="goal_reached",
                priority=LOW,
                data_at=curr.steps_ts,
                payload={"steps": curr.steps, "goal": curr.goal},
            )
        )

    return events
