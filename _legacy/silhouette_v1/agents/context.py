"""把「人设 + 记忆 + 今天的状况」拼成 prompt。

所有 Agent 共用这一套，只是换了 ``agent_name`` 对应的 playbook。这样做的好
处是：新增一个 Agent 不需要再写一遍"他是谁、他今天干了什么"。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from silhouette.config.schema import Profile
from silhouette.memory.store import Fact, HabitProgress, Memory, MemoryStore
from silhouette.utils import friendly_date, weekday_cn


def _time_of_day(moment: datetime) -> str:
    hour = moment.hour
    if hour < 5:
        return "深夜"
    if hour < 9:
        return "早上"
    if hour < 12:
        return "上午"
    if hour < 14:
        return "中午"
    if hour < 18:
        return "下午"
    if hour < 22:
        return "晚上"
    return "夜里"


@dataclass
class Observation:
    """Agent 之间传递的"我发现了什么"。

    HabitAgent 记完打卡、ScheduleAgent 查到课表，都往这里塞一条；ChatAgent
    再决定要不要说出来。这就是"多 Agent 协作"的落点：不互相调用，只共享观察。
    """

    agent: str
    summary: str
    data: dict[str, Any] = field(default_factory=dict)
    priority: int = 0


@dataclass
class AgentReply:
    text: str
    agent: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class TurnContext:
    """一轮对话的只读视图 + 懒加载的上下文。"""

    text: str
    session_key: str
    now: datetime
    history: list[dict[str, str]]
    memory: MemoryStore
    profile: Profile
    channel: str = "cli"
    chat_id: str = "direct"
    sender_id: str = "user"
    observations: list[Observation] = field(default_factory=list)
    _cache: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def today(self) -> date:
        return self.now.date()

    @property
    def tomorrow(self) -> date:
        return self.today + timedelta(days=1)

    def recall(self, limit: int = 6) -> list[Memory]:
        if "recall" not in self._cache:
            self._cache["recall"] = self.memory.recall_memories(self.text, limit=limit)
        return self._cache["recall"]

    def facts(self, limit: int = 8) -> list[Fact]:
        if "facts" not in self._cache:
            self._cache["facts"] = self.memory.recall_facts(self.text, limit=limit)
        return self._cache["facts"]

    def habits(self) -> list[HabitProgress]:
        if "habits" not in self._cache:
            self._cache["habits"] = self.memory.habit_progress(self.today)
        return self._cache["habits"]

    def courses(self, day: date | None = None) -> list[dict[str, Any]]:
        target = day or self.today
        key = f"courses_{target.isoformat()}"
        if key not in self._cache:
            self._cache[key] = self.memory.courses_on(target)
        return self._cache[key]

    def agenda(self, day: date | None = None) -> list[dict[str, Any]]:
        target = day or self.today
        key = f"agenda_{target.isoformat()}"
        if key not in self._cache:
            self._cache[key] = self.memory.agenda_on(target)
        return self._cache[key]


class PromptBuilder:
    def __init__(self, profile: Profile, memory: MemoryStore):
        self.profile = profile
        self.memory = memory

    # ------------------------------------------------------------------ #
    # 片段
    # ------------------------------------------------------------------ #

    def persona_block(self) -> str:
        persona = self.profile.persona
        lines = [f"你是{persona.name}，他的{persona.relation}。"]
        if persona.identity:
            lines.append(persona.identity.strip())
        if persona.tone:
            lines.append("\n说话方式：")
            lines.extend(f"- {item}" for item in persona.tone)
        if persona.rules:
            lines.append("\n规矩：")
            lines.extend(f"- {item}" for item in persona.rules)
        if persona.boundaries:
            lines.append("\n不做的事：")
            lines.extend(f"- {item}" for item in persona.boundaries)
        return "\n".join(lines)

    def agent_block(self, agent_name: str) -> str:
        settings = self.profile.agent(agent_name)
        if not settings.prompt.strip():
            return ""
        return f"\n现在的任务：\n{settings.prompt.strip()}"

    def profile_block(self) -> str:
        summary = self.memory.read_summary()
        return f"\n关于他（长期印象）：\n{summary}" if summary else ""

    def facts_block(self, ctx: TurnContext) -> str:
        facts = ctx.facts()
        if not facts:
            return ""
        today = ctx.today
        lines = []
        for fact in facts:
            age = (today - fact.last_seen.date()).days
            stamp = "" if age <= 0 else f"（{age} 天前）"
            lines.append(f"- {fact.value}{stamp}")
        return "\n你记得的事：\n" + "\n".join(lines)

    def memories_block(self, ctx: TurnContext) -> str:
        memories = ctx.recall()
        if not memories:
            return ""
        lines = [
            f"- {memory.created_at.month}/{memory.created_at.day} {memory.content}"
            for memory in memories
        ]
        return "\n你可能想得起来的片段：\n" + "\n".join(lines)

    def habits_block(self, ctx: TurnContext, only_pending: bool = False) -> str:
        progress = ctx.habits()
        if not progress:
            return ""
        if only_pending:
            progress = [item for item in progress if not item.done]
            if not progress:
                return "\n习惯：今天的都做完了。"
        return "\n习惯进度：\n" + "\n".join(f"- {item.summary()}" for item in progress)

    def day_block(self, ctx: TurnContext, day: date, label: str) -> str:
        courses = ctx.courses(day)
        agenda = ctx.agenda(day)
        if not courses and not agenda:
            return ""
        lines = [f"\n{label}（{weekday_cn(day)}）："]
        for course in courses:
            span = f"{course['start']}-{course['end']}" if course.get("end") else course.get("start", "")
            place = f" @{course['location']}" if course.get("location") else ""
            lines.append(f"- {span} {course['name']}{place}")
        for item in agenda:
            span = f"{item['start']} " if item.get("start") else ""
            lines.append(f"- {span}{item['title']}")
        return "\n".join(lines)

    def observations_block(self, ctx: TurnContext) -> str:
        if not ctx.observations:
            return ""
        ordered = sorted(ctx.observations, key=lambda item: item.priority, reverse=True)
        lines = [f"- {obs.summary}" for obs in ordered if obs.summary]
        return "\n这一轮你顺手发现的事（可以说，也可以不提）：\n" + "\n".join(lines) if lines else ""

    # ------------------------------------------------------------------ #
    # 组装
    # ------------------------------------------------------------------ #

    def system(self, agent_name: str, ctx: TurnContext | None = None, *, with_day: bool = True) -> str:
        parts = [self.persona_block()]
        agent = self.agent_block(agent_name)
        if agent:
            parts.append(agent)
        parts.append(self.profile_block())
        if ctx is not None:
            parts.append(self.facts_block(ctx))
            parts.append(self.memories_block(ctx))
            parts.append(self.habits_block(ctx))
            if with_day:
                parts.append(self.day_block(ctx, ctx.today, "今天"))
                parts.append(self.day_block(ctx, ctx.tomorrow, "明天"))
            parts.append(self.observations_block(ctx))
            parts.append(
                f"\n现在是 {ctx.now.strftime('%Y-%m-%d %H:%M')} {weekday_cn(ctx.today)}"
                f" {_time_of_day(ctx.now)}。"
            )
        return "\n".join(part for part in parts if part).strip()

    def user_turn(self, ctx: TurnContext) -> str:
        return ctx.text.strip()

    @staticmethod
    def schedule_lines(ctx: TurnContext, day: date) -> list[str]:
        courses = ctx.courses(day)
        agenda = ctx.agenda(day)
        lines = []
        for course in courses:
            span = f"{course['start']}-{course['end']}" if course.get("end") else course.get("start", "")
            place = f"，{course['location']}" if course.get("location") else ""
            lines.append(f"{span} {course['name']}{place}")
        for item in agenda:
            span = f"{item['start']} " if item.get("start") else ""
            lines.append(f"{span}{item['title']}")
        return lines


def describe_schedule(ctx: TurnContext, day: date, prefix: str = "") -> str:
    """一句话说清某天的课和安排。查不到就说没课，不编。"""
    lines = PromptBuilder.schedule_lines(ctx, day)
    label = friendly_date(day, ctx.today)
    if not lines:
        return f"{prefix}{label}没课，也没别的安排"
    return f"{prefix}{label}：" + "；".join(lines)
