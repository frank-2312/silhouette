"""OneBot 传输层：WS 收事件，HTTP 发动作。

分开的理由很实际：WS 断了不影响发消息，HTTP 挂了也不会丢事件。合成一个连接
看着简单，出问题时两边一起坏。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any, Awaitable, Callable

import aiohttp
import httpx
from loguru import logger

from silhouette.channels.onebot.protocol import build_text_segments
from silhouette.config.schema import OneBotConfig

CONNECT_MIN = 3.0
CONNECT_MAX = 30.0
CALL_TIMEOUT = 15.0
SEND_TIMEOUT = 60.0
SLOW_ACTIONS = ("send_group", "send_private", "upload_", "_send")


class OneBotError(RuntimeError):
    pass


class OneBotNetworkError(OneBotError):
    pass


class OneBotHTTPError(OneBotError):
    def __init__(self, action: str, status: int, detail: str = ""):
        self.status = status
        super().__init__(f"OneBot {action} HTTP {status}{': ' + detail if detail else ''}")


class OneBotRetcodeError(OneBotError):
    def __init__(self, action: str, retcode: Any, wording: str = ""):
        self.retcode = retcode
        super().__init__(f"OneBot {action} 失败：retcode={retcode} {wording}".rstrip())


class OneBotRateLimitError(OneBotError):
    pass


class OneBotClient:
    def __init__(
        self,
        config: OneBotConfig,
        on_event: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ):
        self.config = config
        self._on_event = on_event
        self._ws_url = str(config.ws_url or "").strip()
        self._http_url = str(config.http_url or "").strip().rstrip("/")
        self._token = str(config.access_token or "").strip()
        self._http_token = str(config.http_access_token or "").strip() or self._token

        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._http: httpx.AsyncClient | None = None

        self._generation = 0
        self._failures = 0
        self._closed = True
        self._task: asyncio.Task | None = None
        self._self_info_tasks: set[asyncio.Task] = set()

        self.self_id = str(config.self_id or "").strip()
        self.self_nickname = ""
        self.connected = False

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #

    async def start(self) -> None:
        if not self._ws_url:
            raise OneBotError("onebot.wsUrl 为空")
        self._closed = False
        self._generation += 1
        self._task = asyncio.create_task(self._run(self._generation), name="onebot-ws")

    async def stop(self) -> None:
        self._closed = True
        self._generation += 1
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

        for helper in list(self._self_info_tasks):
            helper.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await helper
        self._self_info_tasks.clear()

        await self._close_ws()
        if self._http is not None:
            with contextlib.suppress(Exception):
                await self._http.aclose()
            self._http = None
        if self._session is not None and not self._session.closed:
            with contextlib.suppress(Exception):
                await self._session.close()
        self._session = None
        self.connected = False

    # ------------------------------------------------------------------ #
    # WebSocket
    # ------------------------------------------------------------------ #

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=None, connect=10.0),
                # 本机地址绝不能走 HTTP_PROXY
                trust_env=False,
            )
        return self._session

    async def _open(self) -> aiohttp.ClientWebSocketResponse:
        session = await self._ensure_session()
        headers = {"Authorization": f"Bearer {self._token}"} if self._token else {}
        kwargs: dict[str, Any] = {
            "params": {"access_token": self._token} if self._token else None,
            "headers": headers,
            "heartbeat": self.config.heartbeat or None,
            "receive_timeout": None,
            "max_msg_size": 0,
            "autoping": True,
        }
        ws_timeout = getattr(aiohttp, "ClientWSTimeout", None)
        if ws_timeout is not None:
            kwargs["timeout"] = ws_timeout(ws_close=10.0)
        return await session.ws_connect(self._ws_url, **kwargs)

    async def _close_ws(self) -> None:
        ws, self._ws = self._ws, None
        if ws is not None and not ws.closed:
            with contextlib.suppress(Exception):
                await ws.close()

    async def _run(self, generation: int) -> None:
        while not self._closed and generation == self._generation:
            try:
                ws = await self._open()
                if generation != self._generation:
                    with contextlib.suppress(Exception):
                        await ws.close()
                    return
                self._ws = ws
                self._failures = 0
                self.connected = True
                logger.info("OneBot WS 已连接：{}", self._ws_url)
                helper = asyncio.create_task(self._fetch_self_info())
                self._self_info_tasks.add(helper)
                helper.add_done_callback(self._self_info_tasks.discard)
                await self._read_loop(ws)
            except asyncio.CancelledError:
                raise
            except aiohttp.WSServerHandshakeError as exc:
                logger.error(
                    "OneBot WS 握手失败 HTTP {}：检查 accessToken 是否与 NapCat "
                    "websocketServers[].token 一致，以及 wsUrl 指向的是 WS 端口",
                    exc.status,
                )
            except aiohttp.ClientConnectorError as exc:
                logger.warning("OneBot WS 连不上（NapCat 没开或端口不对）：{}", exc.os_error or exc)
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                logger.warning("OneBot WS 断开：{}: {}", type(exc).__name__, exc)
            except Exception:
                logger.exception("OneBot WS 异常（仍会重连）")
            finally:
                self.connected = False
                await self._close_ws()

            if self._closed or generation != self._generation:
                return
            self._failures += 1
            delay = min(CONNECT_MAX, CONNECT_MIN * (2 ** (self._failures - 1)))
            logger.info("OneBot WS {} 秒后重连（第 {} 次）", int(delay), self._failures)
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                raise

    async def _read_loop(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        async for message in ws:
            if message.type == aiohttp.WSMsgType.TEXT:
                raw = message.data
            elif message.type == aiohttp.WSMsgType.BINARY:
                raw = message.data.decode("utf-8", "replace")
            elif message.type in (
                aiohttp.WSMsgType.CLOSE,
                aiohttp.WSMsgType.CLOSING,
                aiohttp.WSMsgType.CLOSED,
                aiohttp.WSMsgType.ERROR,
            ):
                logger.info("OneBot WS 关闭：code={}", ws.close_code)
                return
            else:
                continue

            try:
                event = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if not isinstance(event, dict):
                continue

            event_self = event.get("self_id")
            if event_self is not None and not self.self_id:
                self.self_id = str(event_self)

            if self._on_event is None:
                continue
            try:
                await self._on_event(event)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("OneBot 事件处理异常")

    async def _fetch_self_info(self) -> None:
        for attempt in range(1, 4):
            try:
                data = await self.call("get_login_info", {})
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("get_login_info 失败（{}/3）：{}", attempt, exc)
                if attempt < 3:
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.sleep(15.0)
                continue
            if isinstance(data, dict):
                if data.get("user_id") is not None:
                    self.self_id = str(data["user_id"])
                self.self_nickname = str(data.get("nickname") or "")
            logger.info("OneBot 登录为 {}({})", self.self_nickname, self.self_id)
            return

    # ------------------------------------------------------------------ #
    # HTTP 动作
    # ------------------------------------------------------------------ #

    def _ensure_http(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            self._http = httpx.AsyncClient(
                trust_env=False,
                limits=httpx.Limits(max_connections=8, max_keepalive_connections=8),
            )
        return self._http

    async def call(
        self, action: str, params: dict[str, Any] | None = None, timeout: float | None = None
    ) -> Any:
        if not self._http_url:
            raise OneBotError("onebot.httpUrl 为空")

        limit = timeout or (SEND_TIMEOUT if action.startswith(SLOW_ACTIONS) else CALL_TIMEOUT)
        headers = {"Authorization": f"Bearer {self._http_token}"} if self._http_token else {}
        url = f"{self._http_url}/{action}"

        try:
            response = await self._ensure_http().post(
                url,
                json=params or {},
                headers=headers,
                timeout=httpx.Timeout(connect=10.0, read=limit, write=limit, pool=10.0),
            )
        except httpx.TimeoutException as exc:
            raise OneBotNetworkError(f"OneBot {action} 超时 {limit:.0f}s") from exc
        except httpx.ConnectError as exc:
            raise OneBotNetworkError(
                f"OneBot {action} 连不上 {self._http_url}（NapCat 的 HTTP 服务没开？端口填到 WS 上了？）"
            ) from exc
        except httpx.HTTPError as exc:
            raise OneBotNetworkError(f"OneBot {action} 请求失败：{type(exc).__name__}: {exc}") from exc

        if response.status_code == 426:
            raise OneBotHTTPError(action, 426, "httpUrl 很可能指向了 WS 端口")
        if response.status_code == 401:
            raise OneBotHTTPError(action, 401, "检查 httpAccessToken")
        if response.status_code >= 400:
            raise OneBotHTTPError(action, response.status_code, response.text[:120])

        try:
            body = response.json()
        except ValueError as exc:
            raise OneBotError(f"OneBot {action} 返回的不是 JSON：{response.text[:120]}") from exc
        if not isinstance(body, dict):
            raise OneBotError(f"OneBot {action} 返回结构异常：{str(body)[:120]}")

        if body.get("status") != "ok" and body.get("retcode") != 0:
            raise OneBotRetcodeError(
                action,
                body.get("retcode"),
                str(body.get("wording") or body.get("message") or ""),
            )
        return body.get("data")

    async def send_segments(
        self, kind: str, target: str | int, segments: list[dict[str, Any]]
    ) -> dict[str, Any]:
        if kind == "private":
            action, key = "send_private_msg", "user_id"
        else:
            action, key = "send_group_msg", "group_id"
        try:
            target_id: Any = int(target)
        except (TypeError, ValueError):
            target_id = target
        data = await self.call(action, {key: target_id, "message": segments})
        return data if isinstance(data, dict) else {}

    async def send_text(
        self,
        kind: str,
        target: str | int,
        text: str,
        *,
        reply_to: str | int | None = None,
        at_user: str | int | None = None,
    ) -> dict[str, Any]:
        segments = build_text_segments(text, reply_to=reply_to, at_user=at_user)
        return await self.send_segments(kind, target, segments)
