"""ChatAgent —— 闲聊。

这是唯一的"说话"入口。它不做业务判断：打卡是 HabitAgent 记的，课表是
ScheduleAgent 查的，它只负责用人话把这一轮接住。
"""

from __future__ import annotations

from loguru import logger

from silhouette.agents.base import BaseAgent
from silhouette.agents.context import AgentReply, TurnContext
from silhouette.utils import tighten_reply

_FALLBACK = "刚走神了，你再说一遍？"


class ChatAgent(BaseAgent):
    name = "chat"

    async def handle(self, ctx: TurnContext) -> AgentReply:
        system = self.prompts.system("chat", ctx)
        messages = [
            {"role": "system", "content": system},
            *ctx.history,
            {"role": "user", "content": self.prompts.user_turn(ctx)},
        ]

        response = await self.llm.chat(
            messages,
            temperature=self.settings.temperature if self.settings.temperature is not None else 0.9,
            max_tokens=self.settings.max_tokens or 320,
        )
        if not response.ok:
            logger.warning("ChatAgent 生成失败：{}", response.error)
            return self.reply(_FALLBACK, error=response.error)

        text = tighten_reply(self.clean(response.content or ""))
        if not text:
            return self.reply(_FALLBACK)

        previous = next(
            (m["content"] for m in reversed(ctx.history) if m.get("role") == "assistant"),
            None,
        )
        if previous and text == previous:
            logger.debug("ChatAgent 复读了上一句，改为兜底")
            return self.reply("嗯…我刚是不是说过一遍了")
        return self.reply(text)
