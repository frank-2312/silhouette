"""Agent 基类。

每个 Agent 只做一件小事，并且只依赖 MemoryStore / LLM / profile 三样东西：

* ``observe()`` —— 顺手看一眼，返回一条 Observation（可以返回 None）
* ``handle()``  —— 生成回复

Orchestrator 先跑所有 observe，再挑一个 Agent 跑 handle。Agent 之间不互相
调用，所以加一个 FinanceAgent 不用改任何现有 Agent。
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod

from silhouette.agents.context import AgentReply, Observation, PromptBuilder, TurnContext
from silhouette.clock import Clock
from silhouette.config.schema import AgentProfile, Profile
from silhouette.memory.store import MemoryStore
from silhouette.providers.base import LLMProvider
from silhouette.utils import truncate


class BaseAgent(ABC):
    name: str = "base"

    def __init__(
        self,
        *,
        llm: LLMProvider,
        memory: MemoryStore,
        profile: Profile,
        clock: Clock,
    ):
        self.llm = llm
        self.memory = memory
        self.profile = profile
        self.clock = clock
        self.prompts = PromptBuilder(profile, memory)

    @property
    def settings(self) -> AgentProfile:
        return self.profile.agent(self.name)

    @property
    def enabled(self) -> bool:
        return self.settings.enabled

    async def observe(self, ctx: TurnContext) -> Observation | None:
        """默认什么都不观察。"""
        return None

    @abstractmethod
    async def handle(self, ctx: TurnContext) -> AgentReply:
        """生成这一轮的回复。"""

    # ------------------------------------------------------------------ #
    # 工具
    # ------------------------------------------------------------------ #

    def reply(self, text: str, **metadata) -> AgentReply:
        return AgentReply(text=self.clean(text), agent=self.name, metadata=metadata)

    @staticmethod
    def clean(text: str) -> str:
        """把模型爱加的壳去掉：引号、前缀、列表符号、多余空行。"""
        text = (text or "").strip()
        if not text:
            return ""
        text = re.sub(r"^\s*(阿闲|助手|assistant|AI)\s*[:：]\s*", "", text, flags=re.I)
        text = re.sub(r"```[\s\S]*?```", lambda m: m.group(0).strip("`"), text)
        text = text.strip("\"'“”‘’ \n")
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    async def complete(self, system: str, user: str, *, temperature: float | None = None) -> str:
        text = await self.llm.complete(system, user, temperature=temperature)
        return truncate(self.clean(text), 600)
