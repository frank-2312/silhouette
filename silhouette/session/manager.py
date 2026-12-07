"""会话历史。

JSONL 落盘，一行一条消息 + 首行元数据。history 是 append-only 的：整理只写
MEMORY/HISTORY，不改消息列表，这样 KV cache 不会一直失效。

和 nanobot 一样保留 ``last_consolidated``：它同时是「哪些消息已经进了记忆」的
水位线，以及喂给模型的窗口起点。
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

from silhouette.utils import ensure_dir, safe_filename


@dataclass
class Session:
    key: str
    messages: list[dict[str, Any]] = field(default_factory=list)
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)
    metadata: dict[str, Any] = field(default_factory=dict)
    last_consolidated: int = 0

    def add_message(self, role: str, content: str, **kwargs: Any) -> None:
        self.messages.append(
            {
                "role": role,
                "content": content,
                "timestamp": datetime.now().isoformat(),
                **kwargs,
            }
        )
        self.updated_at = datetime.now()

    def get_history(self, max_messages: int = 100) -> list[dict[str, Any]]:
        """给模型看的历史：从水位线起，切到最近 N 条，且以 user 开头。

        以 user 开头是为了避免孤立的 tool 消息——有的 provider 会直接 400。
        """
        pending = self.messages[self.last_consolidated :]
        sliced = pending[-max_messages:]
        for index, message in enumerate(sliced):
            if message.get("role") == "user":
                sliced = sliced[index:]
                break

        out: list[dict[str, Any]] = []
        for message in sliced:
            entry: dict[str, Any] = {
                "role": message["role"],
                "content": message.get("content", ""),
            }
            for key in ("tool_calls", "tool_call_id", "name"):
                if key in message:
                    entry[key] = message[key]
            out.append(entry)
        return out

    def clear(self) -> None:
        self.messages = []
        self.last_consolidated = 0
        self.updated_at = datetime.now()


class SessionManager:
    def __init__(self, workspace: Path):
        self.workspace = Path(workspace).expanduser()
        self.sessions_dir = ensure_dir(self.workspace / "sessions")
        self._cache: dict[str, Session] = {}

    def _path(self, key: str) -> Path:
        return self.sessions_dir / f"{safe_filename(key.replace(':', '_'))}.jsonl"

    def get_or_create(self, key: str) -> Session:
        if key in self._cache:
            return self._cache[key]
        session = self._load(key) or Session(key=key)
        self._cache[key] = session
        return session

    def _load(self, key: str) -> Session | None:
        path = self._path(key)
        if not path.exists():
            return None
        try:
            messages: list[dict[str, Any]] = []
            metadata: dict[str, Any] = {}
            created_at: datetime | None = None
            last_consolidated = 0
            with open(path, encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    data = json.loads(line)
                    if data.get("_type") == "metadata":
                        metadata = data.get("metadata", {})
                        last_consolidated = int(data.get("last_consolidated", 0) or 0)
                        if data.get("created_at"):
                            created_at = datetime.fromisoformat(data["created_at"])
                    else:
                        messages.append(data)
            return Session(
                key=key,
                messages=messages,
                created_at=created_at or datetime.now(),
                metadata=metadata,
                last_consolidated=last_consolidated,
            )
        except Exception as exc:
            logger.warning("会话 {} 读不出来，按新会话处理：{}", key, exc)
            return None

    def save(self, session: Session) -> None:
        path = self._path(session.key)
        tmp = path.with_suffix(".jsonl.tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {
                        "_type": "metadata",
                        "key": session.key,
                        "created_at": session.created_at.isoformat(),
                        "updated_at": session.updated_at.isoformat(),
                        "metadata": session.metadata,
                        "last_consolidated": session.last_consolidated,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            for message in session.messages:
                handle.write(json.dumps(message, ensure_ascii=False) + "\n")
        shutil.move(str(tmp), str(path))
        self._cache[session.key] = session

    def invalidate(self, key: str) -> None:
        self._cache.pop(key, None)

    def list_sessions(self) -> list[dict[str, Any]]:
        sessions: list[dict[str, Any]] = []
        for path in self.sessions_dir.glob("*.jsonl"):
            try:
                with open(path, encoding="utf-8") as handle:
                    first = handle.readline().strip()
                if not first:
                    continue
                data = json.loads(first)
                if data.get("_type") == "metadata":
                    sessions.append(
                        {
                            "key": data.get("key") or path.stem.replace("_", ":", 1),
                            "updated_at": data.get("updated_at") or "",
                        }
                    )
            except Exception:
                continue
        return sorted(sessions, key=lambda item: item.get("updated_at", ""), reverse=True)
