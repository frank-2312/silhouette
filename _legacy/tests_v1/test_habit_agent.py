import pytest

from silhouette.agents.habit import HabitAgent, extract_amount, parse_chinese_number
from tests.fakes import FakeLLM


def make_agent(memory, profile, clock, tool_args=None) -> HabitAgent:
    return HabitAgent(
        llm=FakeLLM(tool_args=tool_args),
        memory=memory,
        profile=profile,
        clock=clock,
    )


def test_parse_chinese_numbers():
    assert parse_chinese_number("十五") == 15
    assert parse_chinese_number("二十") == 20
    assert parse_chinese_number("一百") == 100
    assert parse_chinese_number("12") == 12
    assert parse_chinese_number("两") == 2


def test_extract_amount_with_units():
    assert extract_amount("今天引体做了15个") == (15.0, "个")
    assert extract_amount("晚上跑了 5 公里") == (5.0, "公里")
    assert extract_amount("啥也没干") is None


@pytest.mark.asyncio
async def test_observe_logs_known_habit(memory, profile, clock, ctx_factory):
    habit_id = memory.ensure_habit("引体向上", unit="个", target=20, aliases=["引体"])
    agent = make_agent(memory, profile, clock)

    observation = await agent.observe(ctx_factory("今天引体做了15个"))

    assert observation is not None
    assert observation.data["amount"] == 15
    assert memory.habit_amount(habit_id, clock.today()) == 15
    assert "15" in observation.summary


@pytest.mark.asyncio
async def test_observe_accumulates_second_checkin(memory, profile, clock, ctx_factory):
    habit_id = memory.ensure_habit("引体向上", unit="个", target=20, aliases=["引体"])
    agent = make_agent(memory, profile, clock)

    await agent.observe(ctx_factory("今天引体做了15个"))
    observation = await agent.observe(ctx_factory("又拉了5个引体"))

    assert observation is not None
    assert memory.habit_amount(habit_id, clock.today()) == 20


@pytest.mark.asyncio
async def test_observe_ignores_plans(memory, profile, clock, ctx_factory):
    memory.ensure_habit("跑步", unit="公里", target=3, aliases=["跑"])
    agent = make_agent(memory, profile, clock)

    assert await agent.observe(ctx_factory("明天跑5公里")) is None
    assert await agent.observe(ctx_factory("我是不是该练了")) is None


@pytest.mark.asyncio
async def test_observe_unknown_habit_uses_llm(memory, profile, clock, ctx_factory):
    agent = make_agent(
        memory,
        profile,
        clock,
        tool_args={"is_checkin": True, "name": "游泳", "amount": 800, "unit": "米"},
    )

    observation = await agent.observe(ctx_factory("今天游了800米"))

    assert observation is not None
    habit = memory.find_habit("游泳")
    assert habit is not None
    assert memory.habit_amount(habit.id, clock.today()) == 800


@pytest.mark.asyncio
async def test_handle_reports_progress(memory, profile, clock, ctx_factory):
    habit_id = memory.ensure_habit("引体向上", unit="个", target=20, aliases=["引体"])
    memory.log_habit(habit_id, clock.today(), 15)
    agent = make_agent(memory, profile, clock)

    reply = await agent.handle(ctx_factory("引体今天多少了"))

    assert "15" in reply.text
    assert "20" in reply.text


@pytest.mark.asyncio
async def test_observe_handles_multiple_checkins_in_one_message(memory, profile, clock, ctx_factory):
    pull = memory.ensure_habit("引体向上", unit="个", target=20, aliases=["引体"])
    words = memory.ensure_habit("背单词", unit="个", target=50, aliases=["单词"])
    agent = make_agent(memory, profile, clock)

    observation = await agent.observe(ctx_factory("引体15个，单词30个"))

    assert observation is not None
    assert len(observation.data["items"]) == 2
    assert memory.habit_amount(pull, clock.today()) == 15
    assert memory.habit_amount(words, clock.today()) == 30
