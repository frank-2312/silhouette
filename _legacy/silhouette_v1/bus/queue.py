"""去耦用的异步消息总线。

Gateway 往 inbound 里塞，Orchestrator 从 inbound 取；Orchestrator 往
outbound 里塞，Gateway 从 outbound 取。中间没有任何直接引用。
"""

from __future__ import annotations

import asyncio

from silhouette.bus.events import InboundMessage, OutboundMessage


class MessageBus:
    def __init__(self, inbound_maxsize: int = 0, outbound_maxsize: int = 0):
        self.inbound: asyncio.Queue[InboundMessage] = asyncio.Queue(maxsize=inbound_maxsize)
        self.outbound: asyncio.Queue[OutboundMessage] = asyncio.Queue(maxsize=outbound_maxsize)

    async def publish_inbound(self, msg: InboundMessage) -> None:
        await self.inbound.put(msg)

    async def consume_inbound(self, timeout: float | None = None) -> InboundMessage | None:
        if timeout is None:
            return await self.inbound.get()
        try:
            return await asyncio.wait_for(self.inbound.get(), timeout=timeout)
        except asyncio.TimeoutError:
            return None

    async def publish_outbound(self, msg: OutboundMessage) -> None:
        await self.outbound.put(msg)

    async def consume_outbound(self, timeout: float | None = None) -> OutboundMessage | None:
        if timeout is None:
            return await self.outbound.get()
        try:
            return await asyncio.wait_for(self.outbound.get(), timeout=timeout)
        except asyncio.TimeoutError:
            return None

    @property
    def pending_inbound(self) -> int:
        return self.inbound.qsize()

    @property
    def pending_outbound(self) -> int:
        return self.outbound.qsize()
