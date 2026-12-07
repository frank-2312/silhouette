"""MemoryAgent —— 画像维护，全程静默。

每轮对话结束后在后台跑一次增量提取；积累到一定量再做一次摘要压缩。它从
不直接产生回给用户的话，所以 ``handle()`` 只用于显式查询（/me）。

分层在这里落地：
* facts   → SQLite，可精确查询，带半衰期
* moments → SQLite + 打分召回，越久越难被想起
* summary → profile.md，直接拼进 system prompt
"""

from __future__ import annotations

from datetime import datetime, timedelta

from loguru import logger

from silhouette.agents.base import BaseAgent
from silhouette.agents.context import AgentReply, TurnContext
from silhouette.providers.base import function_tool
from silhouette.utils import truncate

FACT_KINDS = {"preference", "learning", "emotion", "fact", "event"}
MOMENT_KINDS = {"event", "emotion", "learning", "preference", "fact"}

_REMEMBER_TOOL = function_tool(
    "remember",
    "把这段对话里值得长期记住的信息写进记忆库。",
    {
        "type": "object",
        "properties": {
            "facts": {
                "type": "array",
                "description": "稳定的事实与偏好，最多 3 条",
                "items": {
                    "type": "object",
                    "properties": {
                        "kind": {
                            "type": "string",
                            "enum": ["preference", "learning", "emotion", "fact", "event"],
                        },
                        "key": {"type": "string", "description": "3-6 个词的英文短标识，如 rust_ownership"},
                        "value": {"type": "string", "description": "一句中文事实，不超过 30 字"},
                        "confidence": {"type": "number", "description": "0-1，不确定就给 0.5"},
                    },
                    "required": ["kind", "key", "value"],
                },
            },
            "moments": {
                "type": "array",
                "description": "值得以后提起的具体片段，最多 2 条",
                "items": {
                    "type": "object",
                    "properties": {
                        "content": {"type": "string", "description": "一句中文，带上关键细节"},
                        "kind": {
                            "type": "string",
                            "enum": ["event", "emotion", "learning", "preference", "fact"],
                        },
                        "importance": {"type": "number", "description": "0-1"},
                    },
                    "required": ["content"],
                },
            },
        },
        "required": ["facts", "moments"],
    },
)

_EXTRACT_SYSTEM = """你负责维护一个老朋友对用户的长期记忆。从这一轮对话里挑出值得记住的东西。

要记：
- 稳定的偏好（不吃香菜、讨厌早起）
- 正在做的事和卡点（在学 Rust，所有权没搞懂）
- 情绪基调（最近很烦、找到实习了很开心）
- 有具体细节的生活片段（周三要交实验报告）

不要记：
- 寒暄、语气词、"哈哈哈"
- 助手自己说过的话
- 一次性的、第二天就没意义的琐事
- 用户没有明说、你推测出来的东西

宁可少记，不要编。没有值得记的就返回两个空数组。只调用工具，不要说话。"""

_COMPRESS_SYSTEM = """你在给一个老朋友整理"对这个人的印象"。

把材料压成一段连贯的中文，最多 400 字，用第三人称"他"。只保留：
- 他是谁、在做什么（学业/工作/项目）
- 稳定的偏好和习惯
- 最近在学什么、卡在哪
- 情绪基调与重要的人和事

丢掉：一次性的琐事、已经过期的状态、重复的信息。
不编造材料里没有的内容。不要分点，不要标题，直接输出正文。"""


