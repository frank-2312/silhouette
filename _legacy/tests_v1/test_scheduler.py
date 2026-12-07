from __future__ import annotations

import random
from datetime import datetime, timedelta

import pytest

from silhouette.config.schema import ProactiveConfig, ProactiveScene, TimeWindow
from silhouette.scheduler.service import ProactiveScheduler


class FakeProactiveAgent:
    enabled = True

    def __init__(self, text: str = "还不睡？明天不是有早课"):
        self.text = text
        self.calls: list[str] = []

    async def compose(self, scene, now):
        self.calls.append(scene.id)
        return self.text


class FakeOrchestrator:
    def __init__(self, text: str = "还不睡？明天不是有早课"):
        self.agents = {"proactive": FakeProactiveAgent(text)}
        self.pushed: list[tuple[str, str]] = []

    async def push_proactive(self, scene, text) -> bool:
        self.pushed.append((scene.id, text))
        return True


def scene(**overrides) -> ProactiveScene:
    data = {
        "id": "evening",
        "name": "晚间查岗",
        "window": {"start": "22:00", "end": "23:00"},
        "probability": 1.0,
        "cooldown_hours": 20,
        "min_gap_hours": 0,
        "quiet_after_chat_minutes": 30,
    }
    data.update(overrides)
    return ProactiveScene.model_validate(data)


def build(memory, clock, scenes, max_per_day: int = 2, active: bool = True):
    # 真实环境里 last_activity 由用户说话写入。没有它就等于"没人在"，
    # 调度器连骰子都不该掷，更不该去问模型。
    if active and memory.last_activity() is None:
        memory.note_activity("onebot", "private:1", clock.now() - timedelta(hours=3))
    orchestrator = FakeOrchestrator()
    config = ProactiveConfig.model_validate(
        {"enabled": True, "max_per_day": max_per_day, "tick_seconds": 60,
         "scenes": [s.model_dump(by_alias=True) for s in scenes]}
    )
    scheduler = ProactiveScheduler(
        config, orchestrator, memory, clock=clock, rng=random.Random(7)
    )
    return scheduler, orchestrator


@pytest.mark.asyncio
async def test_decides_first_then_fires_at_random_time(memory, clock):
    scheduler, orchestrator = build(memory, clock, [scene()])
    clock.set(datetime(2026, 11, 13, 22, 10))

    assert await scheduler.tick() == []  # 第一轮只掷骰
    state = memory.proactive_state("evening", clock.today())
    assert state is not None and state["decided"] == 1
    fire_at = datetime.fromisoformat(state["fire_at"])

    clock.set(fire_at + timedelta(seconds=1))
    assert await scheduler.tick() == ["evening"]
    assert orchestrator.pushed and orchestrator.pushed[0][1].startswith("还不睡")
    assert memory.proactive_sent_on(clock.today()) == 1


@pytest.mark.asyncio
async def test_zero_probability_never_fires(memory, clock):
    scheduler, orchestrator = build(memory, clock, [scene(probability=0.0)])

    for minute in range(0, 50, 5):
        clock.set(datetime(2026, 11, 13, 22, minute))
        assert await scheduler.tick() == []

    assert orchestrator.pushed == []
    assert memory.proactive_state("evening", clock.today())["decided"] == 0


@pytest.mark.asyncio
async def test_quiet_window_after_chat_blocks(memory, clock):
    scheduler, orchestrator = build(memory, clock, [scene()])
    clock.set(datetime(2026, 11, 13, 22, 10))
    await scheduler.tick()
    fire_at = datetime.fromisoformat(
        memory.proactive_state("evening", clock.today())["fire_at"]
    )

    memory.note_activity("onebot", "private:1", fire_at - timedelta(minutes=10))
    clock.set(fire_at + timedelta(seconds=1))

    assert await scheduler.tick() == []
    assert orchestrator.pushed == []


@pytest.mark.asyncio
async def test_outside_window_does_nothing(memory, clock):
    scheduler, orchestrator = build(memory, clock, [scene()])
    clock.set(datetime(2026, 11, 13, 15, 0))

    assert await scheduler.tick() == []
    assert memory.proactive_state("evening", clock.today()) is None
    assert orchestrator.pushed == []


@pytest.mark.asyncio
async def test_scene_cooldown_blocks_second_send(memory, clock):
    scheduler, orchestrator = build(memory, clock, [scene(cooldown_hours=20)])
    clock.set(datetime(2026, 11, 13, 22, 10))

    await scheduler.tick()
    fire_at = datetime.fromisoformat(
        memory.proactive_state("evening", clock.today())["fire_at"]
    )
    clock.set(fire_at + timedelta(seconds=1))
    assert await scheduler.tick() == ["evening"]

    # 第二天同一场景，但距上次不到 20 小时
    next_day = fire_at + timedelta(hours=10)
    clock.set(next_day)
    await scheduler.tick()  # 掷骰
    state = memory.proactive_state("evening", next_day.date())
    if state and state["decided"]:
        clock.set(datetime.fromisoformat(state["fire_at"]) + timedelta(seconds=1))
        assert await scheduler.tick() == []


@pytest.mark.asyncio
async def test_daily_cap(memory, clock):
    memory.mark_proactive_fired("other", clock.today())
    scheduler, orchestrator = build(memory, clock, [scene()], max_per_day=1)
    clock.set(datetime(2026, 11, 13, 22, 10))

    await scheduler.tick()
    fire_at = datetime.fromisoformat(
        memory.proactive_state("evening", clock.today())["fire_at"]
    )
    clock.set(fire_at + timedelta(seconds=1))

    assert await scheduler.tick() == []
    assert orchestrator.pushed == []


@pytest.mark.asyncio
async def test_long_absence_requires_gap(memory, clock):
    long_scene = scene(
        id="long_absence",
        window={"start": "10:00", "end": "22:00"},
        min_absence_days=2,
        quiet_after_chat_minutes=0,
    )
    scheduler, orchestrator = build(memory, clock, [long_scene])
    clock.set(datetime(2026, 11, 13, 12, 0))
    memory.note_activity("onebot", "private:1", datetime(2026, 11, 13, 9, 0))

    await scheduler.tick()
    state = memory.proactive_state("long_absence", clock.today())
    clock.set(datetime.fromisoformat(state["fire_at"]) + timedelta(seconds=1))

    assert await scheduler.tick() == []

    memory.note_activity("onebot", "private:1", datetime(2026, 11, 10, 9, 0))
    assert await scheduler.tick() == ["long_absence"]


def test_time_window_wraps_midnight():
    window = TimeWindow(start="23:00", end="01:00")
    assert window.contains(datetime(2026, 11, 13, 23, 30).time())
    assert window.contains(datetime(2026, 11, 14, 0, 30).time())
    assert not window.contains(datetime(2026, 11, 13, 22, 59).time())


def test_scene_day_filter():
    weekend = scene(days=["sat", "sun"])
    assert weekend.allows_day(5) is True
    assert weekend.allows_day(0) is False


@pytest.mark.asyncio
async def test_no_active_session_never_calls_the_model(memory, clock):
    """没有会话时不该 compose——否则 push 失败、下个 tick 再来，白烧模型调用。"""
    scheduler, orchestrator = build(memory, clock, [scene()], active=False)

    for minute in range(0, 40, 5):
        clock.set(datetime(2026, 11, 13, 22, minute))
        assert await scheduler.tick() == []

    assert orchestrator.agents["proactive"].calls == []
    assert memory.proactive_state("evening", clock.today()) is None

