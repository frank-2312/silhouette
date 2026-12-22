"""主动层的内心状态。

``state.json`` 就八个字段，别加太多——状态越多，越容易变成「按剧本演」。

每次「心里咯噔一下」（随机 20~60 分钟）：

1. 代码演化状态（无聊随时间累积、精力跟昼夜）
2. 算出一个「现在想说话的概率」，**代码掷骰子**
3. 掷中了才调模型；没掷中什么都不做

必须由代码把关：日均 4~6 条要可控，token 成本要可控，半夜不能发消息。
"""

from __future__ import annotations

import json
import math
import os
import random
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

from silhouette.config.schema import ProactiveConfig
from silhouette.utils import TZ_CN, ensure_dir, fmt_gap, now_cn


@dataclass
class InnerState:
    last_active_at: int = 0  # 它最后一次活着（进程在跑）
    last_user_msg_at: int = 0
    last_proactive_at: int = 0
    boredom: float = 0.0
    energy: float = 0.5
    mood: int = 0  # -1 / 0 / 1
    sent_today: int = 0
    unanswered: int = 0  # 连续几条主动消息没等到回应，只影响语气
    sent_day: str = ""
    evolved_at: int = 0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "InnerState":
        known = {key: data[key] for key in cls.__dataclass_fields__ if key in data}
        return cls(**known)


def _ts(moment: datetime) -> int:
    return int(moment.timestamp())


def _day(moment: datetime) -> str:
    return moment.astimezone(TZ_CN).strftime("%Y-%m-%d")


def _diurnal_energy(moment: datetime) -> float:
    """两段高峰（上午十点、晚上九点），凌晨最低。"""
    hour = moment.hour + moment.minute / 60.0
    morning = math.exp(-(((hour - 10.0) / 3.4) ** 2))
    evening = math.exp(-(((hour - 21.0) / 3.2) ** 2))
    return max(0.08, min(1.0, 0.18 + 0.8 * max(morning, evening)))


# 连续几条没等到回应时，给模型一个很轻的底色，但不重复同一个锚点。
# 不写具体条数，也不写「没等到他回」这种会诱导模型去追账的句子。
_UNANSWERED_LINES = (
    "过了一会儿没人接话，你也习惯了",
    "周围安静着，你没再等什么",
    "这几句都落在空处，随它去",
    "安静了一阵，不提也罢",
    "自言自语了几句，你心里有数",
    "没人应声，你也没往心里去",
)


