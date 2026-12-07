"""工具的最小接口。

这个产品不需要文件、shell、网页工具——她不是助理，给她一双手只会露馅。
工具就两个：查手环、记住一件要追问的事。
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any

from loguru import logger

from silhouette.providers.base import function_tool


class Tool(ABC):
    name: str = ""
    description: str = ""
    parameters: dict[str, Any] = {"type": "object", "properties": {}, "required": []}

    def definition(self) -> dict[str, Any]:
        return function_tool(self.name, self.description, self.parameters)

    @abstractmethod
    async def execute(self, **kwargs: Any) -> str:
        """返回给模型看的纯文本结果。"""


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools)

    def get_definitions(self) -> list[dict[str, Any]]:
        return [tool.definition() for tool in self._tools.values()]

    async def execute(self, name: str, arguments: dict[str, Any] | str | None) -> str:
        tool = self._tools.get(name)
        if tool is None:
            return f"（没有这个工具：{name}）"
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except json.JSONDecodeError:
                arguments = {}
        try:
            return await tool.execute(**(arguments or {}))
        except TypeError as exc:
            logger.warning("工具 {} 参数不匹配：{}", name, exc)
            return f"（参数不对：{exc}）"
        except Exception as exc:
            logger.exception("工具 {} 执行失败", name)
            return f"（工具出错了：{exc}）"
