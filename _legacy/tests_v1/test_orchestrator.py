from __future__ import annotations

import pytest

from silhouette.agents.chat import ChatAgent
from silhouette.agents.habit import HabitAgent
from silhouette.agents.memory import MemoryAgent
from silhouette.agents.schedule import ScheduleAgent
from silhouette.bus.events import InboundMessage
from silhouette.bus.queue import MessageBus
from silhouette.orchestrator.core import Orchestrator
from silhouette.orchestrator.router import Router
from tests.fakes import FakeLLM


def build(memory, profile, clock, sessions, reply: str = "可以啊，15个挺猛"):
    llm = FakeLLM(replies=[reply])
    agents = {
        "chat": ChatAgent(llm=llm, memory=memory, profile=profile, clock=clock),
        "habit": HabitAgent(llm=llm, memory=memory, profile=profile, clock=clock),
        "schedule": ScheduleAgent(llm=llm, memory=memory, profile=profile, clock=clock),
        "memory": MemoryAgent(llm=FakeLLM(), memory=memory, profile=profile, clock=clock),
    }
    bus = MessageBus()
    orchestrator = Orchestrator(
        bus=bus,
        agents=agents,
        memory=memory,
        sessions=sessions,
        profile=profile,
        router=Router(profile),
        clock=clock,
    )
    return orchestrator, bus, memory


def inbound(text: str) -> InboundMessage:
    return InboundMessage(channel="cli", sender_id="u1", chat_id="direct", content=text)


@pytest.mark.asyncio
async def test_observers_run_before_reply(memory, profile, clock, sessions):
    habit_id = memory.ensure_habit("引体向上", unit="个", target=20, aliases=["引体"])
    orchestrator, _, _ = build(memory, profile, clock, sessions)

    response = await orchestrator.handle(inbound("今天引体做了15个"))
    await orchestrator.drain()

    assert response is not None
    assert response.content == "可以啊，15个挺猛"
    assert response.metadata["agent"] == "chat"
    # ChatAgent 不知道打卡逻辑，但 HabitAgent 已经写库了
    assert memory.habit_amount(habit_id, clock.today()) == 15


@pytest.mark.asyncio
async def test_session_is_persisted(memory, profile, clock, sessions):
    orchestrator, _, _ = build(memory, profile, clock, sessions)

    await orchestrator.handle(inbound("在干嘛"))
    await orchestrator.drain()

    session = sessions.get_or_create("cli:direct")
    assert [m["role"] for m in session.messages] == ["user", "assistant"]
    assert session.messages[0]["content"] == "在干嘛"


@pytest.mark.asyncio
async def test_schedule_command(memory, profile, clock, sessions):
    memory.seed(profile)  # 导入默认课表
    orchestrator, _, _ = build(memory, profile, clock, sessions)

    response = await orchestrator.handle(inbound("/today"))
    await orchestrator.drain()

    assert response is not None
    assert "课" in response.content
    assert response.metadata["agent"] == "schedule"


@pytest.mark.asyncio
async def test_schedule_query_goes_to_schedule_agent(memory, profile, clock, sessions):
    memory.replace_courses(
        [{"weekday": 5, "start": "10:00", "end": "11:35", "name": "英语视听说", "location": "外语楼"}]
    )
    orchestrator, _, _ = build(memory, profile, clock, sessions)

    response = await orchestrator.handle(inbound("今天有课吗"))

    assert response is not None
    assert "英语视听说" in response.content


@pytest.mark.asyncio
async def test_new_command_clears_history(memory, profile, clock, sessions):
    orchestrator, _, _ = build(memory, profile, clock, sessions)
    await orchestrator.handle(inbound("记住我在学 rust"))
    await orchestrator.drain()

    response = await orchestrator.handle(inbound("/new"))
    await orchestrator.drain()

    assert response is not None
    assert sessions.get_or_create("cli:direct").messages == []


@pytest.mark.asyncio
async def test_push_proactive_requires_activity(memory, profile, clock, sessions):
    orchestrator, bus, _ = build(memory, profile, clock, sessions)
    scene = profile.proactive.scenes[0]

    assert await orchestrator.push_proactive(scene, "还不睡？") is False

    memory.note_activity("onebot", "private:42", clock.now())
    assert await orchestrator.push_proactive(scene, "还不睡？") is True

    outbound = await bus.consume_outbound(timeout=1)
    assert outbound is not None
    assert outbound.chat_id == "private:42"
    assert outbound.metadata["proactive"] == scene.id


@pytest.mark.asyncio
async def test_empty_message_is_ignored(memory, profile, clock, sessions):
    orchestrator, _, _ = build(memory, profile, clock, sessions)
    assert await orchestrator.handle(inbound("   ")) is None
