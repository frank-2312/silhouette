"""渠道基类。

渠道只做三件事：把平台事件翻译成 ``InboundMessage``、把 ``OutboundMessage``
发出去、过滤不该理的人。它不知道 Agent、记忆、手环的存在。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from loguru import logger

from silhouette.bus.events import InboundMessage, OutboundMessage
from silhouette.bus.queue import MessageBus


class BaseChannel(ABC):
    name: str = "base"

    def __init__(self, config: Any, bus: MessageBus):
        self.config = config
        self.bus = bus
        self._running = False

    @abstractmethod
    async def start(self) -> None:
        """长驻协程：连上平台、收消息、调用 ``_handle_message``。"""

    @abstractmethod
    async def stop(self) -> None:
        """断开并清理。"""

    @abstractmethod
    async def send(self, msg: OutboundMessage) -> None:
        """把一条回复发出去。"""

    def is_allowed(self, sender_id: str) -> bool:
        """空列表 = 拒绝所有人；``"*"`` = 接受所有人。"""
        allow_list = getattr(self.config, "allow_from", []) or []
        if not allow_list:
            logger.warning("{}: allowFrom 为空，拒绝所有消息", self.name)
            return False
        if "*" in allow_list:
            return True
        return str(sender_id) in {str(item) for item in allow_list}

    async def _handle_message(
        self,
        sender_id: str,
        chat_id: str,
        content: str,
        metadata: dict[str, Any] | None = None,
        session_key: str | None = None,
        media: list[str] | None = None,
    ) -> None:
        if not self.is_allowed(sender_id):
            logger.warning("{}: 拒绝 {}，请把它加进 allowFrom", self.name, sender_id)
            return
        await self.bus.publish_inbound(
            InboundMessage(
                channel=self.name,
                sender_id=str(sender_id),
                chat_id=str(chat_id),
                content=content,
                media=media or [],
                metadata=metadata or {},
                session_key_override=session_key,
            )
        )

    @property
    def is_running(self) -> bool:
        return self._running
