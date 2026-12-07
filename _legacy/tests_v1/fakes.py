"""测试用的假 LLM：不发网络请求，可脚本化回复和工具调用。"""

from __future__ import annotations

from typing import Any

from silhouette.providers.base import LLMProvider, LLMResponse, ToolCallRequest


class FakeLLM(LLMProvider):
    def __init__(
        self,
        replies: list[str] | None = None,
        tool_args: dict[str, Any] | None = None,
        default: str = "嗯",
    ):
        super().__init__(model="fake", temperature=0.0, max_tokens=100)
        self.replies = list(replies or [])
        self.tool_args = tool_args
        self.default = default
        self.calls: list[dict[str, Any]] = []

    async def chat(self, messages, *, tools=None, temperature=None, max_tokens=None, model=None):
        self.calls.append({"messages": messages, "tools": tools})
        if tools and self.tool_args is not None:
            return LLMResponse(
                content=None,
                tool_calls=[
                    ToolCallRequest(
                        id="call_1",
                        name=tools[0]["function"]["name"],
                        arguments=dict(self.tool_args),
                    )
                ],
                finish_reason="tool_calls",
            )
        text = self.replies.pop(0) if self.replies else self.default
        return LLMResponse(content=text, finish_reason="stop")
