from __future__ import annotations

import json
from datetime import datetime

import pytest

from silhouette.agents.base import BaseAgent
from silhouette.agents.context import AgentReply, TurnContext
from silhouette.clock import FixedClock
from silhouette.config.loader import default_profile_path
from silhouette.config.schema import Profile
from silhouette.memory.db import Database
from silhouette.memory.session import SessionStore
from silhouette.memory.store import MemoryStore
from tests.fakes import FakeLLM


@pytest.fixture
def clock() -> FixedClock:
    # 2026-11-13 是周五，晚上 21:10
    return FixedClock(datetime(2026, 11, 13, 21, 10))


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "test.db")
    yield database
    database.close()


@pytest.fixture
def memory(db, tmp_path, clock) -> MemoryStore:
    return MemoryStore(db, tmp_path, clock)


@pytest.fixture
def profile() -> Profile:
    data = json.loads(default_profile_path().read_text(encoding="utf-8"))
    return Profile.model_validate(data)


@pytest.fixture
def sessions(tmp_path) -> SessionStore:
    return SessionStore(tmp_path / "sessions")


@pytest.fixture
def llm() -> FakeLLM:
    return FakeLLM()


@pytest.fixture
def ctx_factory(memory, profile, clock):
    def make(text: str, history: list[dict] | None = None) -> TurnContext:
        return TurnContext(
            text=text,
            session_key="cli:direct",
            now=clock.now(),
            history=history or [],
            memory=memory,
            profile=profile,
        )

    return make


class EchoAgent(BaseAgent):
    """最小可用的 Agent，用来测 Orchestrator 的调度。"""

    name = "chat"

    def __init__(self, replies: list[str] | None = None, **kwargs):
        self._replies = list(replies or [])
        super().__init__(**kwargs)

    async def handle(self, ctx: TurnContext) -> AgentReply:
        text = self._replies.pop(0) if self._replies else f"收到：{ctx.text}"
        return self.reply(text)


@pytest.fixture
def make_agent(memory, profile, clock):
    def factory(replies: list[str] | None = None, llm=None) -> EchoAgent:
        return EchoAgent(
            replies=replies,
            llm=llm or FakeLLM(),
            memory=memory,
            profile=profile,
            clock=clock,
        )

    return factory
