"""Memory 层的唯一入口。

上面三层（Gateway / Orchestrator / Agent）只跟 ``MemoryStore`` 打交道，
不知道底下是 SQLite 还是别的。四个职责：

1. 结构化事实 —— 精确查询（作息、偏好、在学什么）
2. 记忆片段 —— 模糊召回（带衰减打分）
3. 习惯 / 课表 / 日程 —— 业务数据
4. 主动消息状态 —— 每天掷过的骰子得记住，否则每次 tick 都重掷就成了必发

画像摘要不进库，落在 ``profile.md``：它是给人看的，也方便手动改。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from loguru import logger

from silhouette.clock import Clock
from silhouette.config.schema import Profile
from silhouette.memory.db import Database
from silhouette.memory.decay import decayed_weight, overlap, tokenize


@dataclass
class Fact:
    id: int
    kind: str
    key: str
    value: str
    confidence: float
    weight: float
    effective: float
    last_seen: datetime


@dataclass
class Memory:
    id: int
    content: str
    kind: str
    importance: float
    created_at: datetime
    score: float = 0.0


@dataclass
class Habit:
    id: int
    name: str
    unit: str
    target: float
    aliases: list[str]


@dataclass
class HabitProgress:
    habit: Habit
    amount: float
    done: bool
    streak: int
    done_last_7: int
    trend: str

    def summary(self) -> str:
        parts = [f"{self.habit.name} 今天 {_num(self.amount)}"]
        if self.habit.target:
            parts[0] += f"/{_num(self.habit.target)} {self.habit.unit}".rstrip()
            gap = self.habit.target - self.amount
            if gap > 0:
                parts.append(f"还差 {_num(gap)} {self.habit.unit}".rstrip())
            else:
                parts.append("达标了")
        elif self.habit.unit:
            parts[0] += f" {self.habit.unit}"
        if self.streak >= 2:
            parts.append(f"连续 {self.streak} 天")
        if self.trend:
            parts.append(self.trend)
        return "，".join(parts)


def _num(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _parse(value: str | None, fallback: datetime | None = None) -> datetime:
    if not value:
        return fallback or datetime.now()
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return fallback or datetime.now()


class MemoryStore:
    def __init__(self, db: Database, workspace: Path, clock: Clock | None = None, summary_file: str = "profile.md"):
        self.db = db
        self.workspace = Path(workspace)
        self.clock = clock or Clock()
        self.summary_path = self.workspace / summary_file

    # ------------------------------------------------------------------ #
    # 画像摘要
    # ------------------------------------------------------------------ #

    def read_summary(self) -> str:
        if self.summary_path.exists():
            return self.summary_path.read_text(encoding="utf-8").strip()
        return ""

    def write_summary(self, text: str) -> None:
        self.summary_path.parent.mkdir(parents=True, exist_ok=True)
        self.summary_path.write_text(text.strip() + "\n", encoding="utf-8")

    # ------------------------------------------------------------------ #
    # 事实
    # ------------------------------------------------------------------ #

    def upsert_fact(
        self,
        kind: str,
        key: str,
        value: str,
        confidence: float = 0.6,
        source: str = "",
        now: datetime | None = None,
    ) -> None:
        kind = (kind or "fact").strip().lower()
        key = re.sub(r"\s+", "_", (key or "").strip().lower())[:80]
        value = (value or "").strip()[:300]
        if not key or not value:
            return
        stamp = _iso(now or self.clock.now())
        self.db.execute(
            """
            INSERT INTO facts (kind, key, value, confidence, weight, source,
                               created_at, updated_at, last_seen_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(kind, key) DO UPDATE SET
                value        = excluded.value,
                confidence   = MAX(facts.confidence, excluded.confidence),
                weight       = MIN(1.0, facts.weight + 0.15),
                updated_at   = excluded.updated_at,
                last_seen_at = excluded.last_seen_at
            """,
            (kind, key, value, max(0.0, min(1.0, confidence)), 0.7, source, stamp, stamp, stamp),
        )

    def recall_facts(self, query: str = "", limit: int = 8) -> list[Fact]:
        now = self.clock.now()
        rows = self.db.query(
            "SELECT * FROM facts ORDER BY last_seen_at DESC LIMIT 300"
        )
        query_tokens = tokenize(query)
        scored: list[Fact] = []
        for row in rows:
            effective = decayed_weight(row["weight"], _parse(row["last_seen_at"]), now, row["kind"])
            if effective < 0.12:
                continue
            relevance = overlap(query_tokens, f"{row['key']} {row['value']}") if query_tokens else 0.0
            fact = Fact(
                id=row["id"],
                kind=row["kind"],
                key=row["key"],
                value=row["value"],
                confidence=row["confidence"],
                weight=row["weight"],
                effective=effective,
                last_seen=_parse(row["last_seen_at"]),
            )
            fact.effective = effective * (0.35 + 0.65 * relevance) if query_tokens else effective
            scored.append(fact)

        scored.sort(key=lambda f: f.effective, reverse=True)
        return scored[:limit]

    def facts_of(self, kind: str, limit: int = 20) -> list[Fact]:
        rows = self.db.query(
            "SELECT * FROM facts WHERE kind = ? ORDER BY last_seen_at DESC LIMIT ?",
            (kind, limit),
        )
        now = self.clock.now()
        return [
            Fact(
                id=row["id"],
                kind=row["kind"],
                key=row["key"],
                value=row["value"],
                confidence=row["confidence"],
                weight=row["weight"],
                effective=decayed_weight(row["weight"], _parse(row["last_seen_at"]), now, row["kind"]),
                last_seen=_parse(row["last_seen_at"]),
            )
            for row in rows
        ]

    def forget_fact(self, kind: str, key: str) -> bool:
        cursor = self.db.connection.execute("DELETE FROM facts WHERE kind = ? AND key = ?", (kind, key))
        self.db.connection.commit()
        return cursor.rowcount > 0

    # ------------------------------------------------------------------ #
    # 记忆片段
    # ------------------------------------------------------------------ #

    def add_memory(
        self,
        content: str,
        kind: str = "event",
        importance: float = 0.5,
        source: str = "",
        now: datetime | None = None,
    ) -> int:
        content = (content or "").strip()[:500]
        if not content:
            return 0
        stamp = _iso(now or self.clock.now())
        existing = self.db.one(
            "SELECT id FROM memories WHERE lower(content) = lower(?) AND created_at >= ?",
            (content, _iso((now or self.clock.now()) - timedelta(days=7))),
        )
        if existing:
            self.db.execute(
                "UPDATE memories SET weight = MIN(1.0, weight + 0.2), created_at = ? WHERE id = ?",
                (stamp, existing["id"]),
            )
            return int(existing["id"])
        return self.db.execute(
            "INSERT INTO memories (content, kind, importance, weight, source, created_at)"
            " VALUES (?, ?, ?, 1.0, ?, ?)",
            (content, kind, max(0.0, min(1.0, importance)), source, stamp),
        )

    def recall_memories(self, query: str, limit: int = 8) -> list[Memory]:
        now = self.clock.now()
        rows = self.db.query(
            "SELECT * FROM memories ORDER BY created_at DESC LIMIT 400"
        )
        query_tokens = tokenize(query)
        scored: list[Memory] = []
        for row in rows:
            created = _parse(row["created_at"])
            decay = decayed_weight(row["weight"], created, now, row["kind"])
            relevance = overlap(query_tokens, row["content"]) if query_tokens else 0.0
            score = decay * (0.4 + 0.6 * row["importance"]) * (0.3 + 0.7 * relevance)
            if query_tokens and relevance <= 0:
                continue
            if decay < 0.1:
                continue
            scored.append(
                Memory(
                    id=row["id"],
                    content=row["content"],
                    kind=row["kind"],
                    importance=row["importance"],
                    created_at=created,
                    score=score,
                )
            )

        scored.sort(key=lambda m: (m.score, m.created_at), reverse=True)
        picked = scored[:limit]
        if picked:
            self.db.execute_many(
                "UPDATE memories SET last_recalled_at = ?, weight = MIN(1.0, weight + 0.05) WHERE id = ?",
                [(_iso(now), m.id) for m in picked],
            )
        return picked

    def recent_memories(self, limit: int = 8) -> list[Memory]:
        rows = self.db.query("SELECT * FROM memories ORDER BY created_at DESC LIMIT ?", (limit,))
        return [
            Memory(
                id=row["id"],
                content=row["content"],
                kind=row["kind"],
                importance=row["importance"],
                created_at=_parse(row["created_at"]),
            )
            for row in rows
        ]

    def memory_count_since(self, moment: datetime) -> int:
        row = self.db.one(
            "SELECT COUNT(*) AS n FROM memories WHERE created_at >= ?", (_iso(moment),)
        )
        return int(row["n"]) if row else 0

    def memory_total(self) -> int:
        row = self.db.one("SELECT COUNT(*) AS n FROM memories")
        return int(row["n"]) if row else 0

    def prune_memories(self, min_effective: float = 0.05, keep: int = 800) -> int:
        now = self.clock.now()
        rows = self.db.query("SELECT id, kind, weight, created_at FROM memories")
        stale = [
            row["id"]
            for row in rows
            if decayed_weight(row["weight"], _parse(row["created_at"]), now, row["kind"])
            < min_effective
        ]
        if len(rows) - len(stale) > keep:
            survivors = [r for r in rows if r["id"] not in set(stale)]
            survivors.sort(key=lambda r: r["created_at"], reverse=True)
            stale += [r["id"] for r in survivors[keep:]]
        if not stale:
            return 0
        self.db.execute_many("DELETE FROM memories WHERE id = ?", [(i,) for i in stale])
        return len(stale)

    # ------------------------------------------------------------------ #
    # 习惯
    # ------------------------------------------------------------------ #

    def ensure_habit(
        self,
        name: str,
        unit: str = "",
        target: float = 0,
        aliases: Iterable[str] | None = None,
    ) -> int:
        name = (name or "").strip()[:40]
        if not name:
            return 0
        alias_list = [a.strip() for a in (aliases or []) if a and a.strip()]
        row = self.db.one("SELECT * FROM habits WHERE name = ?", (name,))
        if row:
            merged = sorted(set(json.loads(row["aliases"] or "[]")) | set(alias_list))
            self.db.execute(
                "UPDATE habits SET aliases = ?, unit = COALESCE(NULLIF(?, ''), unit),"
                " target = CASE WHEN ? > 0 THEN ? ELSE target END WHERE id = ?",
                (json.dumps(merged, ensure_ascii=False), unit, target, target, row["id"]),
            )
            return int(row["id"])
        return self.db.execute(
            "INSERT INTO habits (name, unit, target, aliases, created_at) VALUES (?, ?, ?, ?, ?)",
            (
                name,
                unit,
                max(0.0, float(target)),
                json.dumps(alias_list, ensure_ascii=False),
                _iso(self.clock.now()),
            ),
        )

    def _habit_from_row(self, row: Any) -> Habit:
        return Habit(
            id=row["id"],
            name=row["name"],
            unit=row["unit"],
            target=row["target"],
            aliases=json.loads(row["aliases"] or "[]"),
        )

    def list_habits(self) -> list[Habit]:
        rows = self.db.query("SELECT * FROM habits WHERE active = 1 ORDER BY id")
        return [self._habit_from_row(row) for row in rows]

    def get_habit(self, name: str) -> Habit | None:
        row = self.db.one("SELECT * FROM habits WHERE name = ?", ((name or "").strip(),))
        return self._habit_from_row(row) if row else None

    def find_habit(self, text: str) -> Habit | None:
        """按名字或别名找习惯，最长匹配优先（"引体向上" 胜过 "引体"）。"""
        haystack = (text or "").lower()
        if not haystack:
            return None
        best: tuple[int, Habit] | None = None
        for habit in self.list_habits():
            for token in {habit.name, *habit.aliases}:
                token = (token or "").strip().lower()
                if token and token in haystack:
                    if best is None or len(token) > best[0]:
                        best = (len(token), habit)
        return best[1] if best else None

    def log_habit(
        self,
        habit_id: int,
        day: date,
        amount: float,
        raw: str = "",
        now: datetime | None = None,
    ) -> float:
        """同一天多次打卡累加，返回当天累计值。"""
        stamp = _iso(now or self.clock.now())
        self.db.execute(
            """
            INSERT INTO habit_logs (habit_id, day, amount, raw, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(habit_id, day) DO UPDATE SET
                amount = habit_logs.amount + excluded.amount,
                raw    = excluded.raw,
                created_at = excluded.created_at
            """,
            (habit_id, day.isoformat(), float(amount), raw[:200], stamp),
        )
        row = self.db.one(
            "SELECT amount FROM habit_logs WHERE habit_id = ? AND day = ?",
            (habit_id, day.isoformat()),
        )
        return float(row["amount"]) if row else float(amount)

    def habit_amount(self, habit_id: int, day: date) -> float:
        row = self.db.one(
            "SELECT amount FROM habit_logs WHERE habit_id = ? AND day = ?",
            (habit_id, day.isoformat()),
        )
        return float(row["amount"]) if row else 0.0

    def habit_streak(self, habit: Habit, today: date) -> int:
        goal = habit.target if habit.target > 0 else 1.0
        streak = 0
        cursor = today
        if self.habit_amount(habit.id, today) < goal:
            cursor = today - timedelta(days=1)
        while streak < 400:
            if self.habit_amount(habit.id, cursor) >= goal:
                streak += 1
                cursor -= timedelta(days=1)
            else:
                break
        return streak

    def habit_trend(self, habit: Habit, today: date, span: int = 21) -> str:
        """从近三周数据里挑一个最显眼的模式，只说一句。"""
        rows = self.db.query(
            "SELECT day, amount FROM habit_logs WHERE habit_id = ? AND day >= ? AND day <= ?",
            (habit.id, (today - timedelta(days=span - 1)).isoformat(), today.isoformat()),
        )
        by_day = {row["day"]: float(row["amount"]) for row in rows}
        goal = habit.target if habit.target > 0 else 1.0

        weekend_total = weekend_done = weekday_total = weekday_done = 0
        cursor = today - timedelta(days=span - 1)
        while cursor <= today:
            hit = by_day.get(cursor.isoformat(), 0.0) >= goal
            if cursor.weekday() >= 5:
                weekend_total += 1
                weekend_done += int(hit)
            else:
                weekday_total += 1
                weekday_done += int(hit)
            cursor += timedelta(days=1)

        weekend_rate = weekend_done / weekend_total if weekend_total else 0.0
        weekday_rate = weekday_done / weekday_total if weekday_total else 0.0
        if weekend_total >= 2 and weekday_rate - weekend_rate >= 0.35:
            return "周末容易断"
        if weekday_rate >= 0.8:
            return "挺稳的"
        if weekday_rate <= 0.25 and len(by_day) >= 3:
            return "最近有点散"

        # 连续几天后会断档？
        streak = best_streak = 0
        for offset in range(span - 1, -1, -1):
            day = today - timedelta(days=offset)
            if by_day.get(day.isoformat(), 0.0) >= goal:
                streak += 1
                best_streak = max(best_streak, streak)
            else:
                streak = 0
        if best_streak >= 3 and by_day.get(today.isoformat(), 0.0) < goal:
            return "连着几天之后就泄气了"
        return ""

    def habit_progress(self, day: date | None = None) -> list[HabitProgress]:
        today = day or self.clock.today()
        progress: list[HabitProgress] = []
        for habit in self.list_habits():
            amount = self.habit_amount(habit.id, today)
            goal = habit.target if habit.target > 0 else 1.0
            done_last_7 = 0
            for offset in range(7):
                if self.habit_amount(habit.id, today - timedelta(days=offset)) >= goal:
                    done_last_7 += 1
            progress.append(
                HabitProgress(
                    habit=habit,
                    amount=amount,
                    done=amount >= goal,
                    streak=self.habit_streak(habit, today),
                    done_last_7=done_last_7,
                    trend=self.habit_trend(habit, today),
                )
            )
        return progress

    def habit_history(self, habit_id: int, days: int = 14) -> list[str]:
        today = self.clock.today()
        rows = self.db.query(
            "SELECT day, amount FROM habit_logs WHERE habit_id = ? AND day >= ? ORDER BY day",
            (habit_id, (today - timedelta(days=days - 1)).isoformat()),
        )
        return [f"{row['day']}:{_num(row['amount'])}" for row in rows]

    # ------------------------------------------------------------------ #
    # 课表 / 日程
    # ------------------------------------------------------------------ #

    def replace_courses(self, items: list[dict]) -> int:
        self.db.execute("DELETE FROM courses")
        rows = []
        for item in items or []:
            weekday = item.get("weekday")
            if isinstance(weekday, str) and weekday.isdigit():
                weekday = int(weekday)
            if not isinstance(weekday, int):
                continue
            rows.append(
                (
                    weekday,
                    str(item.get("start") or ""),
                    str(item.get("end") or ""),
                    str(item.get("name") or "").strip(),
                    str(item.get("location") or "").strip(),
                    str(item.get("weeks") or "").strip(),
                )
            )
        rows = [row for row in rows if row[3]]
        if rows:
            self.db.execute_many(
                "INSERT INTO courses (weekday, start, end, name, location, weeks)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )
        return len(rows)

    def courses_on(self, day: date) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM courses WHERE weekday = ? ORDER BY start", (day.weekday() + 1,)
        )
        return [dict(row) for row in rows]

    def add_agenda(self, day: date, title: str, start: str = "", note: str = "") -> int:
        return self.db.execute(
            "INSERT INTO agenda (day, start, title, note) VALUES (?, ?, ?, ?)",
            (day.isoformat(), start, title.strip(), note.strip()),
        )

    def agenda_on(self, day: date) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM agenda WHERE day = ? ORDER BY start", (day.isoformat(),)
        )
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------ #
    # 主动消息状态
    # ------------------------------------------------------------------ #

    def proactive_state(self, scene: str, day: date) -> dict[str, Any] | None:
        row = self.db.one(
            "SELECT * FROM proactive_state WHERE scene = ? AND day = ?",
            (scene, day.isoformat()),
        )
        return dict(row) if row else None

    def save_proactive_decision(
        self, scene: str, day: date, decided: bool, fire_at: datetime | None
    ) -> None:
        self.db.execute(
            """
            INSERT INTO proactive_state (scene, day, decided, fire_at, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(scene, day) DO UPDATE SET
                decided = excluded.decided, fire_at = excluded.fire_at
            """,
            (
                scene,
                day.isoformat(),
                int(decided),
                _iso(fire_at) if fire_at else None,
                _iso(self.clock.now()),
            ),
        )

    def mark_proactive_fired(self, scene: str, day: date) -> None:
        now = self.clock.now()
        self.db.execute(
            """
            INSERT INTO proactive_state (scene, day, decided, fired, fired_at, created_at)
            VALUES (?, ?, 1, 1, ?, ?)
            ON CONFLICT(scene, day) DO UPDATE SET fired = 1, fired_at = excluded.fired_at
            """,
            (scene, day.isoformat(), _iso(now), _iso(now)),
        )

    def last_proactive_at(self) -> datetime | None:
        row = self.db.one(
            "SELECT MAX(fired_at) AS last FROM proactive_state WHERE fired = 1"
        )
        return _parse(row["last"]) if row and row["last"] else None

    def proactive_sent_on(self, day: date) -> int:
        row = self.db.one(
            "SELECT COUNT(*) AS n FROM proactive_state WHERE day = ? AND fired = 1",
            (day.isoformat(),),
        )
        return int(row["n"]) if row else 0

    def scene_last_fired(self, scene: str) -> datetime | None:
        row = self.db.one(
            "SELECT MAX(fired_at) AS last FROM proactive_state WHERE scene = ? AND fired = 1",
            (scene,),
        )
        return _parse(row["last"]) if row and row["last"] else None

    # ------------------------------------------------------------------ #
    # 键值 & 活跃度
    # ------------------------------------------------------------------ #

    def get_kv(self, key: str, default: str | None = None) -> str | None:
        row = self.db.one("SELECT value FROM keyvalue WHERE key = ?", (key,))
        return row["value"] if row else default

    def set_kv(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO keyvalue (key, value, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (key, value, _iso(self.clock.now())),
        )

    def note_activity(self, channel: str, chat_id: str, now: datetime | None = None) -> None:
        stamp = _iso(now or self.clock.now())
        self.set_kv("last_chat_channel", channel)
        self.set_kv("last_chat_id", chat_id)
        self.set_kv("last_chat_at", stamp)

    def last_activity(self) -> tuple[str, str, datetime] | None:
        channel = self.get_kv("last_chat_channel")
        chat_id = self.get_kv("last_chat_id")
        stamp = self.get_kv("last_chat_at")
        if not (channel and chat_id and stamp):
            return None
        return channel, chat_id, _parse(stamp)

    def last_user_message_at(self) -> datetime | None:
        activity = self.last_activity()
        return activity[2] if activity else None

    # ------------------------------------------------------------------ #
    # 初始化
    # ------------------------------------------------------------------ #

    def seed(self, profile: Profile) -> None:
        """把 profile.json 里声明的习惯/课表铺进库（只在缺失时补）。"""
        for item in profile.habits:
            if not isinstance(item, dict):
                continue
            self.ensure_habit(
                name=str(item.get("name") or ""),
                unit=str(item.get("unit") or ""),
                target=float(item.get("target") or 0),
                aliases=item.get("aliases") or [],
            )
        if profile.courses and not self.db.one("SELECT id FROM courses LIMIT 1"):
            count = self.replace_courses(profile.courses)
            logger.info("已导入 {} 节课", count)

    def close(self) -> None:
        self.db.close()
