"""主动消息调度器。

和 cron 的区别就一点：**不保证发**。

每个场景进时间窗时掷一次骰子（结果当天持久化，否则每分钟重掷必然变成必发），
掷中了也只是定一个窗内的随机时刻。到点后还要过一串闸门：今天总数、场景冷却、
全局间隔、刚聊完的静默期、用户是否真的很久没出现。全过了才让 ProactiveAgent
写一句话。
"""

from __future__ import annotations

import asyncio
import random
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from loguru import logger

from silhouette.clock import Clock
from silhouette.config.schema import ProactiveConfig, ProactiveScene
from silhouette.memory.store import MemoryStore

if TYPE_CHECKING:
    from silhouette.orchestrator.core import Orchestrator

_ATTEMPT_KEY = "proactive_attempts"
MAX_ATTEMPTS = 3


class ProactiveScheduler:
    def __init__(
        self,
        config: ProactiveConfig,
        orchestrator: "Orchestrator",
        memory: MemoryStore,
        clock: Clock | None = None,
        rng: random.Random | None = None,
    ):
        self.config = config
        self.orchestrator = orchestrator
        self.memory = memory
        self.clock = clock or Clock()
        self.rng = rng or random.Random()
        self._stop = asyncio.Event()

    # ------------------------------------------------------------------ #

    async def run(self) -> None:
        if not self.config.enabled:
            logger.info("主动消息已关闭")
            return
        self._warn_timezone()
        logger.info(
            "主动消息已启动（{} 个场景，每 {}s 检查一次）",
            len(self.config.scenes),
            self.config.tick_seconds,
        )
        while not self._stop.is_set():
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("主动消息调度出错")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=max(5, self.config.tick_seconds))
            except asyncio.TimeoutError:
                continue

    @staticmethod
    def _warn_timezone() -> None:
        """时间窗按本地时间算，服务器默认 UTC 会整体偏 8 小时。"""
        offset = datetime.now().astimezone().utcoffset()
        if offset == timedelta(0):
            logger.warning(
                "当前时区是 UTC，但主动消息按本地时间判断时间窗——22:00 会变成北京时间早上 6 点。"
                "请设置 TZ=Asia/Shanghai（或 timedatectl set-timezone Asia/Shanghai）"
            )

    def stop(self) -> None:
        self._stop.set()

    # ------------------------------------------------------------------ #

    async def tick(self, now: datetime | None = None) -> list[str]:
        """检查所有场景，返回本轮真正发出去的场景 id。"""
        if not self.config.enabled:
            return []
        moment = now or self.clock.now()
        # 没有活跃会话就没有投递目标。这里先拦一道，否则 compose 会先调一次模型，
        # 然后 push 失败，下个 tick 再来一遍——窗口一小时就是 60 次白调用。
        if self.memory.last_activity() is None:
            return []
        fired: list[str] = []
        for scene in self.config.scenes:
            if await self._consider(scene, moment):
                fired.append(scene.id)
        return fired

    async def _consider(self, scene: ProactiveScene, now: datetime) -> bool:
        if not scene.enabled:
            return False
        if not scene.allows_day(now.weekday()):
            return False
        if not scene.window.contains(now.time()):
            return False

        day = now.date()
        state = self.memory.proactive_state(scene.id, day)
        if state is None:
            decided = self.rng.random() < scene.probability
            fire_at = self._pick_fire_time(scene, now) if decided else None
            self.memory.save_proactive_decision(scene.id, day, decided, fire_at)
            if decided:
                logger.debug("{} 今天掷中了，计划 {} 发", scene.id, fire_at)
            return False  # 掷骰这轮不发，等下一个 tick

        if not state.get("decided") or state.get("fired"):
            return False
        if not self._due(state.get("fire_at"), now):
            return False
        if not self._gates_pass(scene, now):
            return False

        text = await self._compose(scene, now)
        if not text:
            return False
        if not await self.orchestrator.push_proactive(scene, text):
            return False

        self.memory.mark_proactive_fired(scene.id, day)
        return True

    def _due(self, fire_at: str | None, now: datetime) -> bool:
        if not fire_at:
            return False
        try:
            return now >= datetime.fromisoformat(fire_at)
        except ValueError:
            return False

    def _pick_fire_time(self, scene: ProactiveScene, now: datetime) -> datetime | None:
        """在窗口剩余时间里随机挑一个时刻，而不是整点报时。"""
        end = datetime.combine(now.date(), scene.window.end_time)
        if end <= now:
            if scene.window.start_time > scene.window.end_time:  # 跨零点，算到明天
                end = datetime.combine(now.date() + timedelta(days=1), scene.window.end_time)
            else:
                return None
        span = (end - now).total_seconds()
        if span <= 60:
            return now + timedelta(seconds=10)
        return now + timedelta(seconds=self.rng.uniform(60, span))

    def _gates_pass(self, scene: ProactiveScene, now: datetime) -> bool:
        day = now.date()
        if self.memory.proactive_sent_on(day) >= self.config.max_per_day:
            return False

        last_any = self.memory.last_proactive_at()
        if last_any and now - last_any < timedelta(hours=scene.min_gap_hours):
            return False

        last_scene = self.memory.scene_last_fired(scene.id)
        if last_scene and now - last_scene < timedelta(hours=scene.cooldown_hours):
            return False

        last_user = self.memory.last_user_message_at()
        if last_user and now - last_user < timedelta(minutes=scene.quiet_after_chat_minutes):
            return False

        if scene.min_absence_days > 0:
            if last_user is None:
                return True
            if now - last_user < timedelta(days=scene.min_absence_days):
                return False
        return True

    async def _compose(self, scene: ProactiveScene, now: datetime) -> str | None:
        agent = self.orchestrator.agents.get("proactive")
        if agent is None:
            return None
        key = f"{_ATTEMPT_KEY}:{scene.id}:{now.date().isoformat()}"
        attempts = int(self.memory.get_kv(key, "0") or 0)
        if attempts >= MAX_ATTEMPTS:
            return None

        text = await agent.compose(scene, now)  # type: ignore[attr-defined]
        if not text or len(text.strip()) < 2:
            self.memory.set_kv(key, str(attempts + 1))
            logger.debug("{} 生成失败（{}/{}）", scene.id, attempts + 1, MAX_ATTEMPTS)
            return None
        return text


def default_scenes() -> list[ProactiveScene]:
    """兜底场景，正常情况下 profile.json 会覆盖它。"""
    return [
        ProactiveScene(id="evening", name="晚间查岗", window={"start": "22:00", "end": "23:00"}),
        ProactiveScene(id="afternoon", name="午后闲聊", window={"start": "15:00", "end": "16:30"}),
    ]
