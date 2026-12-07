"""配置驱动的路由。

规则全部来自 profile.json 里每个 Agent 的 ``keywords`` / ``patterns`` ——
加一个 Agent 只需要在配置里写上它认哪些词，这里一行代码都不用改。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from loguru import logger

from silhouette.config.schema import Profile


@dataclass
class RouteResult:
    agent: str
    score: float = 0.0
    matched: list[str] = field(default_factory=list)

    @property
    def confident(self) -> bool:
        return self.score > 0


class Router:
    KEYWORD_SCORE = 1.0
    PATTERN_SCORE = 1.6
    THRESHOLD = 1.0

    def __init__(self, profile: Profile, default: str = "chat"):
        self.profile = profile
        self.default = default
        self._compiled: dict[str, list[tuple[str, re.Pattern[str]]]] = {}
        for name, settings in profile.agents.items():
            patterns: list[tuple[str, re.Pattern[str]]] = []
            for raw in settings.patterns:
                try:
                    patterns.append((raw, re.compile(raw, re.I)))
                except re.error as exc:
                    logger.warning("Agent {} 的正则无效，已忽略：{}（{}）", name, raw, exc)
            self._compiled[name] = patterns

    def route(self, text: str) -> RouteResult:
        text = (text or "").strip()
        lowered = text.lower()
        best = RouteResult(agent=self.default)

        for name, settings in self.profile.agents.items():
            if not (settings.enabled and settings.routable):
                continue
            score = 0.0
            matched: list[str] = []
            for keyword in settings.keywords:
                keyword = (keyword or "").strip()
                if keyword and keyword.lower() in lowered:
                    score += self.KEYWORD_SCORE
                    matched.append(keyword)
            for raw, pattern in self._compiled.get(name, []):
                if pattern.search(text):
                    score += self.PATTERN_SCORE
                    matched.append(f"/{raw}/")

            if score <= 0:
                continue
            # 同分时看 priority，再看命中数，避免两个 Agent 抢同一句
            contender = (score, settings.priority, len(matched))
            current = (
                best.score,
                self.profile.agent(best.agent).priority if best.confident else -1,
                len(best.matched),
            )
            if contender > current:
                best = RouteResult(agent=name, score=score, matched=matched)

        if best.score < self.THRESHOLD:
            return RouteResult(agent=self.default)
        return best
