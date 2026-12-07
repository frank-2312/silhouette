"""记忆衰减与召回打分。

不做向量库：单用户、几百条候选，按「关键词重合 + 时间衰减 + 重要度」排一遍
就够了，还省一次 embedding。以后要换真向量，只改 ``recall`` 里的打分。

半衰期设定对应「人味记忆」：情绪过去得快，事实能撑一年。重要的事永不丢，
琐事几周后自然模糊——这正好是我们要的。
"""

from __future__ import annotations

import math
import re
from datetime import datetime

HALF_LIFE_DAYS: dict[str, float] = {
    "emotion": 3.0,
    "event": 14.0,
    "learning": 30.0,
    "fact": 365.0,
    "preference": 180.0,
    "other": 60.0,
}

DEFAULT_HALF_LIFE = 60.0

_ASCII_TOKEN = re.compile(r"[a-zA-Z0-9_#+.\-]{2,}")
_CJK = re.compile(r"[\u4e00-\u9fff]")
_STOPWORDS = {
    "the",
    "and",
    "for",
    "are",
    "was",
    "with",
    "that",
    "this",
    "什么",
    "就是",
    "然后",
    "现在",
    "今天",
    "一个",
    "可以",
    "还是",
    "感觉",
}


def half_life(kind: str) -> float:
    return HALF_LIFE_DAYS.get(kind, DEFAULT_HALF_LIFE)


def decayed_weight(weight: float, last_seen: datetime, now: datetime, kind: str) -> float:
    """指数衰减：过了 n 个半衰期，权重剩 2^-n。"""
    days = max(0.0, (now - last_seen).total_seconds() / 86400.0)
    return float(weight) * math.pow(0.5, days / half_life(kind))


def tokenize(text: str) -> set[str]:
    """英文按词，中文按二元字组。中文没空格，双字最接近「一个词」。"""
    if not text:
        return set()
    lowered = str(text).lower()
    tokens = {token for token in _ASCII_TOKEN.findall(lowered) if token not in _STOPWORDS}
    cjk = "".join(_CJK.findall(lowered))
    if len(cjk) == 1:
        tokens.add(cjk)
    for index in range(len(cjk) - 1):
        bigram = cjk[index : index + 2]
        if bigram not in _STOPWORDS:
            tokens.add(bigram)
    return tokens


def overlap(query_tokens: set[str], content: str) -> float:
    if not query_tokens:
        return 0.0
    content_tokens = tokenize(content)
    if not content_tokens:
        return 0.0
    hits = len(query_tokens & content_tokens)
    return min(1.0, hits / max(1, len(query_tokens)))
