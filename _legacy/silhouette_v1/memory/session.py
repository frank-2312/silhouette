"""对话历史（会话）。

和 Memory 分开：这里是"刚才说了什么"，用完就滑出窗口；Memory 是"他是个
什么样的人"，长期留存。混在一起会让 prompt 越来越长。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from loguru import logger

from silhouette.utils import safe_filename

# 一个会话留多少条消息。history() 只用最近 12 条，剩下的纯粹是历史包袱：
# 不裁剪的话 messages 会一直长，而 save() 是整文件重写，越跑越慢。
MAX_MESSAGES = 400


@dataclass
class Session:
    key: str
    messages: list[dict] = field(default_factory=list)
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)

    def append(self, role: str, content: str, **extra) -> None:
        if not content:
            return
        self.messages.append(
            {"role": role, "content": content, "timestamp": datetime.now().isoformat(), **extra}
        )
        if len(self.messages) > MAX_MESSAGES:
            del self.messages[: len(self.messages) - MAX_MESSAGES]
        self.updated_at = datetime.now()

    def history(self, limit: int = 12) -> list[dict[str, str]]:
        """给 LLM 的干净历史：只留 role/content，丢掉时间戳等元数据。"""
        picked = self.messages[-limit:] if limit > 0 else list(self.messages)
        # 保证第一条是 user，避免某些端点在 system 后紧跟 assistant 就报错
        while picked and picked[0].get("role") != "user":
            picked = picked[1:]
        out = []
        for message in picked:
            role = message.get("role")
            if role not in ("user", "assistant"):
                continue
            content = (message.get("content") or "").strip()
            if content:
                out.append({"role": role, "content": content})
        return out

    def clear(self) -> None:
        self.messages = []
        self.updated_at = datetime.now()

    def last_user_at(self) -> datetime | None:
        for message in reversed(self.messages):
            if message.get("role") == "user" and message.get("timestamp"):
                try:
                    return datetime.fromisoformat(message["timestamp"])
                except ValueError:
                    return None
        return None


class SessionStore:
    def __init__(self, sessions_dir: Path):
        self.dir = Path(sessions_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._cache: dict[str, Session] = {}

    def _path(self, key: str) -> Path:
        return self.dir / f"{safe_filename(key.replace(':', '_'))}.jsonl"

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
            messages: list[dict] = []
            created_at = datetime.now()
            with open(path, encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    data = json.loads(line)
                    if data.get("_type") == "metadata":
                        created_at = datetime.fromisoformat(data["created_at"])
                    else:
                        messages.append(data)
            return Session(key=key, messages=messages, created_at=created_at)
        except Exception as exc:
            logger.warning("会话读取失败 {}: {}", key, exc)
            return None

    def save(self, session: Session) -> None:
        path = self._path(session.key)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {
                        "_type": "metadata",
                        "key": session.key,
                        "created_at": session.created_at.isoformat(),
                        "updated_at": session.updated_at.isoformat(),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            for message in session.messages:
                handle.write(json.dumps(message, ensure_ascii=False) + "\n")
        self._cache[session.key] = session

    def clear(self, key: str) -> Session:
        session = self.get_or_create(key)
        session.clear()
        self.save(session)
        return session
