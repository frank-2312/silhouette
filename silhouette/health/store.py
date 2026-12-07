"""手环数据的本地库（SQLite / WAL）。

四张表各管一件事：

* ``samples``  —— 按天/按时间戳的历史，主键天然幂等，重复拉取不会翻倍
* ``latest``   —— 当前值，同时充当「指纹」来源
* ``events``   —— 待消费的事件队列，``UNIQUE(uid,kind,data_at)`` 保证同一件事只入队一次
* ``meta``     —— 键值小抽屉：上次同步、是否要重新登录、上一轮的快照

设计前提：**采集和判断不交给 LLM**。这里只存事实，判断在 ``perception``。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from silhouette.utils import day_of, ensure_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    uid     INTEGER NOT NULL,
    key     TEXT    NOT NULL,
    ts      INTEGER NOT NULL,
    day     TEXT    NOT NULL,
    payload TEXT    NOT NULL,
    PRIMARY KEY (uid, key, ts)
);
CREATE INDEX IF NOT EXISTS idx_samples_key_day ON samples(key, day);

CREATE TABLE IF NOT EXISTS latest (
    uid        INTEGER NOT NULL,
    key        TEXT    NOT NULL,
    ts         INTEGER NOT NULL,
    payload    TEXT    NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (uid, key)
);

CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    uid         INTEGER NOT NULL,
    kind        TEXT    NOT NULL,
    priority    TEXT    NOT NULL,
    occurred_at INTEGER NOT NULL,
    data_at     INTEGER NOT NULL,
    payload     TEXT    NOT NULL DEFAULT '{}',
    created_at  INTEGER NOT NULL,
    consumed_at INTEGER,
    UNIQUE (uid, kind, data_at)
);
CREATE INDEX IF NOT EXISTS idx_events_pending ON events(consumed_at, id);

CREATE TABLE IF NOT EXISTS meta (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);
"""


@dataclass
class EventRow:
    id: int
    uid: int
    kind: str
    priority: str
    occurred_at: int
    data_at: int
    payload: dict[str, Any]

    @property
    def high(self) -> bool:
        return self.priority == "high"


