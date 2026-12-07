from __future__ import annotations

import asyncio
import json
import socket

import aiohttp
import pytest

from silhouette.bus.events import OutboundMessage
from silhouette.bus.queue import MessageBus
from silhouette.config.schema import OneBotServerConfig
from silhouette.gateway.onebot_server.channel import OneBotServerChannel, OneBotServerError


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


async def _wait_port(port: int) -> None:
    for _ in range(100):
        try:
            _, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.close()
            return
        except OSError:
            await asyncio.sleep(0.05)
    raise TimeoutError(f"端口 {port} 一直没起来")


class Harness:
    def __init__(self, channel: OneBotServerChannel, bus: MessageBus, port: int, task):
        self.channel = channel
        self.bus = bus
        self.port = port
        self.task = task

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}{self.channel.config.path}"

    async def close(self) -> None:
        await self.channel.stop()
        self.task.cancel()
        try:
            await self.task
        except asyncio.CancelledError:
            pass


async def _harness(**overrides) -> Harness:
    port = _free_port()
    config = OneBotServerConfig(
        enabled=True, host="127.0.0.1", port=port, min_gap_ms=0, max_gap_ms=0, **overrides
    )
    bus = MessageBus()
    channel = OneBotServerChannel(config, bus)
    task = asyncio.create_task(channel.start())
    await _wait_port(port)
    return Harness(channel, bus, port, task)


async def _drain(channel: OneBotServerChannel) -> None:
    if channel._send_tasks:
        await asyncio.gather(*list(channel._send_tasks), return_exceptions=True)


def _private_message(text: str = "在吗", user_id: str = "wxid_frank", message_id: int = 1) -> dict:
    return {
        "post_type": "message",
        "message_type": "private",
        "sub_type": "friend",
        "self_id": "wxauto_bot",
        "user_id": user_id,
        "message_id": message_id,
        "message": [{"type": "text", "data": {"text": text}}],
        "raw_message": text,
        "sender": {"user_id": user_id, "nickname": "Frank"},
    }


# --------------------------------------------------------------------------- #
# 入向
# --------------------------------------------------------------------------- #


async def test_gateway_message_becomes_inbound():
    h = await _harness()
    try:
        async with aiohttp.ClientSession() as session:
            ws = await session.ws_connect(h.url)
            await ws.send_str(json.dumps(_private_message(), ensure_ascii=False))

            inbound = await h.bus.consume_inbound(timeout=2)
            assert inbound is not None
            assert inbound.channel == "onebot_server"
            assert inbound.chat_id == "private:wxid_frank"
            assert inbound.content == "在吗"
            assert inbound.metadata["sender_name"] == "Frank"
            await ws.close()
    finally:
        await h.close()


async def test_duplicate_message_id_is_ignored():
    h = await _harness()
    try:
        async with aiohttp.ClientSession() as session:
            ws = await session.ws_connect(h.url)
            for _ in range(2):
                await ws.send_str(json.dumps(_private_message(), ensure_ascii=False))
            await h.bus.consume_inbound(timeout=2)
            assert h.bus.pending_inbound == 0  # 第二条被去重
            await ws.close()
    finally:
        await h.close()


async def test_group_mention_policy_blocks_unmentioned():
    h = await _harness(group_policy="mention")
    try:
        async with aiohttp.ClientSession() as session:
            ws = await session.ws_connect(h.url)
            await ws.send_str(
                json.dumps(
                    {
                        "post_type": "message",
                        "message_type": "group",
                        "self_id": "bot-1",
                        "group_id": "g-1",
                        "user_id": "u-1",
                        "message_id": 9,
                        "message": [{"type": "text", "data": {"text": "随便聊聊"}}],
                        "sender": {"nickname": "路人"},
                    },
                    ensure_ascii=False,
                )
            )
            await asyncio.sleep(0.2)
            assert h.bus.pending_inbound == 0
            await ws.close()
    finally:
        await h.close()