class MemoryAgent(BaseAgent):
    name = "memory"

    # ------------------------------------------------------------------ #
    # 增量提取
    # ------------------------------------------------------------------ #

    async def ingest_turn(self, user_text: str, reply_text: str, now: datetime | None = None) -> int:
        if not self.settings.enabled:
            return 0
        user_text = (user_text or "").strip()
        if len(user_text) < 4:
            return 0

        response = await self.llm.chat(
            [
                {"role": "system", "content": _EXTRACT_SYSTEM},
                {
                    "role": "user",
                    "content": f"用户说：{truncate(user_text, 500)}\n\n助手回：{truncate(reply_text, 300)}",
                },
            ],
            tools=[_REMEMBER_TOOL],
            temperature=0.1,
            max_tokens=500,
        )
        args = response.first_tool_args()
        if not args:
            if not response.ok:
                logger.warning("记忆提取失败：{}", response.error)
            return 0

        stamp = now or self.clock.now()
        written = 0
        for fact in (args.get("facts") or [])[:3]:
            if not isinstance(fact, dict):
                continue
            kind = str(fact.get("kind") or "fact").lower()
            if kind not in FACT_KINDS:
                kind = "fact"
            key = str(fact.get("key") or "").strip()
            value = str(fact.get("value") or "").strip()
            if len(value) < 2:
                continue
            try:
                confidence = float(fact.get("confidence") or 0.6)
            except (TypeError, ValueError):
                confidence = 0.6
            self.memory.upsert_fact(kind, key, value, confidence=confidence, source="chat", now=stamp)
            written += 1

        for moment in (args.get("moments") or [])[:2]:
            if not isinstance(moment, dict):
                continue
            content = str(moment.get("content") or "").strip()
            if len(content) < 4:
                continue
            kind = str(moment.get("kind") or "event").lower()
            if kind not in MOMENT_KINDS:
                kind = "event"
            try:
                importance = float(moment.get("importance") or 0.5)
            except (TypeError, ValueError):
                importance = 0.5
            self.memory.add_memory(content, kind=kind, importance=importance, source="chat", now=stamp)
            written += 1

        if written:
            logger.debug("记忆更新 {} 条", written)
        return written

    # ------------------------------------------------------------------ #
    # 摘要压缩
    # ------------------------------------------------------------------ #

    def should_compress(self, min_new: int = 12, max_age_days: float = 3.0) -> bool:
        total = self.memory.memory_total()
        if total == 0:
            return False
        last_total = int(self.memory.get_kv("memories_at_compress", "0") or 0)
        if total - last_total >= min_new:
            return True
        stamp = self.memory.get_kv("last_compress_at")
        if not stamp:
            return total >= 6
        try:
            last = datetime.fromisoformat(stamp)
        except ValueError:
            return True
        return self.clock.now() - last >= timedelta(days=max_age_days)

    async def compress(self, force: bool = False) -> bool:
        if not self.settings.enabled:
            return False
        if not force and not self.should_compress():
            return False

        facts = self.memory.facts_of("preference", 10) + self.memory.facts_of("learning", 10) \
            + self.memory.facts_of("fact", 10) + self.memory.facts_of("emotion", 6)
        moments = self.memory.recent_memories(30)
        if not facts and not moments:
            return False

        material = ["## 零散事实"]
        material.extend(f"- [{fact.kind}] {fact.value}" for fact in facts)
        material.append("\n## 最近片段")
        material.extend(
            f"- {moment.created_at.month}/{moment.created_at.day} {moment.content}"
            for moment in moments
        )
        old = self.memory.read_summary()
        if old:
            material.append("\n## 现有印象（可以改写）")
            material.append(old)

        text = await self.llm.complete(
            _COMPRESS_SYSTEM,
            "\n".join(material),
            temperature=0.3,
            max_tokens=700,
        )
        text = truncate(self.clean(text), 700)
        if len(text) < 20:
            logger.warning("摘要压缩结果过短，保留原摘要")
            return False

        self.memory.write_summary(text)
        now = self.clock.now()
        self.memory.set_kv("last_compress_at", now.isoformat(timespec="seconds"))
        self.memory.set_kv("memories_at_compress", str(self.memory.memory_total()))
        self.memory.prune_memories()
        logger.info("画像摘要已更新（{} 字）", len(text))
        return True

    # ------------------------------------------------------------------ #
    # 显式查询
    # ------------------------------------------------------------------ #

    async def handle(self, ctx: TurnContext) -> AgentReply:
        summary = self.memory.read_summary()
        facts = ctx.facts(limit=10)
        lines = []
        if summary:
            lines.append(summary)
        if facts:
            lines.append("事实：")
            lines.extend(f"- {fact.kind}/{fact.key}：{fact.value}" for fact in facts)
        if not lines:
            return self.reply("我对你的了解还是一片空白，多聊几句吧")
        return self.reply(truncate("\n".join(lines), 800))