class StateStore:
    def __init__(
        self,
        path: Path,
        config: ProactiveConfig | None = None,
        *,
        rng: random.Random | None = None,
    ):
        self.path = Path(path).expanduser()
        self.config = config or ProactiveConfig()
        self._rng = rng or random.Random()
        ensure_dir(self.path.parent)
        self.state = self._load()
        self._opened_at = now_cn()
        self.state.last_active_at = self.state.last_active_at or _ts(self._opened_at)
        self._save()

    # ------------------------------------------------------------------ #

    def _load(self) -> InnerState:
        if not self.path.exists():
            return InnerState()
        try:
            return InnerState.from_dict(json.loads(self.path.read_text(encoding="utf-8")))
        except Exception as exc:
            logger.warning("state.json 坏了，按全新状态开始：{}", exc)
            return InnerState()

    def _save(self) -> None:
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(asdict(self.state), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    # ------------------------------------------------------------------ #
    # 事件
    # ------------------------------------------------------------------ #

    def note_active(self, moment: datetime | None = None) -> None:
        self.state.last_active_at = _ts(moment or now_cn())
        self._save()

    def note_user_message(self, moment: datetime | None = None) -> None:
        now = moment or now_cn()
        self.state.last_user_msg_at = _ts(now)
        self.state.last_active_at = _ts(now)
        self.state.unanswered = 0
        self.state.boredom *= 0.35
        self.state.energy = min(1.0, self.state.energy + 0.12)
        self._save()

    def note_proactive(self, moment: datetime | None = None) -> None:
        now = moment or now_cn()
        self.reset_daily(now)
        self.state.last_proactive_at = _ts(now)
        self.state.last_active_at = _ts(now)
        self.state.sent_today += 1
        self.state.boredom *= 0.3
        # 上一轮没等到回应，这一轮更容易「有点蔫」；只用于语气
        if self.state.unanswered:
            self.state.unanswered += 1
        else:
            self.state.unanswered = 1
        self._save()

    def note_ignored(self) -> None:
        self.state.unanswered += 1
        self._save()

    def reset_daily(self, moment: datetime | None = None) -> None:
        day = _day(moment or now_cn())
        if self.state.sent_day != day:
            self.state.sent_day = day
            self.state.sent_today = 0

    def evolve(self, moment: datetime | None = None) -> None:
        now = moment or now_cn()
        stamp = _ts(now)
        last = self.state.evolved_at or stamp
        hours = max(0.0, min(24.0, (stamp - last) / 3600.0))
        silence_hours = (
            (stamp - self.state.last_user_msg_at) / 3600.0
            if self.state.last_user_msg_at
            else 12.0
        )
        rate = 0.10 if silence_hours >= 2 else 0.035
        self.state.boredom = min(1.0, self.state.boredom + rate * hours)
        target = _diurnal_energy(now)
        # 精力向昼夜曲线靠拢，但不是瞬移
        blend = min(1.0, 0.35 + 0.15 * hours)
        self.state.energy = self.state.energy + (target - self.state.energy) * blend
        self.state.mood = 1 if self.state.boredom < 0.4 else (-1 if self.state.boredom > 0.85 else 0)
        self.state.evolved_at = stamp
        self.reset_daily(now)
        self._save()

    # ------------------------------------------------------------------ #

    def quiet(self, moment: datetime | None = None) -> bool:
        now = moment or now_cn()
        return self.config.in_quiet_hours(now.astimezone(TZ_CN).time())

    def probability(self, moment: datetime | None = None) -> float:
        now = moment or now_cn()
        if self.quiet(now):
            return self.config.night_probability_cap
        p = (
            self.config.base_probability
            + self.config.boredom_gain * self.state.boredom
            + max(0.0, self.state.energy - 0.5) * 0.12
        )
        return max(0.0, min(0.95, p))

    def gap_since(self, name: str, moment: datetime | None = None) -> float | None:
        now = moment or now_cn()
        value = getattr(self.state, name, 0)
        if not value:
            return None
        return max(0.0, _ts(now) - value)

    def context_lines(self, moment: datetime | None = None) -> list[str]:
        """给 ContextBuilder 的几行「内心状态」，用中文，不用字段名。"""
        now = moment or now_cn()
        lines: list[str] = []
        gap = self.gap_since("last_active_at", now)
        if gap is not None and gap > 3600:
            lines.append(f"你被关掉了 {fmt_gap(gap)}（刚醒过来，别说\"我刚睡醒\"说得太勤）")
        user_gap = self.gap_since("last_user_msg_at", now)
        if user_gap is None:
            lines.append("他还没跟你说过话")
        elif user_gap > 600:
            lines.append(f"他上次说话是 {fmt_gap(user_gap)}前")
        if self.state.unanswered >= 2:
            # 每次换一种模糊说法，不给模型同一个可复读的锚点
            lines.append(self._rng.choice(_UNANSWERED_LINES))
        if self.state.boredom > 0.7:
            lines.append("你很无聊，无聊到想找点话说")
        elif self.state.boredom < 0.2:
            lines.append("你现在挺安静，没什么特别想说的")
        return lines

    def summary(self) -> dict[str, Any]:
        return {
            "boredom": round(self.state.boredom, 2),
            "energy": round(self.state.energy, 2),
            "sent_today": self.state.sent_today,
            "unanswered": self.state.unanswered,
            "last_proactive_at": self.state.last_proactive_at,
        }
