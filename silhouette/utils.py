"""杂项：目录、文件安全名、东八区时间、按标记拆连发短句。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ_CN = timezone(timedelta(hours=8), name="UTC+8")


def ensure_dir(path: Path) -> Path:
    Path(path).mkdir(parents=True, exist_ok=True)
    return Path(path)


def safe_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.\-]+", "_", str(name))
    return cleaned.strip("._") or "session"


def now_cn() -> datetime:
    return datetime.now(TZ_CN)


def day_of(ts: int | float | None) -> str:
    """时间戳 → 东八区自然日 ``YYYY-MM-DD``。"""
    if not ts:
        return ""
    return datetime.fromtimestamp(int(ts), tz=TZ_CN).strftime("%Y-%m-%d")


def fmt_clock(ts: int | float | None, *, with_date: bool = False) -> str:
    if not ts:
        return ""
    moment = datetime.fromtimestamp(int(ts), tz=TZ_CN)
    return moment.strftime("%m-%d %H:%M" if with_date else "%H:%M")


def fmt_minutes(minutes: int | float | None) -> str:
    minutes = int(minutes or 0)
    if minutes <= 0:
        return "0m"
    hours, rest = divmod(minutes, 60)
    return f"{hours}h{rest:02d}m" if hours else f"{rest}m"


def fmt_gap(seconds: float) -> str:
    """「3 小时」「两天」「一会儿」这种给人读的模糊间隔。"""
    minutes = max(0.0, seconds) / 60.0
    if minutes < 2:
        return "刚刚"
    if minutes < 60:
        return f"{int(minutes)} 分钟"
    hours = minutes / 60.0
    if hours < 6:
        return f"{hours:.1f} 小时"
    if hours < 20:
        return f"{int(hours)} 小时"
    days = hours / 24.0
    if days < 1.5:
        return "一天"
    return f"{int(days)} 天"


# --------------------------------------------------------------------------- #
# 连发短句
# --------------------------------------------------------------------------- #

_PART_SEP = re.compile(r"\s*\|\|\s*|\n+")
_TRAILING = "。．.!！?？~～…、,，；;:： "


def split_parts(text: str, limit: int = 4) -> list[str]:
    """按模型标记切分，**绝不按句号机械切**。

    模型被要求在「这里断一条」的位置写 ``||``；换行也当断点。切完去掉行尾
    标点和空白——聊天里没人每条都打句号。超过 limit 的并进最后一条。
    """
    raw = str(text or "").strip()
    if not raw:
        return []
    pieces = [piece.strip() for piece in _PART_SEP.split(raw) if piece.strip()]
    pieces = [piece.strip(_TRAILING) for piece in pieces]
    pieces = [piece for piece in pieces if piece]
    if not pieces:
        return []
    if len(pieces) > limit:
        head = pieces[: limit - 1]
        tail = " ".join(pieces[limit - 1 :]).strip(_TRAILING)
        pieces = [*head, tail] if tail else head
    return [piece for piece in pieces if piece]
