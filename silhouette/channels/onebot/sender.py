"""出站纪律：限速、节奏、去重。

所有消息都必须走这里。理由很朴素：让人一眼看出是机器人的，往往不是内容，
而是"一秒三条、每条都带句号"。
"""

from __future__ import annotations

import asyncio
import random
import time
from collections import deque

from loguru import logger

from silhouette.channels.onebot.client import OneBotClient, OneBotRateLimitError
from silhouette.channels.onebot.protocol import (
    build_text_segments,
    decode_chat_id,
    md_to_plain,
    split_text,
)
from silhouette.config.schema import OneBotConfig

_MINUTE = 60.0
_HOUR = 3600.0


class OutboundSender:
    def __init__(self, client: OneBotClient, config: OneBotConfig, rng: random.Random | None = None):
        self._client = client
        self._config = config
        self._rng = rng or random.Random()
        self._hits: dict[str, deque[float]] = {}
        self._sent: dict[tuple[str, str], float] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._marks = 0

    def _lock(self, chat_id: str) -> asyncio.Lock:
        lock = self._locks.get(chat_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[chat_id] = lock
        return lock

    def _check_rate(self, chat_id: str) -> None:
        max_minute = max(1, int(self._config.max_per_minute or 1))
        max_hour = max(1, int(self._config.max_per_hour or 1))
        now = time.monotonic()

        hits = self._hits.setdefault(chat_id, deque())
        while hits and now - hits[0] > _HOUR:
            hits.popleft()
        if sum(1 for stamp in hits if now - stamp < _MINUTE) >= max_minute:
            raise OneBotRateLimitError(f"{chat_id} 每分钟最多 {max_minute} 条")
        if len(hits) >= max_hour:
            raise OneBotRateLimitError(f"{chat_id} 每小时最多 {max_hour} 条")
        hits.append(now)

    def _is_duplicate(self, chat_id: str, text: str) -> bool:
        window = max(0, int(self._config.dedupe_window_ms or 0)) / 1000.0
        if window <= 0:
            return False
        key = (chat_id, text)
        stamp = self._sent.get(key)
        if stamp is None:
            return False
        if time.monotonic() - stamp < window:
            return True
        self._sent.pop(key, None)
        return False

    def _mark_sent(self, chat_id: str, text: str) -> None:
        self._sent[(chat_id, text)] = time.monotonic()
        self._marks += 1
        if self._marks % 200 == 0:
            cutoff = time.monotonic() - max(1.0, int(self._config.dedupe_window_ms or 0) / 1000.0)
            for key, stamp in list(self._sent.items()):
                if stamp < cutoff:
                    self._sent.pop(key, None)

    def _gap(self, text: str) -> float:
        low = max(0, int(self._config.min_gap_ms or 0)) / 1000.0
        high = max(low, int(self._config.max_gap_ms or 0) / 1000.0)
        if high <= 0:
            return 0.0
        by_length = min(6.0, len(text) * 0.02)
        return min(12.0, self._rng.uniform(low, high) * 0.5 + by_length * 0.5)

    async def send_text(
        self,
        chat_id: str,
        text: str,
        *,
        reply_to: str | int | None = None,
        at_user: str | int | None = None,
    ) -> int:
        kind, target = decode_chat_id(chat_id)
        plain = md_to_plain(text)
        if not plain:
            return 0

        parts = split_text(plain, self._config.split_limit)
        delivered = 0
        async with self._lock(chat_id):
            for index, part in enumerate(parts):
                self._check_rate(chat_id)
                if index:
                    gap = self._gap(part)
                    if gap > 0:
                        await asyncio.sleep(gap)
                if self._is_duplicate(chat_id, part):
                    logger.debug("跳过重复文本：{}", part[:30])
                    continue
                segments = build_text_segments(
                    part,
                    # 引用和 @ 只挂第一条，否则同一个消息被引用两次
                    reply_to=reply_to if index == 0 else None,
                    at_user=at_user if (index == 0 and self._config.at_sender) else None,
                )
                await self._client.send_segments(kind, target, segments)
                self._mark_sent(chat_id, part)
                delivered += 1
        return delivered

    def forget(self, chat_id: str) -> None:
        self._hits.pop(chat_id, None)
        self._locks.pop(chat_id, None)
        for key in [key for key in self._sent if key[0] == chat_id]:
            self._sent.pop(key, None)
