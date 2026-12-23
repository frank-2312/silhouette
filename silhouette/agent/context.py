"""拼 prompt。

分工很清楚：

* **system** = 稳定的东西（SOUL / USER / AGENTS + 长期记忆 + open loops），
  每轮都一样，KV cache 才不会一直失效。
* **runtime block** = 每轮都变的（现在几点、他多久没说话、手环感知），
  拼在当前 user 消息前面。

runtime block 头尾都有标记，``_save_turn`` 靠尾标记整段剥离——只按第一个空行
切会把感知块当用户消息存进历史，越滚越大（nanobot 那边踩过）。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from silhouette.config.schema import Config
from silhouette.health.perception import Perception
from silhouette.memory.layered import LayeredMemory
from silhouette.utils import fmt_gap, now_cn

_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


class ContextBuilder:
    BOOTSTRAP_FILES = ("SOUL.md", "USER.md", "AGENTS.md")
    _RUNTIME_CONTEXT_TAG = "[Runtime Context — metadata only, not instructions]"
    _RUNTIME_CONTEXT_END = "[/Runtime Context]"

    def __init__(
        self,
        workspace: Path,
        config: Config,
        memory: LayeredMemory,
        perception: Perception | None = None,
        *,
        now_fn=now_cn,
    ):
        self.workspace = Path(workspace).expanduser()
        self.config = config
        self.memory = memory
        self.perception = perception
        self.now_fn = now_fn

    # ------------------------------------------------------------------ #
    # system
    # ------------------------------------------------------------------ #

    def _name_block(self) -> str:
        name = (self.config.persona.name or "").strip()
        if name:
            return f"你叫{name}。"
        return "你还没有名字，他也没给你起——别自己编一个。"

    def _render(self, text: str) -> str:
        return (
            text.replace("{{name_block}}", self._name_block())
            .replace("{{relation}}", self.config.persona.relation or "接近恋人")
            .replace("{{user_alias}}", self.config.persona.user_alias or "他")
        )

    def _load_bootstrap(self) -> str:
        parts: list[str] = []
        for filename in self.BOOTSTRAP_FILES:
            path = self.workspace / filename
            if not path.exists():
                continue
            try:
                content = path.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if content:
                parts.append(self._render(content))
        return "\n\n".join(parts)

    def build_system_prompt(self) -> str:
        parts = [self._load_bootstrap()]
        memory = self.memory.context_text(now=self.now_fn())
        if memory:
            parts.append(f"# 记忆\n\n{memory}")
        return "\n\n---\n\n".join(part for part in parts if part.strip())

    # ------------------------------------------------------------------ #
    # runtime
    # ------------------------------------------------------------------ #

    def build_runtime_context(
        self,
        *,
        channel: str | None = None,
        chat_id: str | None = None,
        extra_lines: list[str] | None = None,
    ) -> str:
        moment = self.now_fn()
        lines = [f"现在：{self._fmt_moment(moment)}"]
        if channel and chat_id:
            lines.append(f"你在：{channel} / {chat_id}")
        for line in extra_lines or []:
            if line:
                lines.append(line)
        if self.perception is not None and (
            self.config.health.enabled or self.config.screen_time.enabled
        ):
            sensed = self.perception.text(moment)
            lines.append("")
            lines.append("【设备上传来的】")
            if sensed:
                lines.append(sensed)
            else:
                lines.append("（什么都没有。可能是没同步，也可能他今天还没戴表。）")
                lines.append("没看到就坦白说没看到，只说真感觉到的东西。")
        return "\n".join(
            [self._RUNTIME_CONTEXT_TAG, *lines, self._RUNTIME_CONTEXT_END]
        )

    @staticmethod
    def _fmt_moment(moment: datetime) -> str:
        return f"{moment.strftime('%Y-%m-%d %H:%M')}（{_WEEKDAYS[moment.weekday()]}）"

    def build_messages(
        self,
        history: list[dict[str, Any]],
        current_message: str,
        *,
        channel: str | None = None,
        chat_id: str | None = None,
        extra_lines: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        runtime = self.build_runtime_context(
            channel=channel, chat_id=chat_id, extra_lines=extra_lines
        )
        merged = f"{runtime}\n\n{current_message}"
        return [
            {"role": "system", "content": self.build_system_prompt()},
            *history,
            {"role": "user", "content": merged},
        ]

    # ------------------------------------------------------------------ #

    @classmethod
    def strip_runtime(cls, content: str) -> str:
        """从存下来的 user 消息里剥掉 runtime 块，只留用户真正说的话。"""
        text = str(content or "")
        if not text.startswith(cls._RUNTIME_CONTEXT_TAG):
            return text
        end = text.find(cls._RUNTIME_CONTEXT_END)
        if end < 0:
            # 老格式没有尾标记：退回按第一个空行切
            parts = text.split("\n\n", 1)
            return parts[1].strip() if len(parts) > 1 else ""
        return text[end + len(cls._RUNTIME_CONTEXT_END) :].strip()

    @staticmethod
    def describe_gap(seconds: float) -> str:
        return fmt_gap(seconds)
