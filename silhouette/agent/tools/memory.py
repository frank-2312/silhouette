"""「记住这件事」的工具。

主动开口最自然的钩子是 open loop，所以给她一个显式的记法：他说了件还没结果
的事（面试、体检、等谁回消息），先记下来，不用当场追问。
"""

from __future__ import annotations

from typing import Any

from silhouette.agent.tools.base import Tool
from silhouette.memory.layered import LayeredMemory


class RememberLoopTool(Tool):
    name = "remember_loop"
    description = (
        "记下一件他提到、但还没有结果的事，以后可以自然地问一句。"
        "比如「周三面试」「在等体检报告」。别记已经结束的事，也别记琐事。"
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "要追问的事，尽量具体、短"},
            "emotion": {
                "type": "string",
                "description": "担心/焦虑/难过/烦/高兴/普通",
            },
        },
        "required": ["text"],
    }

    def __init__(self, memory: LayeredMemory):
        self.memory = memory

    async def execute(self, text: str = "", emotion: str = "", **kwargs: Any) -> str:
        loop = self.memory.loops.add(text, emotion)
        if loop is None:
            return "（没记，太短或空的）"
        return f"（记下了：{loop.text}）"
