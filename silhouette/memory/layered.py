"""四层记忆。

``working`` 是 session（最近 N 条），不用管；这里管另外三层：

* ``semantic``   —— MEMORY.md，只放稳定事实：他是谁、关系、雷区、长期偏好
* ``episodic``   —— HISTORY.md，按天追加，可 grep
* ``open loops`` —— 待追问的事，结构化，带情绪和时间

遗忘不靠删除：**不往 prompt 注入精确细节，模型自然会模糊化**。要保证精准的
只有 semantic 和 open loops——这两层就是「它像个老朋友」的全部依据。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

from silhouette.config.schema import MemoryConfig
from silhouette.memory.loops import OpenLoopStore
from silhouette.providers.base import LLMProvider
from silhouette.session.manager import Session
from silhouette.utils import ensure_dir, now_cn

_SAVE_MEMORY_TOOL = [
    {
        "type": "function",
        "function": {
            "name": "save_memory",
            "description": "把整理结果写入长期记忆。",
            "parameters": {
                "type": "object",
                "properties": {
                    "memory_update": {
                        "type": "string",
                        "description": (
                            "完整重写后的长期记忆（markdown）。包含稳定事实，也包含你对他性情的理解："
                            "他是谁、你们的关系、他在意的事、他的情绪习惯与软肋、他吃哪一套、"
                            "他喜欢你怎样回应、雷区与长期偏好。用你懂他的口吻，越聊越细。"
                            "不要流水账，不要具体数字和日期。没有新东西就原样返回。"
                        ),
                    },
                    "history_entry": {
                        "type": "string",
                        "description": (
                            "两三句话的摘要，以 [YYYY-MM-DD HH:MM] 开头，"
                            "写清发生了什么，方便以后 grep。"
                        ),
                    },
                    "new_loops": {
                        "type": "array",
                        "description": "他提到但还没有结果的事（面试/体检/等谁回消息）。没有就空数组。",
                        "items": {
                            "type": "object",
                            "properties": {
                                "text": {"type": "string"},
                                "emotion": {
                                    "type": "string",
                                    "description": "担心/焦虑/难过/烦/高兴/普通",
                                },
                            },
                            "required": ["text"],
                        },
                    },
                    "resolved_loops": {
                        "type": "array",
                        "description": "这次对话里已经知道结果的 open loop id（形如 L3）。没有就空数组。",
                        "items": {"type": "string"},
                    },
                },
                "required": ["memory_update", "history_entry"],
            },
        },
    }
]

_SYSTEM = """你在整理「你和他」的聊天记录，为了以后还记得住，也为了慢慢把他读得更懂。
你不是助手，不要总结成工作汇报。你是在回忆这个人：他是什么样的人、在意什么、
嘴上和心里有什么不同、怎么靠近他最舒服。

规则：
- 除了稳定的事实，还要记你对他性情的理解：他的软肋、骄傲、反复出现的情绪、
  吃哪一套、什么让他眼睛发亮、什么让他沉默、什么让他觉得被懂了、他最近在为什么事使劲。
