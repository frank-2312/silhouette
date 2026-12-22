"""AgentLoop —— 全项目唯一的循环。

刻意**不拆多 Agent**：人格和主动性靠 prompt + 状态机，不靠分工。
拆成五个各管一件事的 Agent（旧 silhouette 那套）会把「一个人」拆成五份语气，
反而更像程序。

这一层负责：
1. 从 bus 收消息、按 session 取历史
2. 拼上下文（system + 历史 + 本轮 runtime 块）
3. 跑工具循环
4. 出站前过人格校验（禁句）、按标记拆成连发短句
5. 存历史、定期整理记忆
"""

from __future__ import annotations

import asyncio
import json
import random
import re
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Awaitable, Callable

from loguru import logger

from silhouette.agent.context import ContextBuilder
from silhouette.agent.persona import guard
from silhouette.agent.tools.base import ToolRegistry
from silhouette.agent.tools.cron import CronTool
from silhouette.agent.tools.health import HealthQueryTool
from silhouette.agent.tools.memory import RememberLoopTool
from silhouette.bus.events import InboundMessage, OutboundMessage
from silhouette.bus.queue import MessageBus
from silhouette.config.schema import Config
from silhouette.health.perception import Perception
from silhouette.health.store import HealthStore
from silhouette.memory.layered import LayeredMemory
from silhouette.proactive.state import StateStore
from silhouette.providers.base import LLMProvider
from silhouette.session.manager import Session, SessionManager
from silhouette.utils import now_cn, split_parts

ProgressFn = Callable[..., Awaitable[None]]

_HELP = (
    "/new  —— 把这段对话收进记忆，重新开始\n"
    "/forget <id> —— 结掉一个待追问的事\n"
    "/help —— 看命令"
)

# 比对「是不是在复读」时忽略空白和标点；模型换个标点不算换了句话
_COMPARE_STRIP = re.compile(r"[\s\u3000，。！？、；：,.!?;:\"'“”‘’（）()\[\]【】《》<>~～·…\-—_|｜]+")
_PROACTIVE_FALLBACK_MOTIVE = (
    "刚才那个念头先放下。换一个完全不同方向、毫不相干的念头，"
    "别重复之前说过的内容或句式。"
)

# 主动消息的发文节奏，每轮随机挑一个。不靠模型自觉——prompt 里只写「最多几条」时，
# 它每次都会规规矩矩凑成两条，反而最假。权重：六成一条、两成半两条、一成半两三条。
_SHAPE_CUES = (
    (0.60, "这次一条就说完，别用 || 拆。"),
    (0.25, "这次可以拆成两条（用 || 隔开），第二条短一点；不想拆就一条。"),
    (0.15, "这次可以连着说两三条（用 || 隔开），想到哪说到哪，别排整齐。"),
)


def pick_shape_cue(rng: random.Random) -> str:
    """按权重掷一次这轮主动消息的『发几条』。"""
    roll = rng.random()
    cumulative = 0.0
    for weight, cue in _SHAPE_CUES:
        cumulative += weight
        if roll <= cumulative:
            return cue
    return _SHAPE_CUES[0][1]


def normalize_for_compare(text: str) -> str:
    return _COMPARE_STRIP.sub("", str(text or "")).lower()


def is_similar_text(a: str, b: str, *, threshold: float = 0.62) -> bool:
    """两句是不是像到算复读：完全相同、包含关系、或字符序列高度相似。"""
    left = normalize_for_compare(a)
    right = normalize_for_compare(b)
    if not left or not right:
        return False
    if left == right:
        return True
    shorter, longer = sorted((left, right), key=len)
    if len(shorter) >= 6 and shorter in longer:
        return True
    if len(shorter) < 4:
        return False
    return SequenceMatcher(None, left, right).ratio() >= threshold


