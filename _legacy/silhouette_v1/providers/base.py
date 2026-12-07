"""LLM 抽象层。

上层的 Agent 只认 ``chat()``，不认具体厂商。换模型 = 换 provider。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolCallRequest:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMResponse:
    content: str | None = None
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    finish_reason: str = "stop"
    usage: dict[str, int] = field(default_factory=dict)
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.finish_reason != "error" and not self.error

    @property
    def has_tool_calls(self) -> bool:
        return bool(self.tool_calls)

    def first_tool_args(self) -> dict[str, Any] | None:
        return self.tool_calls[0].arguments if self.tool_calls else None


class LLMProvider(ABC):
    def __init__(self, model: str, temperature: float = 0.8, max_tokens: int = 800):
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens

    @abstractmethod
    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        model: str | None = None,
    ) -> LLMResponse:
        """一次对话补全。失败时返回 ``finish_reason="error"`` 而不是抛异常。

        调用方几乎都在"回一句人话"的路径上，抛异常只会让用户看到 traceback。
        """

    async def complete(
        self,
        system: str,
        user: str,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        """便捷方法：拿纯文本。失败返回空串，由调用方决定兜底。"""
        response = await self.chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=temperature,
            max_tokens=max_tokens,
        )
        return (response.content or "").strip() if response.ok else ""

    async def close(self) -> None:  # pragma: no cover - 默认无资源可释放
        return None


def function_tool(name: str, description: str, parameters: dict[str, Any]) -> dict[str, Any]:
    """构造 OpenAI tools 格式的函数声明。"""
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": parameters},
    }
