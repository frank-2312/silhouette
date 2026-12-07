"""SQLite 连接与表结构。

一个单用户 bot，不需要连接池。所有写入都在事件循环线程里发生（每次都是
毫秒级），因此不做额外线程封装，换来的是调用方不用写 ``await``。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence

SCHEMA = """
CREATE TABLE IF NOT EXISTS facts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,
    key         TEXT NOT NULL,
    value       TEXT NOT NULL,
    confidence  REAL NOT NULL DEFAULT 0.6,
    weight      REAL NOT NULL DEFAULT 0.7,
    source      TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    UNIQUE(kind, key)
);
CREATE INDEX IF NOT EXISTS idx_facts_kind ON facts(kind);

CREATE TABLE IF NOT EXISTS memories (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    content         TEXT NOT NULL,
    kind            TEXT NOT NULL DEFAULT 'event',
    importance      REAL NOT NULL DEFAULT 0.5,
    weight          REAL NOT NULL DEFAULT 1.0,
    source          TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    last_recalled_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_memories_created ON memories(created_at);

CREATE TABLE IF NOT EXISTS habits (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    unit        TEXT NOT NULL DEFAULT '',
    target      REAL NOT NULL DEFAULT 0,
    aliases     TEXT NOT NULL DEFAULT '[]',
    active      INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS habit_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    habit_id    INTEGER NOT NULL REFERENCES habits(id) ON DELETE CASCADE,
    day         TEXT NOT NULL,
    amount      REAL NOT NULL,
    raw         TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    UNIQUE(habit_id, day)
);
CREATE INDEX IF NOT EXISTS idx_habit_logs_day ON habit_logs(day);

CREATE TABLE IF NOT EXISTS courses (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    weekday     INTEGER NOT NULL,
    start       TEXT NOT NULL,
    end         TEXT NOT NULL,
    name        TEXT NOT NULL,
    location    TEXT NOT NULL DEFAULT '',
    weeks       TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_courses_weekday ON courses(weekday);

CREATE TABLE IF NOT EXISTS agenda (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    day         TEXT NOT NULL,
    start       TEXT NOT NULL DEFAULT '',
    title       TEXT NOT NULL,
    note        TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_agenda_day ON agenda(day);

CREATE TABLE IF NOT EXISTS proactive_state (
    scene       TEXT NOT NULL,
    day         TEXT NOT NULL,
    decided     INTEGER NOT NULL DEFAULT 0,
    fire_at     TEXT,
    fired       INTEGER NOT NULL DEFAULT 0,
    fired_at    TEXT,
    created_at  TEXT NOT NULL,
    PRIMARY KEY(scene, day)
);

CREATE TABLE IF NOT EXISTS keyvalue (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
"""


class Database:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        # 常驻进程和 CLI 会同时开库：WAL 让读不阻塞写，但两个写仍会撞车。
        # 等 5 秒而不是立刻抛 "database is locked"，部署后手动敲命令才不会莫名其妙失败。
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        return list(self._conn.execute(sql, params).fetchall())

    def one(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        return self._conn.execute(sql, params).fetchone()

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        cursor = self._conn.execute(sql, params)
        self._conn.commit()
        return int(cursor.lastrowid or 0)

    def execute_many(self, sql: str, rows: Sequence[Sequence[Any]]) -> None:
        self._conn.executemany(sql, rows)
        self._conn.commit()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        try:
            yield self._conn
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def close(self) -> None:
        self._conn.close()