class AgentLoop:
    _TOOL_RESULT_MAX_CHARS = 500

    def __init__(
        self,
        *,
        bus: MessageBus,
        provider: LLMProvider,
        config: Config,
        workspace: Path,
        sessions: SessionManager | None = None,
        memory: LayeredMemory | None = None,
        health_store: HealthStore | None = None,
        perception: Perception | None = None,
        state: StateStore | None = None,
        cron: Any | None = None,
        rng: random.Random | None = None,
    ):
        self.bus = bus
        self.provider = provider
        self.config = config
        self.workspace = Path(workspace).expanduser()
        self.sessions = sessions or SessionManager(self.workspace)
        self.memory = memory or LayeredMemory(self.workspace, config.memory)
        self.health_store = health_store
        self.perception = perception
        self.state = state
        self.cron = cron
        self.rng = rng or random.Random()
        self.context = ContextBuilder(self.workspace, config, self.memory, perception)
        self.tools = ToolRegistry()
        self._register_tools()
        self._running = False
        self._lock = asyncio.Lock()
        self._consolidating: set[str] = set()
        self._consolidation_tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------------ #

    def _register_tools(self) -> None:
        if (
            self.config.tools.enable_health_tool
            and self.config.health.enabled
            and self.perception is not None
        ):
            self.tools.register(HealthQueryTool(self.perception))
        if self.config.tools.enable_memory_tool:
            self.tools.register(RememberLoopTool(self.memory))
        if self.config.tools.enable_cron_tool and self.cron is not None:
            self.tools.register(CronTool(self.cron))

    @staticmethod
    def _strip_think(text: str | None) -> str | None:
        if not text:
            return None
        cleaned = re.sub(r"<think>[\s\S]*?</think>", "", text).strip()
        cleaned = cleaned.strip()
        return cleaned or None

    def split_reply(self, text: str) -> list[str]:
        return split_parts(text, limit=self.config.agents.defaults.reply_parts)

    def _shape_cue(self) -> str:
        return pick_shape_cue(self.rng)

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #

    async def run(self) -> None:
        self._running = True
        logger.info("AgentLoop 已启动")
        while self._running:
            try:
                msg = await asyncio.wait_for(self.bus.consume_inbound(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break
            task = asyncio.create_task(self._dispatch(msg))
            task.add_done_callback(self._log_task_error)

    @staticmethod
    def _log_task_error(task: asyncio.Task) -> None:
        if task.cancelled():
            return
        error = task.exception()
        if error:
            logger.error("处理消息失败：{}", error)

    def stop(self) -> None:
        self._running = False

    async def _dispatch(self, msg: InboundMessage) -> None:
        async with self._lock:  # 单用户，串行；不然两条消息会抢同一个 session
            try:
                response = await self._process_message(msg)
                if response is not None:
                    await self.bus.publish_outbound(response)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("处理 {} 时出错", msg.session_key)

    # ------------------------------------------------------------------ #
    # 对外
    # ------------------------------------------------------------------ #

    async def process_direct(
        self,
        content: str,
        *,
        session_key: str = "cli:direct",
        channel: str = "cli",
        chat_id: str = "direct",
        on_progress: ProgressFn | None = None,
    ) -> str:
        msg = InboundMessage(channel=channel, sender_id="user", chat_id=chat_id, content=content)
        response = await self._process_message(
            msg, session_key=session_key, on_progress=on_progress
        )
        return response.content if response else ""

    async def compose_proactive(
        self,
        *,
        motive: str,
        channel: str,
        chat_id: str,
        now: datetime | None = None,
        fallback_motive: str | None = None,
    ) -> str:
        """主动开口。走同一个 session，所以它是「接着刚才说」，不是新对话。

        防复读：生成后先和最近几条「自己说过的话」比对；太像就换个念头重试一次，
        还像就这一轮不说（不写进历史，免得把模型自己越锁越死）。
        """
        moment = now or now_cn()
        session = self.sessions.get_or_create(f"{channel}:{chat_id}")
        history = session.get_history(max_messages=self.config.agents.defaults.memory_window)
        extra = self.state.context_lines(moment) if self.state else []
        recent_own = self._recent_own_texts(session)

        attempts = [motive]
        retry_motive = fallback_motive or _PROACTIVE_FALLBACK_MOTIVE
        if retry_motive and retry_motive != motive:
            attempts.append(retry_motive)
        elif not fallback_motive:
            attempts.append(_PROACTIVE_FALLBACK_MOTIVE)

        for attempt, current_motive in enumerate(attempts):
            shape = self._shape_cue()
            cue = (
                f"（内心，他看不到）{current_motive}\n\n"
                "现在说一句。不要解释你为什么说，不要写括号动作，不要旁白。"
                f"{shape}不必问他、不必等他回。"
            )
            if attempt > 0:
                cue = (
                    f"（内心，他看不到）{current_motive}\n\n"
                    "上一句想说的和之前说过的太像了，作废。换个完全不同的内容，"
                    "别重复之前提过的东西、句式或措辞。\n\n"
                    "现在说一句。不要解释你为什么说，不要写括号动作，不要旁白。"
                    f"{shape}不必问他、不必等他回。"
                )
            messages = self.context.build_messages(
                history, cue, channel=channel, chat_id=chat_id, extra_lines=extra
            )
            final, _, all_messages = await self._run_agent_loop(messages)
            final = await self._guard(final, messages)
            if not final:
                continue
            if any(is_similar_text(final, old) for old in recent_own):
                logger.info("主动消息和之前说过的太像，换念头重试：{}", final[:40])
                continue
            self._save_turn(session, all_messages, 1 + len(history) + 1)  # 跳过内心 cue
            if session.messages and session.messages[-1].get("role") == "assistant":
                session.messages[-1]["proactive"] = True
            self.sessions.save(session)
            self._maybe_consolidate(session)
            return final
        logger.info("主动消息两次都像复读，这一轮跳过")
        return ""

    @staticmethod
    def _recent_own_texts(session: Session, limit: int = 12) -> list[str]:
        """最近几条自己说过的话（含尚未带标记的旧主动消息），用于防复读。"""
        texts: list[str] = []
        for message in reversed(session.messages):
            if message.get("role") != "assistant":
                continue
            content = str(message.get("content") or "").strip()
            if not content:
                continue
            texts.append(content)
            if len(texts) >= limit:
                break
        return texts

    # ------------------------------------------------------------------ #
    # 主流程
    # ------------------------------------------------------------------ #

    async def _process_message(
        self,
        msg: InboundMessage,
        *,
        session_key: str | None = None,
        on_progress: ProgressFn | None = None,
    ) -> OutboundMessage | None:
        key = session_key or msg.session_key
        session = self.sessions.get_or_create(key)
        # 定时任务要投递回"当前这个会话"，所以工具得知道本轮来自哪个渠道。
        if isinstance(cron_tool := self.tools.get("cron"), CronTool):
            cron_tool.set_context(msg.channel, msg.chat_id)
        text = (msg.content or "").strip()
        if not text:
            return None

        command = text.lower()
        if command == "/help":
            return OutboundMessage(channel=msg.channel, chat_id=msg.chat_id, content=_HELP)
        if command == "/new":
            return await self._reset_session(msg, session)
        if command.startswith("/forget"):
            return self._forget_loop(msg, text)

        now = now_cn()
        # 必须在 note_user_message 之前取——它会把 last_active_at 刷成现在，
        # 那样「你被关掉了三天」永远算不出来。
        extra = self.state.context_lines(now) if self.state else []
        if self.state is not None:
            self.state.note_user_message(now)

        history = session.get_history(max_messages=self.config.agents.defaults.memory_window)
        messages = self.context.build_messages(
            history, text, channel=msg.channel, chat_id=msg.chat_id, extra_lines=extra
        )

        final, _, all_messages = await self._run_agent_loop(messages, on_progress=on_progress)
        final = await self._guard(final, messages)
        if not final:
            return None

        self._save_turn(session, all_messages, 1 + len(history))
        self.sessions.save(session)
        self._maybe_consolidate(session)

        parts = self.split_reply(final)
        logger.info(
            "回复 {}（{} 条）：{}",
            msg.session_key,
            len(parts),
            " / ".join(parts)[:120],
        )
        return OutboundMessage(
            channel=msg.channel,
            chat_id=msg.chat_id,
            content=final,
            parts=parts,
            metadata={
                k: v
                for k, v in (msg.metadata or {}).items()
                if k in {"message_id", "sender_id"}
            },
        )

    async def _reset_session(self, msg: InboundMessage, session: Session) -> OutboundMessage:
        try:
            result = await self.memory.consolidate(
                session,
                self.provider,
                self.config.agents.defaults.model,
                archive_all=True,
            )
            if not result.ok:
                self.memory.append_raw_digest(session)
        except Exception:
            logger.exception("/new 整理失败，改为原样留档")
            self.memory.append_raw_digest(session)
        session.clear()
        self.sessions.save(session)
        return OutboundMessage(channel=msg.channel, chat_id=msg.chat_id, content="行，重新开始。")

    def _forget_loop(self, msg: InboundMessage, text: str) -> OutboundMessage:
        target = text.split(maxsplit=1)[1].strip() if len(text.split(maxsplit=1)) > 1 else ""
        if target and self.memory.loops.resolve(loop_id=target, text=target):
            return OutboundMessage(channel=msg.channel, chat_id=msg.chat_id, content="结掉了。")
        return OutboundMessage(
            channel=msg.channel, chat_id=msg.chat_id, content="没找到这条。用 /forget L3 这种。"
        )

    # ------------------------------------------------------------------ #
    # 工具循环
    # ------------------------------------------------------------------ #

    async def _run_agent_loop(
        self, messages: list[dict[str, Any]], on_progress: ProgressFn | None = None
    ) -> tuple[str | None, list[str], list[dict[str, Any]]]:
        workspace_messages = messages
        tools_used: list[str] = []
        final_content: str | None = None
        iterations = max(1, self.config.agents.defaults.max_tool_iterations)

        for _ in range(iterations):
            response = await self.provider.chat(
                messages=workspace_messages,
                tools=self.tools.get_definitions() or None,
                model=self.config.agents.defaults.model,
            )
            if response.has_tool_calls:
                tool_calls = [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": json.dumps(call.arguments, ensure_ascii=False),
                        },
                    }
                    for call in response.tool_calls
                ]
                workspace_messages = self.context_add_assistant(
                    workspace_messages, response.content, tool_calls
                )
                for call in response.tool_calls:
                    tools_used.append(call.name)
                    logger.info("工具调用：{}({})", call.name, str(call.arguments)[:120])
                    result = await self.tools.execute(call.name, call.arguments)
                    workspace_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.id,
                            "name": call.name,
                            "content": result,
                        }
                    )
                continue

            final_content = self._strip_think(response.content)
            if response.finish_reason == "error":
                logger.error("模型报错：{}", (response.error or "")[:160])
                final_content = None
                break
            workspace_messages = self.context_add_assistant(workspace_messages, final_content)
            break

        return final_content, tools_used, workspace_messages

    @staticmethod
    def context_add_assistant(
        messages: list[dict[str, Any]],
        content: str | None,
        tool_calls: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        message: dict[str, Any] = {"role": "assistant", "content": content}
        if tool_calls:
            message["tool_calls"] = tool_calls
        messages.append(message)
        return messages

    # ------------------------------------------------------------------ #
    # 人格校验
    # ------------------------------------------------------------------ #

    async def _guard(self, text: str | None, messages: list[dict[str, Any]]) -> str:
        draft = (text or "").strip()
        if not draft:
            return ""

        hits = guard.scan(draft)
        if not hits:
            return draft

        logger.info("命中禁句（{}），重写一次", "、".join(hits))
        rewritten = await self._rewrite(draft, hits, messages)
        if rewritten:
            draft = rewritten
            hits = guard.scan(draft)
            if not hits:
                return draft

        cleaned = guard.strip_offending(draft)
        if cleaned:
            logger.warning("重写后仍命中，删句保底：{}", "、".join(guard.scan(draft)))
            return cleaned
        logger.warning("重写后整句都违规，丢弃这一条")
        return ""

    async def _rewrite(
        self, draft: str, hits: list[str], messages: list[dict[str, Any]]
    ) -> str:
        system = messages[0].get("content", "") if messages else ""
        prompt = (
            f"你刚才打算说：\n{draft}\n\n"
            f"{guard.rewrite_note(hits)}\n\n只输出改写后的那句话，不要解释。"
        )
        response = await self.provider.chat(
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            model=self.config.agents.defaults.model,
            temperature=0.8,
        )
        return self._strip_think(response.content) or ""

    # ------------------------------------------------------------------ #
    # 落盘
    # ------------------------------------------------------------------ #

    def _save_turn(self, session: Session, messages: list[dict[str, Any]], skip: int) -> None:
        for message in messages[skip:]:
            entry = dict(message)
            role = entry.get("role")
            content = entry.get("content")
            if role == "assistant" and not content and not entry.get("tool_calls"):
                continue
            if role == "tool" and isinstance(content, str) and len(content) > self._TOOL_RESULT_MAX_CHARS:
                entry["content"] = content[: self._TOOL_RESULT_MAX_CHARS] + "\n…（截断）"
            elif role == "user" and isinstance(content, str):
                stripped = ContextBuilder.strip_runtime(content)
                if not stripped:
                    continue
                entry["content"] = stripped
            entry.setdefault("timestamp", datetime.now().isoformat())
            session.messages.append(entry)
        session.updated_at = datetime.now()

    def _maybe_consolidate(self, session: Session) -> None:
        pending = len(session.messages) - session.last_consolidated
        if pending < self.config.agents.defaults.consolidate_after:
            return
        if session.key in self._consolidating:
            return
        self._consolidating.add(session.key)

        async def _job() -> None:
            try:
                await self.memory.consolidate(
                    session,
                    self.provider,
                    self.config.agents.defaults.model,
                    keep=self.config.agents.defaults.memory_window // 2,
                )
                self.sessions.save(session)
            finally:
                self._consolidating.discard(session.key)
                current = asyncio.current_task()
                if current is not None:
                    self._consolidation_tasks.discard(current)

        task = asyncio.create_task(_job())
        self._consolidation_tasks.add(task)
