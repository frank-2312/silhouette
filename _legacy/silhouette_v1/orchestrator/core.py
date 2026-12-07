"""Orchestrator —— 唯一知道"谁该说话"的地方。

它不解析平台事件（那是 Gateway），不生成内容（那是 Agent），不碰 SQL（那是
Memory）。它只做四件事：

1. 从 bus 取消息，按 session 串行处理
2. 让所有 Agent 先 ``observe()``，把发现汇总
3. 问 Router 该谁出面，然后 ``handle()``
4. 落库、投回 bus，并在后台叫 MemoryAgent 更新画像
"""

from __future__ import annotations

import asyncio
from typing import Any

from loguru import logger

from silhouette.agents.base import BaseAgent
from silhouette.agents.context import AgentReply, Observation, TurnContext
from silhouette.bus.events import InboundMessage, OutboundMessage
from silhouette.bus.queue import MessageBus
from silhouette.clock import Clock
from silhouette.config.schema import ProactiveScene, Profile
from silhouette.memory.session import SessionStore
from silhouette.memory.store import MemoryStore
from silhouette.orchestrator.router import Router

HELP_TEXT = (
    "能干的就这些：\n"
    "/today 今天有什么课\n"
    "/habits 习惯进度\n"
    "/me 我对你的印象\n"
    "/new 清空这段对话\n"
    "其他时候随便聊。"
)


