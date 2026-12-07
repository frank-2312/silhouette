from __future__ import annotations

from datetime import datetime

import pytest

from silhouette.config.schema import Config
from silhouette.providers.base import LLMProvider, LLMResponse, ToolCallRequest
from silhouette.utils import TZ_CN


class FakeProvider(LLMProvider):
    """按脚本返回的假模型。每条可以是 str 或 LLMResponse。"""

    def __init__(self, replies: list[str | LLMResponse] | None = None):
        super().__init__(model="fake-model", temperature=0.0, max_tokens=200)
        self.replies = list(replies or [])
        self.calls: list[list[dict]] = []

    def push(self, reply: str | LLMResponse) -> None:
        self.replies.append(reply)

    async def chat(self, messages, **kwargs):
        self.calls.append(list(messages))
        if not self.replies:
            return LLMResponse(content="嗯")
        reply = self.replies.pop(0)
        if isinstance(reply, str):
            return LLMResponse(content=reply)
        return reply


def tool_call(name: str, **arguments) -> LLMResponse:
    return LLMResponse(
        content=None,
        tool_calls=[ToolCallRequest(id="call_1", name=name, arguments=arguments)],
    )


@pytest.fixture
def config(tmp_path) -> Config:
    return Config.model_validate(
        {
            "agents": {"defaults": {"workspace": str(tmp_path / "ws"), "model": "fake-model"}},
            "proactive": {"enabled": True, "dailyCap": 3},
        }
    )


@pytest.fixture
def workspace(tmp_path):
    path = tmp_path / "ws"
    for sub in ("memory", "sessions", "logs"):
        (path / sub).mkdir(parents=True, exist_ok=True)
    (path / "SOUL.md").write_text("# 你是谁\n{{name_block}}\n", encoding="utf-8")
    (path / "AGENTS.md").write_text("用 || 断句，最多四条。", encoding="utf-8")
    return path


@pytest.fixture
def provider() -> FakeProvider:
    return FakeProvider()


def at(hour: int, minute: int = 0, day: int = 21) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=TZ_CN)
