"""渠道 ↔ AgentLoop 之间唯一的传话筒。

两边都只认 ``InboundMessage`` / ``OutboundMessage``，谁也不知道对方长什么样。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class InboundMessage:
    channel: str
    sender_id: str
    chat_id: str
    content: str
    timestamp: datetime = field(default_factory=datetime.now)
    media: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    session_key_override: str | None = None

    @property
    def session_key(self) -> str:
        return self.session_key_override or f"{self.channel}:{self.chat_id}"


@dataclass
class OutboundMessage:
    """出站消息。

    ``parts`` 是「连发短句」的载体：一次模型回复被拆成 1~2 条，渠道按顺序发，
    条与条之间留人打字的停顿。``content`` 始终保留完整文本，方便 CLI 和日志。
    """

    channel: str
    chat_id: str
    content: str
    reply_to: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    parts: list[str] | None = None
