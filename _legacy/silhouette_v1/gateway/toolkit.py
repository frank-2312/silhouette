"""各 Channel 共用的文本处理。

QQ 的长度口径是 UTF-16 码元数，
公众号客服消息按字符数。所以切分函数分开写，剥 markdown 是通用的。

这些都是纯函数，不碰网络和 asyncio —— 边界规则最容易写错，抽出来才能单独测。
"""

from __future__ import annotations

import random
import re
import time
from collections import deque

# --------------------------------------------------------------------------- #
# 出站：剥掉 markdown
# --------------------------------------------------------------------------- #

_CODE_FENCE_RE = re.compile(r"```[A-Za-z0-9_+\-]*\n?([\s\S]*?)```")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_IMAGE_MD_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
_LINK_MD_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")


def _is_table_separator(line: str) -> bool:
    return "|" in line and not re.sub(r"[\s:|\-]", "", line)


def md_to_plain(text: str) -> str:
    """聊天软件不渲染 markdown，先把符号剥掉再发。"""
    out = str(text or "")
    out = _CODE_FENCE_RE.sub(lambda m: m.group(1).rstrip("\n"), out)
    out = _INLINE_CODE_RE.sub(r"\1", out)
    out = _IMAGE_MD_RE.sub(lambda m: m.group(1) or m.group(2), out)
    out = _LINK_MD_RE.sub(r"\1 (\2)", out)
    out = re.sub(r"\*\*\*([^*]+)\*\*\*", r"\1", out)
    out = re.sub(r"\*\*([^*]+)\*\*", r"\1", out)
    out = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"\1", out)
    out = re.sub(r"~~([^~\n]+)~~", r"\1", out)
    out = re.sub(r"^#{1,6}\s+", "", out, flags=re.MULTILINE)
    out = re.sub(r"^>\s?", "", out, flags=re.MULTILINE)
    out = re.sub(r"^\s*[-*+]\s+", "• ", out, flags=re.MULTILINE)
    out = "\n".join(line for line in out.split("\n") if not _is_table_separator(line))
    out = re.sub(r"^[ \t]*\|", "", out, flags=re.MULTILINE)
    out = re.sub(r"\|[ \t]*$", "", out, flags=re.MULTILINE)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


# --------------------------------------------------------------------------- #
# 出站：切分
# --------------------------------------------------------------------------- #


def utf16_len(text: str) -> int:
    """QQ 长度按 UTF-16 码元算，emoji 占两个。"""
    return sum(2 if ord(char) > 0xFFFF else 1 for char in text)


def split_text(text: str, limit: int = 1200) -> list[str]:
    """按 UTF-16 码元切分，尽量落在换行处。"""
    if not text:
        return []
    limit = max(1, int(limit))
    parts: list[str] = []
    rest = text
    while rest:
        units = 0
        cut = 0
        last_newline = -1
        for char in rest:
            width = 2 if ord(char) > 0xFFFF else 1
            if units + width > limit:
                break
            units += width
            cut += 1
            if char == "\n":
                last_newline = cut
        if cut >= len(rest):
            parts.append(rest)
            break
        if last_newline > 0:
            cut = last_newline
        elif cut == 0:
            cut = 1
        parts.append(rest[:cut])
        rest = rest[cut:]
    return parts


class RateLimitedError(Exception):
    """本地主动限流。宁可少发一条，也别把平台惹毛。"""


class OutboundGuard:
    """去重 + 间隔 + 每分钟配额。

    平台侧限流是硬墙，撞上去会静默失败；这里先在本地拦一道，
    让人一眼看出是机器人的往往不是内容，而是「一秒三条」。
    """

    _MINUTE = 60.0
    _HOUR = 3600.0

    def __init__(
        self,
        *,
        dedupe_window_ms: int = 0,
        min_gap_ms: int = 0,
        max_gap_ms: int = 0,
        max_per_minute: int = 0,
        max_per_hour: int = 0,
        rng: random.Random | None = None,
    ):
        self.dedupe_window = max(0, int(dedupe_window_ms)) / 1000.0
        self.min_gap = max(0, int(min_gap_ms)) / 1000.0
        self.max_gap = max(self.min_gap, int(max_gap_ms) / 1000.0)
        self.max_per_minute = max(0, int(max_per_minute))
        self.max_per_hour = max(0, int(max_per_hour))
        self._rng = rng or random.Random()
        self._hits: dict[str, deque[float]] = {}
        self._sent: dict[tuple[str, str], float] = {}
        self._marks = 0

    def gap(self, text: str) -> float:
        if self.max_gap <= 0:
            return 0.0
        by_length = min(6.0, len(text) * 0.02)
        return min(12.0, self._rng.uniform(self.min_gap, self.max_gap) * 0.5 + by_length * 0.5)

    def is_duplicate(self, chat_id: str, text: str) -> bool:
        if self.dedupe_window <= 0:
            return False
        key = (chat_id, text)
        stamp = self._sent.get(key)
        if stamp is None:
            return False
        if time.monotonic() - stamp < self.dedupe_window:
            return True
        self._sent.pop(key, None)
        return False

    def mark_sent(self, chat_id: str, text: str) -> None:
        self._sent[(chat_id, text)] = time.monotonic()
        self._marks += 1
        if self._marks % 200:
            return
        cutoff = time.monotonic() - max(1.0, self.dedupe_window)
        for key, stamp in list(self._sent.items()):
            if stamp < cutoff:
                self._sent.pop(key, None)

    def check_rate(self, chat_id: str) -> None:
        if not self.max_per_minute and not self.max_per_hour:
            return
        now = time.monotonic()
        hits = self._hits.setdefault(chat_id, deque())
        while hits and now - hits[0] > self._HOUR:
            hits.popleft()
        if self.max_per_minute and sum(1 for s in hits if now - s < self._MINUTE) >= self.max_per_minute:
            raise RateLimitedError(f"{chat_id} 每分钟最多 {self.max_per_minute} 条")
        if self.max_per_hour and len(hits) >= self.max_per_hour:
            raise RateLimitedError(f"{chat_id} 每小时最多 {self.max_per_hour} 条")
        hits.append(now)

    def forget(self, chat_id: str) -> None:
        self._hits.pop(chat_id, None)
        for key in [key for key in self._sent if key[0] == chat_id]:
            self._sent.pop(key, None)