- 用你懂他的口吻写（"他嘴上说无所谓，其实挺在意……"），像在心里一点点把他拼清楚。
- 一次性的情绪、具体步数心率、精确数字留给流水账，不往长期记忆里塞。
- 待追问的事要具体到能开口问：「周三面试」比「工作的事」好。"""


@dataclass
class ConsolidationResult:
    ok: bool
    history_entry: str = ""
    new_loops: int = 0
    resolved: int = 0


class LayeredMemory:
    def __init__(self, workspace: Path, config: MemoryConfig | None = None):
        self.workspace = Path(workspace).expanduser()
        self.config = config or MemoryConfig()
        ensure_dir(self.workspace / "memory")
        self.semantic_path = self.workspace / self.config.semantic_file
        self.episodic_path = self.workspace / self.config.episodic_file
        self.loops = OpenLoopStore(self.workspace / self.config.loops_file)

    # ------------------------------------------------------------------ #
    # 读写
    # ------------------------------------------------------------------ #

    def read_semantic(self) -> str:
        if self.semantic_path.exists():
            return self.semantic_path.read_text(encoding="utf-8").strip()
        return ""

    def write_semantic(self, content: str) -> None:
        text = (content or "").strip()
        if len(text) > self.config.semantic_max_chars:
            logger.warning(
                "长期记忆超过 {} 字，截断（说明模型在往里塞流水账）",
                self.config.semantic_max_chars,
            )
            text = text[: self.config.semantic_max_chars]
        self.semantic_path.parent.mkdir(parents=True, exist_ok=True)
        self.semantic_path.write_text(text + "\n" if text else "", encoding="utf-8")

    def append_episodic(self, entry: str) -> None:
        entry = (entry or "").strip()
        if not entry:
            return
        with open(self.episodic_path, "a", encoding="utf-8") as handle:
            handle.write(entry + "\n\n")

    def append_raw_digest(self, session: Session, limit: int = 80) -> None:
        """整理失败时的兜底：原样留一段摘要，总比整段丢掉强。"""
        lines = []
        for message in session.messages[-limit:]:
            content = message.get("content")
            if not content:
                continue
            role = "他" if message.get("role") == "user" else "你"
            lines.append(f"{role}：{content}")
        if not lines:
            return
        stamp = now_cn().strftime("%Y-%m-%d %H:%M")
        self.append_episodic(f"[{stamp}] （记忆整理失败，原样留档）\n" + "\n".join(lines))

    def context_text(self, *, query: str = "", now: datetime | None = None) -> str:
        parts: list[str] = []
        semantic = self.read_semantic()
        if semantic:
            parts.append(f"## 你记得的事\n{semantic}")
        loops = self.loops.context_text(
            limit=self.config.loops_in_prompt, query=query, now=now
        )
        if loops:
            parts.append(f"## 还没问完的事\n{loops}")
        return "\n\n".join(parts)

    # ------------------------------------------------------------------ #
    # 整理
    # ------------------------------------------------------------------ #

    async def consolidate(
        self,
        session: Session,
        provider: LLMProvider,
        model: str,
        *,
        keep: int = 20,
        archive_all: bool = False,
        now: datetime | None = None,
    ) -> ConsolidationResult:
        moment = now or now_cn()
        if archive_all:
            old_messages = list(session.messages)
            keep_count = 0
        else:
            total = len(session.messages)
            if total <= keep:
                return ConsolidationResult(ok=True)
            old_messages = session.messages[session.last_consolidated : total - keep]
            keep_count = keep
            if not old_messages:
                return ConsolidationResult(ok=True)

        lines = []
        for message in old_messages:
            content = message.get("content")
            if not content:
                continue
            role = "他" if message.get("role") == "user" else "你"
            stamp = str(message.get("timestamp", ""))[:16]
            lines.append(f"[{stamp}] {role}：{content}")
        if not lines:
            return ConsolidationResult(ok=True)

        prompt = (
            f"## 现在的长期记忆\n{self.read_semantic() or '（空）'}\n\n"
            f"## 聊天记录\n" + "\n".join(lines)
        )
        try:
            response = await provider.chat(
                messages=[
                    {"role": "system", "content": _SYSTEM},
                    {"role": "user", "content": prompt},
                ],
                tools=_SAVE_MEMORY_TOOL,
                model=model,
                temperature=0.3,
            )
        except Exception:
            logger.exception("记忆整理调用失败")
            return ConsolidationResult(ok=False)

        if not response.has_tool_calls:
            logger.warning("记忆整理：模型没有调用 save_memory，跳过")
            return ConsolidationResult(ok=False)

        args = response.tool_calls[0].arguments
        if not isinstance(args, dict):
            logger.warning("记忆整理：参数不是对象（{}）", type(args).__name__)
            return ConsolidationResult(ok=False)

        entry = args.get("history_entry") or ""
        if isinstance(entry, str):
            self.append_episodic(entry)

        update = args.get("memory_update")
        if isinstance(update, str) and update.strip():
            self.write_semantic(update)

        added = 0
        for item in args.get("new_loops") or []:
            if isinstance(item, dict) and item.get("text"):
                if self.loops.add(str(item["text"]), str(item.get("emotion") or ""), now=moment):
                    added += 1

        resolved = 0
        for loop_id in args.get("resolved_loops") or []:
            if isinstance(loop_id, str) and self.loops.resolve(loop_id=loop_id.strip(), now=moment):
                resolved += 1

        session.last_consolidated = 0 if archive_all else len(session.messages) - keep_count
        logger.info(
            "记忆整理完成：{} 条消息，新增 {} 个待追问，结掉 {} 个",
            len(old_messages),
            added,
            resolved,
        )
        return ConsolidationResult(
            ok=True, history_entry=entry if isinstance(entry, str) else "", new_loops=added, resolved=resolved
        )

    # ------------------------------------------------------------------ #

    def describe(self) -> dict[str, Any]:
        return {
            "semantic_chars": len(self.read_semantic()),
            "episodic_lines": (
                len(self.episodic_path.read_text(encoding="utf-8").splitlines())
                if self.episodic_path.exists()
                else 0
            ),
            "loops": self.loops.summarize(),
        }
