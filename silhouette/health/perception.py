"""数字 → 判断。整个项目最关键的几十行。

模型的输入不该是「steps=2100」，而是「步数 2100（明显偏少），目标 8000」——
数字它记不住也不该记，判断才是能拿去关心人的东西。

三条规矩：
* 每个数字必须配一个定性判断；
* 基线用近 14 天**中位数**，不用均值（一次熬夜/一次生病会把均值带跑）；
* 数据超过 2 小时没更新要明说陈旧，否则它会说「你刚起床吧」而实际过了两小时。
"""

from __future__ import annotations

import statistics
from datetime import datetime
from typing import Any

from silhouette.config.schema import HealthConfig
from silhouette.health.store import HealthStore
from silhouette.utils import TZ_CN, fmt_clock, fmt_minutes, now_cn

DEFAULT_GOAL = 8000


def _median(values: list[float]) -> float | None:
    clean = [float(value) for value in values if value]
    return statistics.median(clean) if clean else None


def _sleep_label(minutes: float) -> str:
    if minutes < 300:
        return "明显偏少"
    if minutes < 360:
        return "偏少"
    if minutes < 420:
        return "一般"
    if minutes < 480:
        return "还行"
    return "挺足"


def _steps_label(steps: int, goal: int) -> str:
    ratio = steps / max(1, goal)
    if ratio < 0.3:
        return "明显偏少"
    if ratio < 0.6:
        return "偏少"
    if ratio < 1.0:
        return "正常"
    return "超标"


def _rhr_label(current: float, baseline: float | None) -> str:
    if not baseline:
        return ""
    diff = current - baseline
    if diff >= 8:
        return "明显偏高"
    if diff >= 4:
        return "偏高"
    if diff <= -6:
        return "偏低"
    return "正常"


