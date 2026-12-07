"""ProactiveAgent —— 主动开口。

它和别的 Agent 不一样：不由用户消息触发，而是由 Scheduler 按「时间窗 + 概率」
叫醒。所以重点不在"说什么"，而在"值不值得说"——上下文不够就闭嘴。

四个内置场景（晚间查岗 / 午后闲聊 / 周末闲扯 / 好久不见）的文案方向写在
profile.json，这里只管组装上下文和防重复。
"""

from __future__ import annotations

import json
from datetime import datetime

from loguru import logger

from silhouette.agents.base import BaseAgent
from silhouette.agents.context import AgentReply, TurnContext
from silhouette.config.schema import ProactiveScene
from silhouette.utils import truncate

_OPENING_KEY = "recent_openings"
_OPENING_KEEP = 8

_SYSTEM = """你是{name}，他的{relation}。现在不是他找你，是你忽然想起他，主动发一条消息。

场景：{scene}
{scene_prompt}

此刻的实际情况（只用来决定说什么，不要原样复述）：
{facts}

硬性要求：
1. 只发一条，1-2 句，最多 35 个字。
2. 像随手发的消息，不像通知。不要"温馨提示""记得""建议"。
3. 不要用"在吗""在干嘛""最近怎么样"这类空话开场，直接说事或说感受。
4. 不要提"根据记录""我注意到""今天你还没"。
5. 不要重复下面已经用过的开场。
6. 不催、不说教、不喊加油。

已经用过、不要重复的开场：
{used}

直接输出要发的那句话，不要引号，不要解释。"""


class ProactiveAgent(BaseAgent):
    name = "proactive"

    async def compose(self, scene: ProactiveScene, now: datetime) -> str | None:
        if not self.settings.enabled:
            return None

        ctx = TurnContext(
            text="",
            session_key="proactive",
            now=now,
            history=[],
            memory=self.memory,
            profile=self.profile,
        )

        activity = self.memory.last_activity()
        if activity:
            hours = max(0.0, (now - activity[2]).total_seconds() / 3600)
            last_chat = f"{hours:.1f} 小时前" if hours < 48 else f"{hours / 24:.1f} 天前"
        else:
            last_chat = "还没聊过"

        fact_lines = [f"- 现在：{now.strftime('%m-%d %H:%M')}（{'周末' if now.weekday() >= 5 else '工作日'}）"]
        fact_lines.append(f"- 他上次说话：{last_chat}")

        pending = [item for item in ctx.habits() if not item.done]
        if pending:
            fact_lines.append("- 今天还没做完的：" + "；".join(item.summary() for item in pending[:2]))
        elif ctx.habits():
            fact_lines.append("- 今天该做的都做完了")

        courses = ctx.courses(ctx.today)
        if courses:
            names = "、".join(f"{course['start']} {course['name']}" for course in courses[:3])
            fact_lines.append(f"- 今天的课：{names}")
        agenda = ctx.agenda(ctx.today)
        if agenda:
            fact_lines.append("- 今天的安排：" + "；".join(item["title"] for item in agenda[:2]))

        memories = self.memory.recent_memories(4)
        if memories:
            fact_lines.append(
                "- 最近他提过：" + "；".join(moment.content for moment in memories[:3])
            )

        used = self._recent_openings()
        system = _SYSTEM.format(
            name=self.profile.persona.name,
            relation=self.profile.persona.relation,
            scene=scene.name or scene.id,
            scene_prompt=scene.prompt.strip(),
            facts="\n".join(fact_lines),
            used="\n".join(f"- {line}" for line in used) if used else "（还没有）",
        )
        text = await self.llm.complete(system, "发吧。", temperature=0.95, max_tokens=160)
        text = self.clean(text)
        if not text:
            logger.debug("ProactiveAgent 没生成内容，跳过 {}", scene.id)
            return None
        text = truncate(text.replace("\n", " "), 60)
        if text in used:
            logger.debug("ProactiveAgent 复用了旧开场，跳过 {}", scene.id)
            return None

        self._remember_opening(text)
        return text

    async def handle(self, ctx: TurnContext) -> AgentReply:  # 不由入站消息触发
        return self.reply("")

    # ------------------------------------------------------------------ #

    def _recent_openings(self) -> list[str]:
        raw = self.memory.get_kv(_OPENING_KEY, "[]") or "[]"
        try:
            values = json.loads(raw)
        except json.JSONDecodeError:
            return []
        return [str(item) for item in values if item][-_OPENING_KEEP:]

    def _remember_opening(self, text: str) -> None:
        openings = self._recent_openings() + [text]
        self.memory.set_kv(_OPENING_KEY, json.dumps(openings[-_OPENING_KEEP:], ensure_ascii=False))
