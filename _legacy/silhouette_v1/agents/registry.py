"""Agent 装配表。

新增一个 Agent（比如 FinanceAgent）：写好类，在这里加一行，再去 profile.json
写它的 prompt / 路由词。Orchestrator 会自动带上它。
"""

from __future__ import annotations

from silhouette.agents.base import BaseAgent
from silhouette.agents.chat import ChatAgent
from silhouette.agents.habit import HabitAgent
from silhouette.agents.memory import MemoryAgent
from silhouette.agents.proactive import ProactiveAgent
from silhouette.agents.schedule import ScheduleAgent
from silhouette.clock import Clock
from silhouette.config.schema import Profile
from silhouette.memory.store import MemoryStore
from silhouette.providers.base import LLMProvider

AGENT_CLASSES: dict[str, type[BaseAgent]] = {
    "chat": ChatAgent,
    "habit": HabitAgent,
    "schedule": ScheduleAgent,
    "memory": MemoryAgent,
    "proactive": ProactiveAgent,
}


def build_agents(
    *,
    llm: LLMProvider,
    memory: MemoryStore,
    profile: Profile,
    clock: Clock,
) -> dict[str, BaseAgent]:
    return {
        name: cls(llm=llm, memory=memory, profile=profile, clock=clock)
        for name, cls in AGENT_CLASSES.items()
    }
