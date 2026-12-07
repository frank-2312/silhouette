"""零散小工具。"""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path

_UNSAFE = re.compile(r'[<>:"/\\|?*]')
WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def ensure_dir(path: Path) -> Path:
    Path(path).mkdir(parents=True, exist_ok=True)
    return Path(path)


def safe_filename(name: str) -> str:
    return _UNSAFE.sub("_", str(name)).strip()


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def truncate(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"


def weekday_cn(day: date) -> str:
    return WEEKDAY_CN[day.weekday()]


def friendly_date(day: date, today: date | None = None) -> str:
    today = today or date.today()
    delta = (day - today).days
    if delta == 0:
        return "今天"
    if delta == 1:
        return "明天"
    if delta == -1:
        return "昨天"
    return f"{day.month}月{day.day}日"


def relative_from_now(moment: datetime, now: datetime) -> str:
    seconds = (now - moment).total_seconds()
    if seconds < 60:
        return "刚刚"
    if seconds < 3600:
        return f"{int(seconds // 60)} 分钟前"
    if seconds < 86400:
        return f"{int(seconds // 3600)} 小时前"
    return f"{int(seconds // 86400)} 天前"


_SENTENCE_END = re.compile(r"(?<=[。！？!?…~～])")


def tighten_reply(text: str, max_sentences: int = 2, max_chars: int = 120) -> str:
    """把模型的长篇压成聊天该有的样子。

    模型默认会把话说满——分行、解释、再补一句总结。QQ 里那就是四条气泡，
    一眼机器人。这里折成一行、只留前两句、再加个硬上限。
    """
    text = re.sub(r"\s*\n+\s*", " ", (text or "").strip())
    if not text:
        return ""
    parts = [part for part in _SENTENCE_END.split(text) if part.strip()]
    if len(parts) > max_sentences:
        text = "".join(parts[:max_sentences]).strip()
    if len(text) > max_chars:
        text = truncate(text, max_chars)
    return text