class Perception:
    def __init__(self, store: HealthStore, config: HealthConfig):
        self.store = store
        self.config = config

    # ------------------------------------------------------------------ #

    def text(self, now: datetime | None = None) -> str:
        moment = now or now_cn()
        now_ts = int(moment.timestamp())
        latest = self.store.all_latest()
        if not latest and not self.store.samples("sleep", limit=1):
            return ""

        lines: list[str] = []
        sleep_line = self._sleep_line(latest, now_ts)
        if sleep_line:
            lines.append(sleep_line)
        activity_line = self._activity_line(latest)
        if activity_line:
            lines.append(activity_line)
        rhr_line = self._rhr_line(latest, now_ts)
        if rhr_line:
            lines.append(rhr_line)
        spo2_line = self._spo2_line(latest)
        if spo2_line:
            lines.append(spo2_line)
        week_line = self._week_line(now_ts)
        if week_line:
            lines.append(week_line)

        stale_line = self._stale_line(latest, now_ts)
        if stale_line:
            lines.append(stale_line)
        return "\n".join(lines)

    # ------------------------------------------------------------------ #

    def _sleep_line(self, latest: dict[str, tuple[int, dict[str, Any]]], now_ts: int) -> str:
        item = latest.get("sleep")
        if not item:
            return ""
        ts, payload = item
        total = float(payload.get("total") or 0)
        if total <= 0 or now_ts - ts > 30 * 3600:
            return ""
        bits = [f"睡了 {fmt_minutes(total)}（{_sleep_label(total)}）"]
        if payload.get("score"):
            bits.append(f"评分 {int(payload['score'])}")
        if payload.get("deep"):
            bits.append(f"深睡 {fmt_minutes(payload['deep'])}")
        if payload.get("bedtime"):
            bits.append(f"入睡 {fmt_clock(payload['bedtime'])}")
        return "【昨夜】" + "，".join(bits)

    def _activity_line(self, latest: dict[str, tuple[int, dict[str, Any]]]) -> str:
        item = latest.get("steps")
        if not item:
            return ""
        _, payload = item
        steps = int(payload.get("steps") or 0)
        goal = int(payload.get("goal") or DEFAULT_GOAL)
        distance = int(payload.get("distance") or 0)
        tail = f"目标 {goal}"
        if distance:
            tail += f"，{distance / 1000:.1f} 公里" if distance >= 1000 else f"，{distance} 米"
        return f"【活动】步数 {steps}（{_steps_label(steps, goal)}），{tail}"

    def _rhr_line(
        self, latest: dict[str, tuple[int, dict[str, Any]]], now_ts: int
    ) -> str:
        item = latest.get("heart_rate")
        if not item:
            return ""
        _, payload = item
        current = payload.get("avg_rhr") or payload.get("bpm") or payload.get("avg_hr")
        if not current:
            return ""
        since = now_ts - 14 * 86400
        history = [
            sample
            for sample in self.store.samples("heart_rate", limit=60)
            if int(sample.get("time") or 0) >= since
        ]
        baseline = _median(
            [float(sample.get("avg_rhr") or 0) for sample in history if sample.get("day")]
        )
        label = _rhr_label(float(current), baseline)
        if baseline:
            text = f"【静息心率】{int(current)}（近两周基线 {int(baseline)}"
            return text + (f"，{label}）" if label and label != "正常" else "）")
        return f"【静息心率】{int(current)}"

    def _spo2_line(self, latest: dict[str, tuple[int, dict[str, Any]]]) -> str:
        item = latest.get("spo2")
        if not item:
            return ""
        _, payload = item
        average = payload.get("avg") or payload.get("spo2")
        if not average:
            return ""
        bits = [f"平均 {int(average)}"]
        if payload.get("min"):
            bits.append(f"最低 {int(payload['min'])}")
        text = "【血氧】" + "，".join(bits)
        if payload.get("min") and int(payload["min"]) < 92:
            text += "（偏低）"
        return text

    def _week_line(self, now_ts: int) -> str:
        samples = self.store.samples("sleep", limit=20)
        if len(samples) < 4:
            return ""
        per_day: dict[str, float] = {}
        for sample in samples:
            total = float(sample.get("total") or 0)
            day = sample.get("day") or ""
            if total and day:
                per_day[day] = total
        days = sorted(per_day)
        if len(days) < 4:
            return ""
        recent_days = [day for day in days if now_ts - self._day_ts(day) <= 7 * 86400]
        older_days = [day for day in days if 7 * 86400 < now_ts - self._day_ts(day) <= 14 * 86400]
        if not recent_days or not older_days:
            return ""
        recent = sum(per_day[day] for day in recent_days) / len(recent_days)
        older = sum(per_day[day] for day in older_days) / len(older_days)
        delta = recent - older
        if abs(delta) < 15:
            return f"【近一周】平均睡 {fmt_minutes(recent)}/天（和前一周差不多）"
        trend = "少" if delta < 0 else "多"
        return f"【近一周】平均睡 {fmt_minutes(recent)}/天（比前一周{trend} {fmt_minutes(abs(delta))}）"

    @staticmethod
    def _day_ts(day: str) -> int:
        try:
            return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=TZ_CN).timestamp())
        except ValueError:
            return 0

    def _stale_line(
        self, latest: dict[str, tuple[int, dict[str, Any]]], now_ts: int
    ) -> str:
        # 优先用上游（亲友列表里的 latest_data_time）；按天聚合的 ts 是 00:00，
        # 拿它算新鲜度会永远显示「十几小时没同步」。
        upstream = self.store.meta("latest_data_time", "0")
        try:
            newest = int(upstream or 0)
        except ValueError:
            newest = 0
        if not newest:
            newest = max((ts for ts, _ in latest.values()), default=0)
        if not newest:
            return ""
        lag = now_ts - newest
        if lag <= self.config.stale_hours * 3600:
            return ""
        hours = lag / 3600
        span = f"{hours:.0f} 小时" if hours < 48 else f"{hours / 24:.0f} 天"
        return (
            f"（手环数据停在 {fmt_clock(newest, with_date=True)}，已经 {span}没新数据——"
            "手机可能没连上手环，别把上面这些当成今天的状态）"
        )
