"""open loops —— 「还没问完的事」。

这是主动开口最自然的钩子：不是「你今天步数不够」，而是「你上次说的那个面试
怎么样了」。所以它的优先级高于任何健康数据。

存成结构化 JSON 而不是塞进 MEMORY.md，理由是可操作：能 resolve、能排序、
能算衰减，也能在 prompt 里只带最近 6 条。
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

from silhouette.memory.decay import decayed_weight, overlap, tokenize
from silhouette.utils import ensure_dir, fmt_gap, now_cn

_EMOTION_WEIGHT = {"担心": 1.3, "焦虑": 1.3, "难过": 1.2, "烦": 1.1, "高兴": 1.0}


@dataclass
class OpenLoop:
    id: str
    text: str
    emotion: str = ""
    created_at: str = ""
    last_seen: str = ""
    mentions: int = 1
    resolved_at: str = ""

    @property
    def resolved(self) -> bool:
        return bool(self.resolved_at)

    def last_seen_dt(self) -> datetime:
        for raw in (self.last_seen, self.created_at):
            if raw:
                try:
                    return datetime.fromisoformat(raw)
                except ValueError:
                    continue
        return now_cn()


class OpenLoopStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        ensure_dir(self.path.parent)
        self._data: dict[str, Any] = {"next_id": 1, "loops": []}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            self._data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("open loops 读不出来，从空开始：{}", exc)
            self._data = {"next_id": 1, "loops": []}

    def _save(self) -> None:
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    # ------------------------------------------------------------------ #

    @property
    def loops(self) -> list[OpenLoop]:
        return [OpenLoop(**item) for item in self._data.get("loops", [])]

    def open_loops(self) -> list[OpenLoop]:
        return [loop for loop in self.loops if not loop.resolved]

    def add(self, text: str, emotion: str = "", now: datetime | None = None) -> OpenLoop | None:
        text = (text or "").strip()
        if len(text) < 2:
            return None
        stamp = (now or now_cn()).isoformat()
        for loop in self._data.get("loops", []):
            if loop.get("text") == text and not loop.get("resolved_at"):
                loop["mentions"] = int(loop.get("mentions", 1)) + 1
                loop["last_seen"] = stamp
                self._save()
                return OpenLoop(**loop)

        loop_id = f"L{int(self._data.get('next_id', 1))}"
        record = OpenLoop(
            id=loop_id,
            text=text,
            emotion=(emotion or "").strip(),
            created_at=stamp,
            last_seen=stamp,
        )
        self._data.setdefault("loops", []).append(asdict(record))
        self._data["next_id"] = int(loop_id[1:]) + 1
        self._save()
        return record

    def resolve(self, loop_id: str = "", text: str = "", now: datetime | None = None) -> bool:
        stamp = (now or now_cn()).isoformat()
        changed = False
        for loop in self._data.get("loops", []):
            if loop.get("resolved_at"):
                continue
            if (loop_id and loop.get("id") == loop_id) or (text and text in loop.get("text", "")):
                loop["resolved_at"] = stamp
                changed = True
        if changed:
            self._save()
        return changed

    def touch(self, loop_id: str, now: datetime | None = None) -> None:
        stamp = (now or now_cn()).isoformat()
        for loop in self._data.get("loops", []):
            if loop.get("id") == loop_id:
                loop["last_seen"] = stamp
                loop["mentions"] = int(loop.get("mentions", 1)) + 1
                self._save()
                return

    # ------------------------------------------------------------------ #

    def prioritized(
        self, *, limit: int = 6, query: str = "", now: datetime | None = None
    ) -> list[OpenLoop]:
        """按「情绪权重 × 时间衰减 + 关键词重合」排序，只取还开着的。"""
        moment = now or now_cn()
        tokens = tokenize(query)
        scored: list[tuple[float, OpenLoop]] = []
        for loop in self.open_loops():
            weight = _EMOTION_WEIGHT.get(loop.emotion, 1.0)
            score = decayed_weight(weight, loop.last_seen_dt(), moment, "event")
            score *= 1.0 + 0.5 * overlap(tokens, loop.text)
            score *= 1.0 + 0.1 * max(0, loop.mentions - 1)
            scored.append((score, loop))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [loop for _, loop in scored[:limit]]

    def context_text(
        self, *, limit: int = 6, query: str = "", now: datetime | None = None
    ) -> str:
        loops = self.prioritized(limit=limit, query=query, now=now)
        if not loops:
            return ""
        moment = now or now_cn()
        lines = []
        for loop in loops:
            age = fmt_gap((moment - loop.last_seen_dt()).total_seconds())
            tag = f"（{loop.emotion}，{age}前）" if loop.emotion else f"（{age}前）"
            lines.append(f"- [{loop.id}] {loop.text}{tag}")
        return "\n".join(lines)

    def summarize(self) -> dict[str, int]:
        all_loops = self.loops
        return {
            "open": sum(1 for loop in all_loops if not loop.resolved),
            "resolved": sum(1 for loop in all_loops if loop.resolved),
        }
