"""主动消息：掷骰 + 闸门 + 生成。

闸门全部由代码强制，不靠 prompt：
* 静默时段（默认 22:30–07:30）不发闲聊
* 每日上限（默认 7，目标 4~6）
* 两条之间至少 50 分钟，刚聊完 20 分钟内不冒出来
* ``unanswered`` 只影响语气，不催、不冷战
* ``woke_up`` 可以绕过掷骰，但仍受静默与配额限制
"""

from __future__ import annotations

import asyncio
import random
from datetime import datetime
from typing import TYPE_CHECKING

from loguru import logger

from silhouette.bus.events import OutboundMessage
from silhouette.bus.queue import MessageBus
from silhouette.config.schema import Config
from silhouette.health.store import HealthStore
from silhouette.proactive.state import StateStore
from silhouette.session.manager import SessionManager
from silhouette.utils import now_cn

if TYPE_CHECKING:
    from silhouette.agent.loop import AgentLoop

# 事件能用多久。醒来是「刚刚」，熬夜是「昨晚」——后者留到早上还能用。
_FRESH_HOURS = {"woke_up": 3, "still_awake": 10, "goal_reached": 6}

_MOTIVES = {
    "woke_up": "他刚醒了——手环刚从一动不动变成有步数。说一句，别像问候，像你刚好在。",
    "still_awake": (
        "他昨晚到凌晨还没睡（手环那会儿还有心率）。别提具体时间，也别劝他睡，"
        "可以损他一句，或者只是提一嘴。说完就放下，不问他。"
    ),
    "goal_reached": "他今天步数达标了。你可以损他一句，或者装作没看见。",
    "idle": (
        "你心里冒出个念头。随口说一句——可以跟他完全无关（突然想到的事、"
        "看不顺眼的小事、没头没尾的判断）。不要问他任何问题，不要指望他回，"
        "也不要用这句话把他钓出来。"
    ),
}

# 和刚说过的话撞车时，换一个方向重生成；再撞就跳过这一轮
_ALT_MOTIVES = {
    "woke_up": "换个跟起床无关的念头：随口说一件自己的小事，别用问候语，也别重复之前说过的内容。",
    "still_awake": "换个跟熬夜无关的念头：说点别的、完全不相干的事，别重复之前说过的内容。",
    "goal_reached": "说点跟步数无关的、你自己的念头，别重复之前说过的内容。",
    "idle": (
        "刚才那个念头先放下。换一个完全不相干的方向——另一件事、另一种情绪，"
        "别重复之前说过的内容、物件或句式。"
    ),
}


class ProactiveService:
    def __init__(
        self,
        config: Config,
        state: StateStore,
        agent: "AgentLoop",
        bus: MessageBus,
        sessions: SessionManager,
        health: HealthStore | None = None,
        *,
        rng: random.Random | None = None,
        now_fn=now_cn,
    ):
        self.config = config
        self.state = state
        self.agent = agent
        self.bus = bus
        self.sessions = sessions
        self.health = health
        self.rng = rng or random.Random()
        self.now_fn = now_fn
        self._stop = asyncio.Event()
        self._target: tuple[str, str] | None = None
        self.sent_total = 0

    # ------------------------------------------------------------------ #

    def pick_target(self) -> tuple[str, str] | None:
        """投递目标：最近活跃的非 CLI 会话。没有就说明还没人跟它说过话。"""
        if self._target:
            return self._target
        for item in self.sessions.list_sessions():
            key = item.get("key") or ""
            if ":" not in key:
                continue
            channel, chat_id = key.split(":", 1)
            if channel in {"cli", "system"} or not chat_id:
                continue
            self._target = (channel, chat_id)
            return self._target
        return None

    def _next_delay(self) -> float:
        low = max(1, self.config.proactive.tick_min_minutes) * 60
        high = max(low, self.config.proactive.tick_max_minutes * 60)
        return self.rng.uniform(low, high)

    async def run(self) -> None:
        if not self.config.proactive.enabled:
            logger.info("主动消息已关闭")
            return
        logger.info(
            "主动消息已启动（{}~{} 分钟掷一次，上限 {} 条/天）",
            self.config.proactive.tick_min_minutes,
            self.config.proactive.tick_max_minutes,
            self.config.proactive.daily_cap,
        )
        while not self._stop.is_set():
            delay = self._next_delay()
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=delay)
                break
            except asyncio.TimeoutError:
                pass
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("主动消息出错（不退出）")

    def stop(self) -> None:
        self._stop.set()

    # ------------------------------------------------------------------ #

    async def tick(self, moment: datetime | None = None) -> bool:
        now = moment or self.now_fn()
        if not self.config.proactive.enabled:
            return False

        self.state.evolve(now)
        self.state.note_active(now)  # 进程在跑 = 它醒着；停机 gap 才有意义
        target = self.pick_target()
        if target is None:
            return False

        policy = self.config.proactive
        event = self._next_event()
        kind = "idle"

        fresh_hours = _FRESH_HOURS.get(event.kind, 3) if event is not None else 3
        if event is not None and now.timestamp() - event.data_at > fresh_hours * 3600:
            # 太旧了，现在说「你刚醒」只会穿帮
            if self.health is not None:
                self.health.mark_consumed(event.id)
            event = None

        if event is not None and event.high:
            quiet_ok = not self.state.quiet(now) or (
                event.kind == "woke_up" and policy.allow_wake_quote
            )
            if not quiet_ok or self._gates_fail(now, bypass=True):
                return False
            kind = event.kind
        else:
            if self._gates_fail(now, bypass=False):
                return False
            probability = self.state.probability(now)
            roll = self.rng.random()
            if roll > probability:
                logger.debug("掷骰未中：p={:.2f} roll={:.2f}", probability, roll)
                return False
            if event is not None:
                kind = event.kind

        motive = _MOTIVES.get(kind, _MOTIVES["idle"])
        text = await self.agent.compose_proactive(
            motive=motive,
            fallback_motive=_ALT_MOTIVES.get(kind, _ALT_MOTIVES["idle"]),
            channel=target[0],
            chat_id=target[1],
            now=now,
        )
        if not text:
            logger.info("主动消息本轮跳过（没有新话可说或生成失败）")
            return False

        parts = self.agent.split_reply(text)
        await self.bus.publish_outbound(
            OutboundMessage(
                channel=target[0],
                chat_id=target[1],
                content=text,
                parts=parts,
                metadata={"_proactive": True, "event": kind},
            )
        )
        self.state.note_proactive(now)
        self.sent_total += 1
        if self.health is not None and event is not None:
            self.health.mark_consumed(event.id)
        logger.info("主动消息已发（{}）：{}", kind, text[:40].replace("\n", " "))
        return True

    # ------------------------------------------------------------------ #

    def _next_event(self):
        if self.health is None:
            return None
        events = self.health.pending_events(limit=3)
        return events[0] if events else None

    def _gates_fail(self, now: datetime, *, bypass: bool) -> bool:
        """True = 这一条不能发。"""
        policy = self.config.proactive
        self.state.reset_daily(now)

        if self.state.state.sent_today >= policy.daily_cap:
            logger.debug("今日主动消息已达上限 {} 条", policy.daily_cap)
            return True

        if not bypass and self.state.quiet(now):
            return True

        last_proactive = self.state.gap_since("last_proactive_at", now)
        if last_proactive is not None and last_proactive < policy.min_gap_minutes * 60:
            return True

        last_user = self.state.gap_since("last_user_msg_at", now)
        if last_user is not None and last_user < policy.quiet_after_chat_minutes * 60:
            return True

        return False