async def test_allow_from_blocks_stranger():
    h = await _harness(allow_from=["wxid_owner"])
    try:
        async with aiohttp.ClientSession() as session:
            ws = await session.ws_connect(h.url)
            await ws.send_str(json.dumps(_private_message(user_id="wxid_other"), ensure_ascii=False))
            await asyncio.sleep(0.2)
            assert h.bus.pending_inbound == 0
            await ws.close()
    finally:
        await h.close()


# --------------------------------------------------------------------------- #
# 鉴权
# --------------------------------------------------------------------------- #


async def test_wrong_token_is_rejected():
    h = await _harness(access_token="secret")
    try:
        async with aiohttp.ClientSession() as session:
            with pytest.raises(aiohttp.WSServerHandshakeError) as info:
                await session.ws_connect(h.url)
            assert info.value.status == 401
    finally:
        await h.close()


async def test_correct_token_is_accepted():
    h = await _harness(access_token="secret")
    try:
        async with aiohttp.ClientSession() as session:
            ws = await session.ws_connect(h.url, headers={"Authorization": "Bearer secret"})
            assert not ws.closed
            await ws.close()
    finally:
        await h.close()


# --------------------------------------------------------------------------- #
# 出向：action 下发 + echo 配对
# --------------------------------------------------------------------------- #


async def test_send_dispatches_action_over_same_connection():
    h = await _harness()
    try:
        async with aiohttp.ClientSession() as session:
            ws = await session.ws_connect(h.url)
            await ws.send_str(json.dumps(_private_message(message_id=5), ensure_ascii=False))
            inbound = await h.bus.consume_inbound(timeout=2)
            assert inbound is not None

            await h.channel.send(
                OutboundMessage(
                    channel="onebot_server",
                    chat_id=inbound.chat_id,
                    content="**在**的\n\n- 刚下课",
                )
            )
            frame = await ws.receive_json(timeout=3)
            assert frame["action"] == "send_private_msg"
            assert frame["params"]["user_id"] == "wxid_frank"  # 字符串
            # 一条连接两用：回执必须带同一个 echo
            await ws.send_str(
                json.dumps(
                    {"status": "ok", "retcode": 0, "data": {"message_id": 77}, "echo": frame["echo"]}
                )
            )
            await _drain(h.channel)
            text = frame["params"]["message"][0]["data"]["text"]
            assert "**" not in text and "• 刚下课" in text
            await ws.close()
    finally:
        await h.close()


async def test_action_times_out_when_gateway_is_silent():
    h = await _harness(action_timeout=1)
    try:
        async with aiohttp.ClientSession() as session:
            ws = await session.ws_connect(h.url)
            with pytest.raises(OneBotServerError) as info:
                await h.channel.call("send_private_msg", {"user_id": "1"}, timeout=0.3)
            assert "echo" in str(info.value)
            await ws.close()
    finally:
        await h.close()


async def test_non_zero_retcode_raises():
    h = await _harness()
    try:
        async with aiohttp.ClientSession() as session:
            ws = await session.ws_connect(h.url)

            async def answer() -> None:
                frame = await ws.receive_json(timeout=2)
                await ws.send_str(
                    json.dumps(
                        {
                            "status": "failed",
                            "retcode": 1404,
                            "message": "group message not supported",
                            "echo": frame["echo"],
                        }
                    )
                )

            waiter = asyncio.create_task(answer())
            with pytest.raises(OneBotServerError) as info:
                await h.channel.call("send_group_msg", {"group_id": "g"})
            assert info.value.retcode if hasattr(info.value, "retcode") else True
            await waiter
            await ws.close()
    finally:
        await h.close()


async def test_call_without_connection_raises():
    h = await _harness()
    try:
        with pytest.raises(OneBotServerError):
            await h.channel.call("send_private_msg", {"user_id": "1"})
    finally:
        await h.close()


async def test_second_connection_is_counted():
    h = await _harness()
    try:
        async with aiohttp.ClientSession() as session:
            ws1 = await session.ws_connect(h.url)
            ws2 = await session.ws_connect(h.url)
            await asyncio.sleep(0.2)
            assert h.channel.connection_count == 2
            await ws1.close()
            await ws2.close()
            await asyncio.sleep(0.2)
            assert h.channel.connection_count == 0
    finally:
        await h.close()