class Orchestrator:
    def __init__(
        self,
        *,
        bus: MessageBus,
        agents: dict[str, BaseAgent],
        memory: MemoryStore,
        sessions: SessionStore,
        profile: Profile,
        router: Router | None = None,
        clock: Clock | None = None,
    ):
        self.bus = bus
        self.agents = agents
        self.memory = memory
        self.sessions = sessions
        self.profile = profile
        self.clock = clock or Clock()
        self.router = router or Router(profile)

        self._running = False
        self._locks: dict[str, asyncio.Lock] = {}
        self._tasks: set[asyncio.Task] = set()
        self._background: set[asyncio.Task] = set()

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #

    async def run(self) -> None:
        self._running = True
        logger.info("Orchestrator 已启动（{} 个 Agent）", len(self.agents))
        while self._running:
            message = await self.bus.consume_inbound(timeout=1.0)
            if message is None:
                continue
            task = asyncio.create_task(self._dispatch(message))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    def stop(self) -> None:
        self._running = False

    async def shutdown(self) -> None:
        self.stop()
        for task in list(self._tasks) + list(self._background):
            task.cancel()
        for task in list(self._tasks) + list(self._background):
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._tasks.clear()
        self._background.clear()

    async def drain(self) -> None:
        """等所有后台记忆任务跑完（测试和 CLI 退出时用）。"""
        while self._background:
            pending = list(self._background)
            await asyncio.gather(*pending, return_exceptions=True)

    # ------------------------------------------------------------------ #
    # 入站
    # ------------------------------------------------------------------ #

    async def _dispatch(self, message: InboundMessage) -> None:
        lock = self._locks.setdefault(message.session_key, asyncio.Lock())
        async with lock:
            try:
                response = await self.handle(message)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("处理消息失败：{}", message.session_key)
                response = OutboundMessage(
                    channel=message.channel,
                    chat_id=message.chat_id,
                    content="……我这边卡了一下，等我缓过来再说",
                    metadata={"agent": "error"},
                )
            if response is not None:
                await self.bus.publish_outbound(response)

    async def handle(self, message: InboundMessage) -> OutboundMessage | None:
        text = (message.content or "").strip()
        if not text:
            return None

        now = self.clock.now()
        session = self.sessions.get_or_create(message.session_key)
        command = text.lower()

        if command.startswith("/"):
            handled = await self._command(command, text, message, session, now)
            if handled is not None:
                self.memory.note_activity(message.channel, message.chat_id, now)
                return handled

        ctx = TurnContext(
            text=text,
            session_key=message.session_key,
            now=now,
            history=session.history(12),
            memory=self.memory,
            profile=self.profile,
            channel=message.channel,
            chat_id=message.chat_id,
            sender_id=message.sender_id,
        )

        # 先落用户这句：后面无论哪步炸了，至少不会丢话
        session.append("user", text)

        ctx.observations = await self._observe(ctx)
        route = self.router.route(text)
        agent = self.agents.get(route.agent) or self.agents["chat"]
        reply = await agent.handle(ctx)
        if not reply.text:
            reply = AgentReply(text="嗯。", agent=reply.agent)

        session.append("assistant", reply.text)
        self.sessions.save(session)
        self.memory.note_activity(message.channel, message.chat_id, now)
        self._spawn_memory(text, reply.text, now)

        logger.info("[{}] {}", reply.agent, reply.text[:60])
        return OutboundMessage(
            channel=message.channel,
            chat_id=message.chat_id,
            content=reply.text,
            reply_to=message.metadata.get("message_id"),
            metadata={"agent": reply.agent, **(message.metadata or {})},
        )

    async def _observe(self, ctx: TurnContext) -> list[Observation]:
        """所有 Agent 并发旁观，谁发现什么算什么。"""
        jobs = [agent.observe(ctx) for agent in self.agents.values()]
        results = await asyncio.gather(*jobs, return_exceptions=True)
        observations: list[Observation] = []
        for agent, result in zip(self.agents.values(), results):
            if isinstance(result, Exception):
                logger.warning("{} 观察失败：{}", agent.name, result)
                continue
            if result is not None:
                observations.append(result)
        observations.sort(key=lambda item: item.priority, reverse=True)
        return observations

    # ------------------------------------------------------------------ #
    # 命令
    # ------------------------------------------------------------------ #

    async def _command(
        self,
        command: str,
        text: str,
        message: InboundMessage,
        session: Any,
        now: Any,
    ) -> OutboundMessage | None:
        base = command.split()[0]

        if base == "/help":
            return self._direct(message, HELP_TEXT, "help")
        if base == "/new":
            self.sessions.clear(message.session_key)
            return self._direct(message, "行，之前的不提了。", "new")
        if base in ("/me", "/profile"):
            return self._direct(message, await self._memory_report(message, now), "memory")
        if base in ("/today", "/schedule"):
            reply = await self._invoke("schedule", "今天有课吗", message, now)
            return self._direct(message, reply, "schedule")
        if base in ("/habits", "/habit"):
            reply = await self._invoke("habit", "习惯进度怎么样了", message, now)
            return self._direct(message, reply, "habit")
        return None

    async def _invoke(self, agent_name: str, text: str, message: InboundMessage, now: Any) -> str:
        agent = self.agents.get(agent_name)
        if agent is None:
            return "这个功能还没装。"
        ctx = TurnContext(
            text=text,
            session_key=message.session_key,
            now=now,
            history=[],
            memory=self.memory,
            profile=self.profile,
            channel=message.channel,
            chat_id=message.chat_id,
        )
        reply = await agent.handle(ctx)
        return reply.text

    async def _memory_report(self, message: InboundMessage, now: Any) -> str:
        summary = self.memory.read_summary()
        facts = self.memory.recall_facts("", limit=10)
        parts: list[str] = []
        if summary:
            parts.append(summary)
        if facts:
            parts.append("零散事实：\n" + "\n".join(f"- {fact.kind}/{fact.key}：{fact.value}" for fact in facts))
        if not parts:
            return "我对你的了解还是一片空白，多聊几句吧。"
        return "\n\n".join(parts)

    @staticmethod
    def _direct(message: InboundMessage, text: str, agent: str) -> OutboundMessage:
        return OutboundMessage(
            channel=message.channel,
            chat_id=message.chat_id,
            content=text,
            metadata={"agent": agent},
        )

    # ------------------------------------------------------------------ #
    # 主动消息
    # ------------------------------------------------------------------ #

    async def push_proactive(self, scene: ProactiveScene, text: str) -> bool:
        """把主动消息投到最近活跃的会话。没有会话就说明没人在，别发。"""
        activity = self.memory.last_activity()
        if not activity:
            logger.info("没有可投递的会话，跳过主动消息")
            return False
        channel, chat_id, _ = activity

        await self.bus.publish_outbound(
            OutboundMessage(
                channel=channel,
                chat_id=chat_id,
                content=text,
                metadata={"proactive": scene.id, "agent": "proactive"},
            )
        )
        session = self.sessions.get_or_create(f"{channel}:{chat_id}")
        session.append("assistant", text, proactive=True)
        self.sessions.save(session)
        logger.info("[proactive:{}] {}", scene.id, text[:60])
        return True

    # ------------------------------------------------------------------ #
    # 供 CLI / 测试直接用
    # ------------------------------------------------------------------ #

    async def process_text(
        self,
        text: str,
        *,
        channel: str = "cli",
        chat_id: str = "direct",
        sender_id: str = "user",
    ) -> str:
        message = InboundMessage(
            channel=channel, sender_id=sender_id, chat_id=chat_id, content=text
        )
        response = await self.handle(message)
        return response.content if response else ""

    # ------------------------------------------------------------------ #

    def _spawn_memory(self, user_text: str, reply_text: str, now: Any) -> None:
        agent = self.agents.get("memory")
        if agent is None or not agent.enabled:
            return

        async def _work() -> None:
            try:
                await agent.ingest_turn(user_text, reply_text, now)  # type: ignore[attr-defined]
                await agent.compress()  # type: ignore[attr-defined]
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("后台记忆任务失败")

        task = asyncio.create_task(_work())
        self._background.add(task)
        task.add_done_callback(self._background.discard)
