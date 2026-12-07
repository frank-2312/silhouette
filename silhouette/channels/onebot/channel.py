"""OneBot 11 频道（NapCat / Lagrange 等实现）。

入站走 forward WS，出站走 HTTP，因此一边断开不会拖垮另一边。
"""

from __future__ import annotations

import asyncio
import random
from collections import deque
from typing import Any

from loguru import logger

from silhouette.bus.events import OutboundMessage
from silhouette.bus.queue import MessageBus
from silhouette.channels.base import BaseChannel
from silhouette.channels.onebot.client import OneBotClient, OneBotError, OneBotRateLimitError
from silhouette.channels.onebot.protocol import (
    GROUP,
    PRIVATE,
    decode_chat_id,
    detect_at_me,
    encode_chat_id,
    extract_media,
    normalize_message,
    segments_to_text,
)
from silhouette.channels.onebot.sender import OutboundSender
from silhouette.config.schema import OneBotConfig

_SEEN_LIMIT = 2000


class OneBotChannel(BaseChannel):
    name = "onebot"

    def __init__(self, config: OneBotConfig, bus: MessageBus):
        super().__init__(config, bus)
        self.config: OneBotConfig = config
        self._client = OneBotClient(config, on_event=self._on_event)
        self._sender = OutboundSender(self._client, config)
        self._seen: deque[str] = deque(maxlen=_SEEN_LIMIT)
        self._send_tasks: set[asyncio.Task] = set()
        self._stop_event = asyncio.Event()
        self._rng = random.Random()

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #

    async def start(self) -> None:
        if not self.config.ws_url or not self.config.http_url:
            logger.error("OneBot wsUrl/httpUrl 未配置，频道不启动")
            return

        self._running = True
        logger.info("OneBot 启动中（ws={}, http={}）", self.config.ws_url, self.config.http_url)
        await self._client.start()
        await self._stop_event.wait()

    async def stop(self) -> None:
        self._running = False
        self._stop_event.set()

        for task in list(self._send_tasks):
            task.cancel()
        if self._send_tasks:
            await asyncio.gather(*self._send_tasks, return_exceptions=True)
        self._send_tasks.clear()

        await self._client.stop()
        logger.info("OneBot 已停止")

    # ------------------------------------------------------------------ #
    # 出站
    # ------------------------------------------------------------------ #

    async def send(self, msg: OutboundMessage) -> None:
        if msg.metadata.get("_progress") and not self.config.send_progress:
            return

        # 连发短句：parts 是模型自己标的断点，没标就当一条发
        parts = [part.strip() for part in (msg.parts or []) if part and part.strip()]
        content = (msg.content or "").strip()
        if not parts and not content:
            return
        if not parts:
            parts = [content]

        try:
            decode_chat_id(msg.chat_id)
        except ValueError:
            logger.error("OneBot 无法路由，chat_id 非法：{}", msg.chat_id)
            return

        reply_to = self._quote_target(msg)
        at_user = msg.metadata.get("sender_id") if self.config.at_sender else None

        # 分段发送要 sleep 好几秒，不能阻塞共享的 dispatch 循环
        task = asyncio.create_task(
            self._deliver(msg.chat_id, parts, reply_to, at_user),
            name=f"onebot-send-{msg.chat_id}",
        )
        self._send_tasks.add(task)
        task.add_done_callback(self._send_tasks.discard)

    def _quote_target(self, msg: OutboundMessage) -> str | int | None:
        try:
            kind, _ = decode_chat_id(msg.chat_id)
        except ValueError:
            return None
        enabled = (
            self.config.reply_to_private if kind == PRIVATE else self.config.reply_to_message
        )
        if not enabled:
            return None
        return msg.reply_to or msg.metadata.get("message_id")

    def _part_gap(self) -> float:
        low = max(0, int(self.config.part_min_gap_ms or 0)) / 1000.0
        high = max(low, int(self.config.part_max_gap_ms or 0) / 1000.0)
        return self._rng.uniform(low, high) if high > 0 else 0.0

    async def _deliver(
        self,
        chat_id: str,
        parts: list[str],
        reply_to: str | int | None,
        at_user: str | int | None,
    ) -> None:
        for index, part in enumerate(parts):
            if index:
                await asyncio.sleep(self._part_gap())
            try:
                await self._sender.send_text(
                    chat_id,
                    part,
                    # 引用和 @ 只挂第一条
                    reply_to=reply_to if index == 0 else None,
                    at_user=at_user if index == 0 else None,
                )
            except OneBotRateLimitError as exc:
                logger.warning("OneBot 本地限流，跳过：{}", exc)
                continue
            except OneBotError as exc:
                logger.error("OneBot 发送失败 {}：{}", chat_id, exc)
                continue
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("OneBot 发送时未预期异常 {}", chat_id)

    # ------------------------------------------------------------------ #
    # 入站
    # ------------------------------------------------------------------ #

    async def _on_event(self, event: dict[str, Any]) -> None:
        post_type = event.get("post_type")
        if post_type in ("message", "message_sent"):
            await self._on_message(event)
        elif post_type == "notice":
            self._on_notice(event)

    async def _on_message(self, event: dict[str, Any]) -> None:
        sender_id = str(event.get("user_id") or "")
        self_id = self._client.self_id

        if self_id and sender_id and sender_id == self_id:
            return

        message_id = event.get("message_id")
        if message_id is not None:
            seen_key = f"{self_id}:{message_id}"
            if seen_key in self._seen:
                return
            self._seen.append(seen_key)

        message_type = event.get("message_type")
        if message_type == "group" and event.get("group_id") is not None:
            kind, target = GROUP, str(event["group_id"])
        elif message_type == "private" and sender_id:
            kind, target = PRIVATE, sender_id
        else:
            return

        segments, raw = normalize_message(event.get("message"))
        text = segments_to_text(segments) or str(event.get("raw_message") or raw or "").strip()
        if not text:
            return

        at_me = detect_at_me(
            segments,
            text,
            self_id=self_id,
            self_nickname=self._client.self_nickname,
            bot_name=self.config.bot_name,
        )
        if not self._accept(kind, target, sender_id, at_me):
            return

        sender = event.get("sender") or {}
        sender_name = str(sender.get("card") or sender.get("nickname") or sender_id)

        await self._handle_message(
            sender_id=sender_id,
            chat_id=encode_chat_id(kind, target),
            content=text,
            metadata={
                "message_id": message_id,
                "sender_id": sender_id,
                "sender_name": sender_name,
                "at_me": at_me,
                # 这些 URL 一小时就过期，不是本地文件，别塞进 media
                "onebot_media": extract_media(segments),
            },
        )

    def _on_notice(self, event: dict[str, Any]) -> None:
        notice_type = event.get("notice_type")
        if notice_type == "group_ban":
            duration = event.get("duration") or 0
            target = str(event.get("user_id") or "")
            if target and target == self._client.self_id:
                logger.warning(
                    "OneBot 在群 {} 被{}（{}s）",
                    event.get("group_id"),
                    "解除禁言" if not duration else "禁言",
                    duration,
                )

    def _accept(self, kind: str, target: str, sender_id: str, at_me: bool) -> bool:
        if not self.is_allowed(sender_id):
            logger.warning("OneBot 拒绝发送者 {}，请加入 allowFrom", sender_id)
            return False

        if kind == PRIVATE:
            return True

        deny = {str(item) for item in self.config.group_deny_from}
        if target in deny:
            return False
        allow = {str(item) for item in self.config.group_allow_from}
        if allow and target not in allow:
            return False
        if self.config.group_policy == "mention" and not at_me:
            return False
        return True
