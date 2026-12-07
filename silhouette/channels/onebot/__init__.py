"""OneBot 11 正向 WS 渠道（NapCat / Lagrange）。

入站：我们连网关的 WebSocket 服务器收事件。
出站：调网关的 HTTP 动作接口发消息。
两条链路独立重连——一边挂了，另一边还能用。
"""

from silhouette.channels.onebot.channel import OneBotChannel
from silhouette.channels.onebot.client import (
    OneBotClient,
    OneBotError,
    OneBotHTTPError,
    OneBotNetworkError,
    OneBotRateLimitError,
    OneBotRetcodeError,
)
from silhouette.channels.onebot.protocol import decode_chat_id, encode_chat_id

__all__ = [
    "OneBotChannel",
    "OneBotClient",
    "OneBotError",
    "OneBotHTTPError",
    "OneBotNetworkError",
    "OneBotRateLimitError",
    "OneBotRetcodeError",
    "decode_chat_id",
    "encode_chat_id",
]
