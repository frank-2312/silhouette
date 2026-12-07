"""频道管理：按配置启停 Channel，并把 outbound 队列里的消息路由出去。"""

from __future__ import annotations

import asyncio

from loguru import logger

from silhouette.bus.queue import MessageBus
from silhouette.config.schema import GatewayConfig
from silhouette.gateway.base import BaseChannel


class ChannelManager:
    def __init__(self, config: GatewayConfig, bus: MessageBus):
        self.config = config
        self.bus = bus
        self.channels: dict[str, BaseChannel] = {}
        self._dispatch_task: asyncio.Task | None = None
        self._init_channels()

    def _init_channels(self) -> None:
        if self.config.onebot.enabled:
            try:
                from silhouette.gateway.onebot import OneBotChannel

                self.channels["onebot"] = OneBotChannel(self.config.onebot, self.bus)
                logger.info("OneBot 频道已启用")
            except ImportError as exc:  # pragma: no cover
                logger.warning("OneBot 频道不可用：{}", exc)

        if self.config.onebot_server.enabled:
            try:
                from silhouette.gateway.onebot_server import OneBotServerChannel

                self.channels["onebot_server"] = OneBotServerChannel(
                    self.config.onebot_server, self.bus
                )
                logger.info(
                    "OneBot 服务端已启用（ws://{}:{}，等网关连入）",
                    self.config.onebot_server.host,
                    self.config.onebot_server.port,
                )
            except ImportError as exc:  # pragma: no cover
                logger.warning("OneBot 服务端不可用：{}", exc)

        for name, channel in self.channels.items():
            if getattr(channel.config, "allow_from", None) == []:
                raise SystemExit(
                    f"配置错误：gateway.{name}.allowFrom 为空会拒绝所有消息。"
                    ' 填 ["*"] 或具体账号 id。'
                )

    @property
    def enabled_channels(self) -> list[str]:
        return list(self.channels.keys())

    async def start_all(self) -> None:
        if not self.channels:
            logger.warning("没有启用任何频道，只在 CLI 里能聊")
            return

        self._dispatch_task = asyncio.create_task(self._dispatch_outbound())
        await asyncio.gather(
            *(self._start_one(name, channel) for name, channel in self.channels.items()),
            return_exceptions=True,
        )

    async def _start_one(self, name: str, channel: BaseChannel) -> None:
        try:
            await channel.start()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("频道 {} 启动失败", name)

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
                logger.info("频道 {} 已停止", name)
            except Exception:
                logger.exception("频道 {} 停止失败", name)

    async def _dispatch_outbound(self) -> None:
        while True:
            try:
                message = await self.bus.consume_outbound(timeout=1.0)
            except asyncio.CancelledError:
                break
            if message is None:
                continue
            if message.metadata.get("_progress"):
                continue
            channel = self.channels.get(message.channel)
            if channel is None:
                logger.debug("没有频道 {}，消息丢弃", message.channel)
                continue
            try:
                await channel.send(message)
            except Exception:
                logger.exception("发送到 {} 失败", message.channel)

    def get_channel(self, name: str) -> BaseChannel | None:
        return self.channels.get(name)

    def status(self) -> dict[str, dict[str, bool]]:
        return {
            name: {"enabled": True, "running": channel.is_running}
            for name, channel in self.channels.items()
        }