class HealthStore:
    def __init__(self, db_path: Path | str):
        self.path = Path(db_path).expanduser()
        ensure_dir(self.path.parent)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(SCHEMA)
            self._conn.commit()
        logger.debug("健康库就绪：{}", self.path)

    # ------------------------------------------------------------------ #
    # 写
    # ------------------------------------------------------------------ #

    def upsert_sample(self, uid: int, key: str, ts: int, payload: dict[str, Any]) -> None:
        if not ts:
            return
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO samples(uid, key, ts, day, payload) VALUES (?,?,?,?,?)",
                (int(uid), key, int(ts), day_of(ts), json.dumps(payload, ensure_ascii=False)),
            )
            self._conn.commit()

    def upsert_samples(self, uid: int, key: str, rows: list[tuple[int, dict[str, Any]]]) -> int:
        written = 0
        with self._lock:
            for ts, payload in rows:
                if not ts:
                    continue
                self._conn.execute(
                    "INSERT OR REPLACE INTO samples(uid, key, ts, day, payload) VALUES (?,?,?,?,?)",
                    (int(uid), key, int(ts), day_of(ts), json.dumps(payload, ensure_ascii=False)),
                )
                written += 1
            self._conn.commit()
        return written

    def upsert_latest(self, uid: int, key: str, ts: int, payload: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO latest(uid, key, ts, payload, updated_at) VALUES (?,?,?,?,?)",
                (
                    int(uid),
                    key,
                    int(ts or 0),
                    json.dumps(payload, ensure_ascii=False),
                    int(time.time()),
                ),
            )
            self._conn.commit()

    def enqueue_event(
        self,
        uid: int,
        kind: str,
        priority: str,
        occurred_at: int,
        data_at: int,
        payload: dict[str, Any] | None = None,
    ) -> bool:
        """同一事件只入队一次。返回是否真的插进去了。"""
        with self._lock:
            cursor = self._conn.execute(
                "INSERT OR IGNORE INTO events"
                "(uid, kind, priority, occurred_at, data_at, payload, created_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (
                    int(uid),
                    kind,
                    priority,
                    int(occurred_at),
                    int(data_at),
                    json.dumps(payload or {}, ensure_ascii=False),
                    int(time.time()),
                ),
            )
            self._conn.commit()
            return cursor.rowcount > 0

    def mark_consumed(self, event_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE events SET consumed_at = ? WHERE id = ?", (int(time.time()), int(event_id))
            )
            self._conn.commit()

    def set_meta(self, key: str, value: Any) -> None:
        raw = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        with self._lock:
            self._conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES (?,?)", (key, raw))
            self._conn.commit()

    # ------------------------------------------------------------------ #
    # 读
    # ------------------------------------------------------------------ #

    def latest(self, key: str) -> tuple[int, dict[str, Any]] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT ts, payload FROM latest WHERE key = ? ORDER BY updated_at DESC LIMIT 1",
                (key,),
            ).fetchone()
        if row is None:
            return None
        return int(row["ts"]), json.loads(row["payload"])

    def all_latest(self) -> dict[str, tuple[int, dict[str, Any]]]:
        with self._lock:
            rows = self._conn.execute("SELECT key, ts, payload FROM latest").fetchall()
        return {row["key"]: (int(row["ts"]), json.loads(row["payload"])) for row in rows}

    def latest_ts(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT MAX(ts) AS ts FROM latest").fetchone()
        return int(row["ts"] or 0) if row else 0

    def samples(self, key: str, *, since_day: str | None = None, limit: int = 60) -> list[dict[str, Any]]:
        query = "SELECT ts, day, payload FROM samples WHERE key = ?"
        params: list[Any] = [key]
        if since_day:
            query += " AND day >= ?"
            params.append(since_day)
        query += " ORDER BY ts DESC LIMIT ?"
        params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        out = []
        for row in rows:
            item = json.loads(row["payload"])
            if not item.get("time"):
                item["time"] = int(row["ts"])
            item["day"] = row["day"]
            out.append(item)
        return out

    def samples_by_day(self, key: str, days: int = 14) -> list[dict[str, Any]]:
        rows = self.samples(key, limit=max(days, 1))
        return list(reversed(rows))

    def pending_events(self, limit: int = 5) -> list[EventRow]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, uid, kind, priority, occurred_at, data_at, payload FROM events"
                " WHERE consumed_at IS NULL ORDER BY id ASC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [
            EventRow(
                id=int(row["id"]),
                uid=int(row["uid"]),
                kind=row["kind"],
                priority=row["priority"],
                occurred_at=int(row["occurred_at"]),
                data_at=int(row["data_at"]),
                payload=json.loads(row["payload"]),
            )
            for row in rows
        ]

    def meta(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._conn.execute("SELECT v FROM meta WHERE k = ?", (key,)).fetchone()
        return row["v"] if row else default

    def fingerprint(self) -> str:
        """各指标 ``(key, latest ts)`` 的 sha256 前 16 位。

        指纹不变 = 数据没动 = 不进检测、不调模型。这是成本闸门。
        """
        with self._lock:
            rows = self._conn.execute("SELECT key, ts FROM latest ORDER BY key").fetchall()
        digest = hashlib.sha256()
        for row in rows:
            digest.update(f"{row['key']}:{row['ts']};".encode())
        return digest.hexdigest()[:16]

    def counts(self) -> dict[str, int]:
        with self._lock:
            samples = self._conn.execute("SELECT COUNT(*) AS n FROM samples").fetchone()["n"]
            events = self._conn.execute(
                "SELECT COUNT(*) AS n FROM events WHERE consumed_at IS NULL"
            ).fetchone()["n"]
            latest = self._conn.execute("SELECT COUNT(*) AS n FROM latest").fetchone()["n"]
        return {"samples": int(samples), "pending_events": int(events), "latest": int(latest)}

    def close(self) -> None:
        with self._lock:
            self._conn.close()
