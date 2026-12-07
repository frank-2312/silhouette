"""查手环的工具。

模型拿到的不是数字，是已经算好的判断（见 ``health.perception``）。这样它不会
在回复里念数字，也不用每轮重新拉加密接口。
"""

from __future__ import annotations

from typing import Any

from silhouette.agent.tools.base import Tool
from silhouette.health.perception import Perception


class HealthQueryTool(Tool):
    name = "health_query"
    description = (
        "看一眼他最近的手环数据（睡眠、步数、静息心率、血氧）。"
        "返回的是已经算过的判断，不是原始数字。只有你真的想确认时才用；"
        "不要每次聊天都查。"
    )
    parameters: dict[str, Any] = {"type": "object", "properties": {}, "required": []}

    def __init__(self, perception: Perception):
        self.perception = perception

    async def execute(self, **kwargs: Any) -> str:
        text = self.perception.text()
        return text or "（今天没有任何数据同步上来）"
