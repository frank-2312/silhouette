from __future__ import annotations

from silhouette.agents.context import Observation, PromptBuilder, TurnContext


def test_system_prompt_carries_persona_memory_and_day(memory, profile, clock):
    memory.write_summary("他在学 Rust，卡在所有权那块。")
    habit_id = memory.ensure_habit("引体向上", unit="个", target=20, aliases=["引体"])
    memory.log_habit(habit_id, clock.today(), 10)
    memory.replace_courses(
        [{"weekday": 5, "start": "10:00", "end": "11:35", "name": "英语视听说", "location": "外语楼"}]
    )

    ctx = TurnContext(
        text="今天有点累",
        session_key="cli:direct",
        now=clock.now(),
        history=[],
        memory=memory,
        profile=profile,
    )
    ctx.observations = [Observation(agent="habit", summary="他刚打卡「引体向上」10个")]

    prompt = PromptBuilder(profile, memory).system("chat", ctx)

    assert "阿闲" in prompt
    assert "所有权" in prompt
    assert "引体向上" in prompt
    assert "英语视听说" in prompt
    assert "他刚打卡" in prompt
    assert "不认识" not in prompt


def test_agent_playbook_is_injected(memory, profile):
    prompt = PromptBuilder(profile, memory).system("habit")
    assert profile.agents["habit"].prompt.strip()[:12] in prompt


def test_empty_context_still_produces_persona(memory, profile):
    prompt = PromptBuilder(profile, memory).system("chat")
    assert prompt.startswith("你是阿闲")
    assert "关于他" not in prompt


def test_observations_are_ordered_by_priority(memory, profile, clock, ctx_factory):
    ctx = ctx_factory("随便")
    ctx.observations = [
        Observation(agent="a", summary="低", priority=1),
        Observation(agent="b", summary="高", priority=9),
    ]
    prompt = PromptBuilder(profile, memory).system("chat", ctx)
    assert prompt.index("高") < prompt.index("低")
