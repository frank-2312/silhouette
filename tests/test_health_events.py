from __future__ import annotations

from datetime import datetime

from silhouette.health.events import Snapshot, detect_events
from silhouette.utils import TZ_CN


def ts(hour: int, minute: int = 0, day: int = 21) -> int:
    return int(datetime(2026, 11, day, hour, minute, tzinfo=TZ_CN).timestamp())


def test_first_run_never_reports():
    curr = Snapshot(steps=500, goal=8000, steps_ts=ts(9))
    assert detect_events(None, curr, datetime(2026, 11, 21, 9, tzinfo=TZ_CN)) == []


def test_woke_up_requires_gap_and_morning():
    prev = Snapshot(steps=10, goal=8000, steps_ts=ts(2))
    curr = Snapshot(steps=320, goal=8000, steps_ts=ts(7, 30))
    events = detect_events(
        prev, curr, datetime(2026, 11, 21, 8, tzinfo=TZ_CN), steps_gap_seconds=5.5 * 3600
    )
    assert [event.kind for event in events] == ["woke_up"]
    assert events[0].priority == "high"

    # 下午动起来不算「醒来」
    late = Snapshot(steps=320, goal=8000, steps_ts=ts(15))
    assert (
        detect_events(
            prev, late, datetime(2026, 11, 21, 15, tzinfo=TZ_CN), steps_gap_seconds=5.5 * 3600
        )
        == []
    )

    # 间隔不够也不行
    assert (
        detect_events(
            prev, curr, datetime(2026, 11, 21, 8, tzinfo=TZ_CN), steps_gap_seconds=2 * 3600
        )
        == []
    )


def test_still_awake_only_for_fresh_night_samples():
    prev = Snapshot(steps=100, hr_ts=ts(0, 30))
    curr = Snapshot(steps=100, hr_ts=ts(2, 10), hr_bpm=78)
    events = detect_events(prev, curr, datetime(2026, 11, 21, 3, tzinfo=TZ_CN))
    assert [event.kind for event in events] == ["still_awake"]

    # 白天的采样不算
    day = Snapshot(steps=100, hr_ts=ts(14), hr_bpm=78)
    assert detect_events(prev, day, datetime(2026, 11, 21, 14, 10, tzinfo=TZ_CN)) == []

    # 数据太旧（超过两小时）不算
    assert detect_events(prev, curr, datetime(2026, 11, 21, 5, tzinfo=TZ_CN)) == []


def test_goal_reached_requires_crossing():
    prev = Snapshot(steps=7000, goal=8000, steps_ts=ts(18))
    curr = Snapshot(steps=8100, goal=8000, steps_ts=ts(20))
    events = detect_events(prev, curr, datetime(2026, 11, 21, 20, 30, tzinfo=TZ_CN))
    assert [event.kind for event in events] == ["goal_reached"]

    already = Snapshot(steps=9000, goal=8000, steps_ts=ts(21))
    assert detect_events(curr, already, datetime(2026, 11, 21, 21, tzinfo=TZ_CN)) == []


def test_snapshot_roundtrip():
    snapshot = Snapshot(steps=123, goal=8000, steps_ts=1, hr_bpm=70, hr_ts=2)
    assert Snapshot.from_dict(snapshot.to_dict()) == snapshot
    assert Snapshot.from_dict(None) is None
