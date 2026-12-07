"""OneBot 11 反向 WS **服务端**：开个门，等网关连进来。

和 ``gateway/onebot`` 方向正好相反：

* ``onebot``：sil 当客户端，去连 NapCat 的 WS 服务端；
* 这里：sil 当服务端，等 NapCat 的「WebSocket 客户端」连进来
  （NapCat 里填 ``ws://<sil 主机>:7799/ws``）。

OneBot v11 反向 WS 的约定是「一条连接两用」：网关往上推事件，实现端往下发
action，靠 ``echo`` 配对响应。所以这个频道既收事件又发请求，还要处理超时——
对面可能是半死不活的容器，不能无限等。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
import uuid
from collections import deque
from typing import Any

from aiohttp import WSMsgType, web
from loguru import logger

from silhouette.bus.events import OutboundMessage
from silhouette.bus.queue import MessageBus
from silhouette.config.schema import OneBotServerConfig
from silhouette.gateway.base import BaseChannel
from silhouette.gateway.onebot.protocol import (
    GROUP,
    PRIVATE,
    build_text_segments,
    decode_chat_id,
    detect_at_me,
    encode_chat_id,
    extract_media,
    normalize_message,
    segments_to_text,
)
from silhouette.gateway.toolkit import (
    OutboundGuard,
    RateLimitedError,
    md_to_plain,
    split_text,
)

_SEEN_LIMIT = 2000
_HEARTBEAT = 30.0


class OneBotServerError(RuntimeError):
    pass


class _Connection:
    """一条连进来的网关连接。"""

    def __init__(self, ws: web.WebSocketResponse, remote: str):
        self.ws = ws
        self.remote = remote
        self.self_id = ""
        self.connected_at = time.monotonic()
        self.last_seen = time.monotonic()

    async def send_json(self, payload: dict[str, Any]) -> None:
        # 不用 send_json：aiohttp 默认 ensure_ascii=True，中文会变成 \uXXXX，
        # 网关能解析但日志里没法看
        await self.ws.send_str(json.dumps(payload, ensure_ascii=False))


class OneBotServerChannel(BaseChannel):
    name = "onebot_server"

    def __init__(self, config: OneBotServerConfig, bus: MessageBus):
        super().__init__(config, bus)
        self.config: OneBotServerConfig = config
        self._conns: list[_Connection] = []
        self._pending: dict[str, asyncio.Future] = {}
        self._seen: deque[str] = deque(maxlen=_SEEN_LIMIT)
        self._send_tasks: set[asyncio.Task] = set()
        self._stop_event = asyncio.Event()
        self._runner: web.AppRunner | None = None
        self._guard = OutboundGuard(
            dedupe_window_ms=config.dedupe_window_ms,
            min_gap_ms=config.min_gap_ms,
            max_gap_ms=config.max_gap_ms,
            max_per_minute=config.max_per_minute,
            max_per_hour=config.max_per_hour,
        )

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #

    async def start(self) -> None:
        path = self.config.path or "/ws"
        if not path.startswith("/"):
            path = "/" + path

        app = web.Application()
        app.router.add_get(path, self._handle_ws)

        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.config.host, self.config.port)
        try:
            await site.start()
        except OSError as exc:
            logger.error(
                "OneBot 服务端 {}:{} 绑定失败（{}），检查端口是否被占用",
                self.config.host,
                self.config.port,
                exc,
            )
            await self._runner.cleanup()
            self._runner = None
            return

        self._running = True
        logger.info(
            "OneBot 服务端已监听 ws://{}:{}{}（等网关连入，token {}）",
            self.config.host,
            self.config.port,
            path,
            "已设置" if self.config.access_token else "未设置",
        )
        await self._stop_event.wait()

    async def stop(self) -> None:
        self._running = False
        self._stop_event.set()

        for task in list(self._send_tasks):
            task.cancel()
        if self._send_tasks:
            await asyncio.gather(*self._send_tasks, return_exceptions=True)
        self._send_tasks.clear()

        for future in list(self._pending.values()):
            if not future.done():
                future.cancel()
        self._pending.clear()

        for conn in list(self._conns):
            with contextlib.suppress(Exception):
                await conn.ws.close(code=1001, message=b"server shutdown")
        self._conns.clear()

        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
        logger.info("OneBot 服务端已停止")

    # ------------------------------------------------------------------ #
    # WS 接入
    # ------------------------------------------------------------------ #

    def _authorized(self, request: web.Request) -> bool:
        token = str(self.config.access_token or "")
        if not token:
            return True
        header = request.headers.get("Authorization", "")
        if header in (f"Bearer {token}", f"Token {token}"):
            return True
        # 有些实现把 token 放 query，兼容一下
        return request.query.get("access_token") == token

    async def _handle_ws(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            logger.warning("OneBot 网关鉴权失败：{}", request.remote)
            return web.Response(status=401, text="unauthorized")

        ws = web.WebSocketResponse(heartbeat=_HEARTBEAT, autoping=True, max_msg_size=0)
        await ws.prepare(request)

        conn = _Connection(ws, str(request.remote or "?"))
        self._conns.append(conn)
        logger.info("OneBot 网关已连入：{}（当前 {} 条连接）", conn.remote, len(self._conns))
        if len(self._conns) > 1:
            logger.warning(
                "同时有 {} 条 OneBot 连接，出站只会用最近活跃的那条；"
                "多网关场景建议分开端口",
                len(self._conns),
            )

        try:
            async for message in ws:
                if message.type == WSMsgType.TEXT:
                    raw = message.data
                elif message.type == WSMsgType.BINARY:
                    raw = message.data.decode("utf-8", "replace")
                elif message.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR):
                    break
                else:
                    continue
                try:
                    await self._on_frame(conn, raw)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("OneBot 帧处理异常")
        finally:
            with contextlib.suppress(ValueError):
                self._conns.remove(conn)
            logger.info("OneBot 网关断开：{}", conn.remote)
        return ws

    async def _on_frame(self, conn: _Connection, raw: str) -> None:
        try:
            frame = json.loads(raw)
        except (TypeError, ValueError):
            return
        if not isinstance(frame, dict):
            return

        conn.last_seen = time.monotonic()

        echo = frame.get("echo")
        if echo is not None and "post_type" not in frame:
            future = self._pending.pop(str(echo), None)
            if future is not None and not future.done():
                future.set_result(frame)
            return

        post_type = frame.get("post_type")
        if post_type in ("message", "message_sent"):
            await self._on_message(conn, frame)
        elif post_type == "meta_event":
            if frame.get("meta_event_type") == "lifecycle":
                conn.self_id = str(frame.get("self_id") or conn.self_id)
                logger.info("OneBot 网关生命周期：{}", frame.get("sub_type"))
        elif post_type == "notice":
            logger.debug("OneBot notice：{}", frame.get("notice_type"))

    async def _on_message(self, conn: _Connection, event: dict[str, Any]) -> None:
        sender_id = str(event.get("user_id") or "")
        if not sender_id:
            return

        self_id = str(event.get("self_id") or conn.self_id or self.config.self_id or "")
        if self_id and sender_id == self_id:
            # wxauto 那类网关的 self_id 是 "wxauto_bot"，不会等于发送者，
            # 但 NapCat 系的网关会——留着这层判断不吃亏
            return

        message_id = event.get("message_id")
        if message_id is not None:
            seen_key = f"{self_id}:{message_id}"
            if seen_key in self._seen:
                return
            self._seen.append(seen_key)

        message_type = event.get("message_type")
        if message_type == GROUP and event.get("group_id") is not None:
            kind, target = GROUP, str(event["group_id"])
        elif message_type == PRIVATE and sender_id:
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
            bot_name=self.config.bot_name,
        )
        if not self._accept(kind, target, sender_id, at_me):
            return

        sender = event.get("sender") or {}
        await self._handle_message(
            sender_id=sender_id,
            chat_id=encode_chat_id(kind, target),
            content=text,
            metadata={
                "message_id": message_id,
                "sender_id": sender_id,
                "sender_name": str(sender.get("card") or sender.get("nickname") or sender_id),
                "at_me": at_me,
                "onebot_media": extract_media(segments),
            },
        )

    def _accept(self, kind: str, target: str, sender_id: str, at_me: bool) -> bool:
        if not self.is_allowed(sender_id):
            logger.warning("OneBot 服务端拒绝发送者 {}，请加入 allowFrom", sender_id)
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

    # ------------------------------------------------------------------ #
    # 出站
    # ------------------------------------------------------------------ #

    async def send(self, msg: OutboundMessage) -> None:
        content = (msg.content or "").strip()
        if not content:
            return
        try:
            kind, target = decode_chat_id(msg.chat_id)
        except ValueError:
            logger.error("OneBot 服务端无法路由，chat_id 非法：{}", msg.chat_id)
            return

        reply_to = msg.reply_to or msg.metadata.get("message_id")
        want_reply = (
            self.config.reply_to_private if kind == PRIVATE else self.config.reply_to_message
        )
        at_user = msg.metadata.get("sender_id") if self.config.at_sender else None

        task = asyncio.create_task(
            self._deliver(
                kind,
                target,
                content,
                reply_to if want_reply else None,
                at_user,
            ),
            name=f"onebot-server-send-{target}",
        )
        self._send_tasks.add(task)
        task.add_done_callback(self._send_tasks.discard)

    async def _deliver(
        self,
        kind: str,
        target: str,
        content: str,
        reply_to: Any,
        at_user: Any,
    ) -> None:
        plain = md_to_plain(content)
        parts = split_text(plain, self.config.split_limit)
        try:
            for index, part in enumerate(parts):
                self._guard.check_rate(target)
                if index:
                    gap = self._guard.gap(part)
                    if gap > 0:
                        await asyncio.sleep(gap)
                if self._guard.is_duplicate(target, part):
                    logger.debug("OneBot 服务端跳过重复文本：{}", part[:30])
                    continue
                segments = build_text_segments(
                    part,
                    reply_to=reply_to if index == 0 else None,
                    at_user=at_user if index == 0 else None,
                )
                if kind == PRIVATE:
                    await self.call("send_private_msg", {"user_id": str(target), "message": segments})
                else:
                    await self.call("send_group_msg", {"group_id": str(target), "message": segments})
                self._guard.mark_sent(target, part)
        except RateLimitedError as exc:
            logger.warning("OneBot 服务端本地限流，跳过：{}", exc)
        except OneBotServerError as exc:
            logger.error("OneBot 服务端发送失败 {}：{}", target, exc)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("OneBot 服务端发送时未预期异常 {}", target)

    def _pick(self) -> _Connection | None:
        if not self._conns:
            return None
        return max(self._conns, key=lambda conn: conn.last_seen)

    async def call(
        self, action: str, params: dict[str, Any] | None = None, timeout: float | None = None
    ) -> dict[str, Any]:
        """向下游网关发一个 action，等 echo 回来。"""
        conn = self._pick()
        if conn is None:
            raise OneBotServerError("还没有网关连入，无法下发 action")

        echo = uuid.uuid4().hex
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[echo] = future
        limit = timeout if timeout is not None else float(self.config.action_timeout)
        try:
            await conn.send_json({"action": action, "params": params or {}, "echo": echo})
            frame = await asyncio.wait_for(future, timeout=max(1.0, limit))
        except asyncio.TimeoutError as exc:
            raise OneBotServerError(f"{action} 等 {limit:.0f}s 没有 echo 响应（网关卡住了？）") from exc
        except (ConnectionResetError, RuntimeError) as exc:
            raise OneBotServerError(f"{action} 发送失败：{exc}") from exc
        finally:
            self._pending.pop(echo, None)

        status = str(frame.get("status") or "")
        retcode = frame.get("retcode", 0)
        if status != "ok" or retcode not in (0, "0", None):
            raise OneBotServerError(
                f"{action} 被网关拒绝：status={status} retcode={retcode} "
                f"{frame.get('message') or frame.get('wording') or ''}".strip()
            )
        data = frame.get("data")
        return data if isinstance(data, dict) else {}

    # ------------------------------------------------------------------ #
    # 状态
    # ------------------------------------------------------------------ #

    @property
    def connection_count(self) -> int:
        return len(self._conns)
