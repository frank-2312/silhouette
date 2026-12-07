"""渠道管理：初始化、启停、出站分发。

本项目只保留 OneBot 一条渠道（QQ 个人号 + NapCat）。别的渠道不是不能加，
只是每条渠道都有自己的节奏参数，加进来会稀释「像人」这件事。
"""

from __future__ import annotations

import asyncio
from typing import Any

from loguru import logger

from silhouette.bus.events import OutboundMessage
from silhouette.bus.queue import MessageBus
from silhouette.channels.base import BaseChannel
from silhouette.config.schema import Config


class ChannelManager:
    def __init__(self, config: Config, bus: MessageBus):
        self.config = config
        self.bus = bus
        self.channels: dict[str, BaseChannel] = {}
        self._dispatch_task: asyncio.Task | None = None
        self._init_channels()

    def _init_channels(self) -> None:
        if self.config.channels.onebot.enabled:
            from silhouette.channels.onebot.channel import OneBotChannel

            onebot = self.config.channels.onebot
            if not onebot.ws_url or not onebot.http_url:
                raise SystemExit(
                    "OneBot 已启用但 wsUrl/httpUrl 为空。正向 WS 需要两个都填：\n"
                    "  wsUrl  = NapCat 的 WebSocket 服务器地址（默认 ws://127.0.0.1:3001）\n"
                    "  httpUrl= NapCat 的 HTTP 服务器地址（默认 http://127.0.0.1:3000）"
                )
            self.channels["onebot"] = OneBotChannel(onebot, self.bus)
            logger.info("OneBot 渠道已启用")
        self._validate_allow_from()

    def _validate_allow_from(self) -> None:
        for name, channel in self.channels.items():
            if getattr(channel.config, "allow_from", None) == []:
                raise SystemExit(
                    f'"{name}" 的 allowFrom 是空列表，会拒绝所有人。'
                    f'填你自己的 QQ 号，或用 ["*"]（不推荐：这个 bot 会记住私事）。'
                )

    async def _start_channel(self, name: str, channel: BaseChannel) -> None:
        try:
            await channel.start()
        except Exception as exc:
            logger.error("渠道 {} 启动失败：{}", name, exc)

    async def start_all(self) -> None:
        if not self.channels:
            logger.warning("没有启用任何渠道，只能 CLI 对话")
            return
        self._dispatch_task = asyncio.create_task(self._dispatch_outbound())
        tasks = [
            asyncio.create_task(self._start_channel(name, channel))
            for name, channel in self.channels.items()
        ]
        await asyncio.gather(*tasks, return_exceptions=True)

    async def stop_all(self) -> None:
        if self._dispatch_task:
            self._dispatch_task.cancel()
            try:
                await self._dispatch_task
            except asyncio.CancelledError:
                pass
            self._dispatch_task = None
        for name, channel in self.channels.items():
            try:
                await channel.stop()
                logger.info("渠道 {} 已停止", name)
            except Exception as exc:
                logger.error("停止渠道 {} 出错：{}", name, exc)

    async def _dispatch_outbound(self) -> None:
        logger.info("出站分发已启动")
        while True:
            try:
                msg = await asyncio.wait_for(self.bus.consume_outbound(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break

            if msg.metadata.get("_progress"):
                if msg.metadata.get("_tool_hint") and not self.config.channels.send_tool_hints:
                    continue
                if not msg.metadata.get("_tool_hint") and not self.config.channels.send_progress:
                    continue

            channel = self.channels.get(msg.channel)
            if channel is None:
                logger.warning("出站消息的渠道不存在：{}", msg.channel)
                continue
            try:
                await channel.send(msg)
            except Exception as exc:
                logger.error("发往 {} 失败：{}", msg.channel, exc)

    def get_channel(self, name: str) -> BaseChannel | None:
        return self.channels.get(name)

    def get_status(self) -> dict[str, Any]:
        return {
            name: {"enabled": True, "running": channel.is_running}
            for name, channel in self.channels.items()
        }

    @property
    def enabled_channels(self) -> list[str]:
        return list(self.channels)

    def outbound(self, msg: OutboundMessage) -> None:
        """同步上下文里塞一条出站消息（不 await 队列）。"""
        self.bus.outbound.put_nowait(msg)
