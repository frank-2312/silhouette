"""HabitAgent —— 自然语言打卡。

两件事：

1. ``observe()``：从闲聊里认出"今天引体做了15个"，写库，并把结果作为一条
   Observation 交给 ChatAgent。所以用户收到的不是一张报表，而是一句「可以啊」。
2. ``handle()``：只在用户明确问进度（"多少了"/"几天没做了"）时出面回答。

识别顺序是「别名精确匹配 → 正则抽数字 → LLM 兜底」。前两步不花钱，也足够
覆盖绝大多数说法；LLM 只在有数字 + 有动作词、但没命中已有习惯时才会被叫醒。
"""

from __future__ import annotations

import re

from loguru import logger

from silhouette.agents.base import BaseAgent
from silhouette.agents.context import AgentReply, Observation, TurnContext
from silhouette.memory.store import HabitProgress
from silhouette.providers.base import function_tool
from silhouette.utils import truncate

_CN_DIGITS = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_UNITS = ("个", "次", "组", "下", "分钟", "分", "小时", "km", "公里", "页", "题", "遍", "杯", "点")
_AMOUNT_RE = re.compile(
    r"(?P<num>\d+(?:\.\d+)?|[零一二两三四五六七八九十百]+)\s*(?P<unit>"
    + "|".join(sorted(_UNITS, key=len, reverse=True))
    + r")?"
)
_DONE_MARKERS = (
    "做了", "练了", "跑了", "背了", "读了", "看了", "喝了", "睡了", "走了",
    "游了", "写了", "完成了", "打卡", "搞完", "刷了", "拉了", "跳了", "已经",
)
_FUTURE_MARKERS = ("明天", "下次", "等下", "打算", "计划", "准备", "要不要", "能不能", "想要", "待会")
_CLAUSE_SPLIT = re.compile(r"[，。,.；;！!？?\n]+")

_PARSE_TOOL = function_tool(
    "log_habit",
    "记录一次已完成的习惯打卡。只有用户明确说自己刚刚/今天完成了一件可重复的事时才调用。",
    {
        "type": "object",
        "properties": {
            "is_checkin": {"type": "boolean", "description": "这句话是不是已完成的打卡"},
            "name": {"type": "string", "description": "习惯名，2-8 个字，如 引体向上、跑步、背单词"},
            "amount": {"type": "number", "description": "完成量，只有次数时填次数"},
            "unit": {"type": "string", "description": "单位，个/次/分钟/公里/页 等，没有就留空"},
        },
        "required": ["is_checkin"],
    },
)

_PARSE_SYSTEM = """判断用户这句话里有没有"已经完成"的习惯打卡。

规则：
1. 计划、疑问、假设、吐槽都不算（"明天跑5公里"、"我是不是该练了"）。
2. 有具体数量就抽出来；"做了几组"这种没有数字的，不算。
3. 习惯名用用户自己的说法，去掉数字和动词。
4. 没有打卡就把 is_checkin 设为 false，其余字段留空。
只调用工具，不要说话。"""


def parse_chinese_number(text: str) -> float | None:
    """解析 15 / 十五 / 二十 / 一百 这类写法。"""
    text = (text or "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    if "百" in text:
        head, _, tail = text.partition("百")
        hundreds = parse_chinese_number(head) if head else 1.0
        rest = parse_chinese_number(tail) if tail else 0.0
        if hundreds is None or rest is None:
            return None
        return hundreds * 100 + rest
    if "十" in text:
        head, _, tail = text.partition("十")
        tens = _CN_DIGITS.get(head, 1) if head else 1
        ones = _CN_DIGITS.get(tail, 0) if tail else 0
        return float(tens * 10 + ones)
    total = 0
    for char in text:
        if char not in _CN_DIGITS:
            return None
        total = total * 10 + _CN_DIGITS[char]
    return float(total)


def extract_amount(text: str) -> tuple[float, str] | None:
    match = _AMOUNT_RE.search(text or "")
    if not match:
        return None
    value = parse_chinese_number(match.group("num"))
    if value is None or value <= 0:
        return None
    return value, (match.group("unit") or "").strip()


class HabitAgent(BaseAgent):
    name = "habit"

    # ------------------------------------------------------------------ #
    # 观察：识别并记录打卡
    # ------------------------------------------------------------------ #

    async def observe(self, ctx: TurnContext) -> Observation | None:
        if not self.settings.enabled:
            return None
        items = await self._parse_all(ctx.text)
        if not items:
            return None

        entries: list[tuple[str, float, float, str, HabitProgress | None]] = []
        for name, amount, unit in items:
            habit = self.memory.find_habit(name)
            if habit is None and len(items) == 1:
                habit = self.memory.find_habit(ctx.text)
            if habit:
                habit_id = habit.id
                display = habit.name
                unit = unit or habit.unit
            else:
                habit_id = self.memory.ensure_habit(name, unit=unit)
                display = name
            if not habit_id:
                continue

            total = self.memory.log_habit(habit_id, ctx.today, amount, raw=ctx.text)
            progress = next(
                (item for item in self.memory.habit_progress(ctx.today) if item.habit.id == habit_id),
                None,
            )
            entries.append((display, amount, total, unit, progress))
            logger.info("打卡：{} {} {}（累计 {}）", display, amount, unit, total)

        if not entries:
            return None

        summary = "；".join(self._observation_text(*entry) for entry in entries)
        first = entries[0]
        return Observation(
            agent=self.name,
            summary=summary,
            data={
                "habit": first[0],
                "amount": first[1],
                "total": first[2],
                "unit": first[3],
                "items": [
                    {"habit": item[0], "amount": item[1], "total": item[2], "unit": item[3]}
                    for item in entries
                ],
            },
            priority=10,
        )

    async def _parse_all(self, text: str) -> list[tuple[str, float, str]]:
        """一句话里可能有好几个打卡，按子句逐个认。"""
        found: list[tuple[str, float, str]] = []
        for clause in _CLAUSE_SPLIT.split(text):
            clause = clause.strip()
            if not clause or any(marker in clause for marker in _FUTURE_MARKERS):
                continue
            amount = extract_amount(clause)
            if not amount:
                continue

            habit = self.memory.find_habit(clause)
            if habit:
                found.append((habit.name, amount[0], amount[1] or habit.unit))
                continue
            if not any(marker in clause for marker in _DONE_MARKERS):
                continue
            parsed = await self._llm_parse(clause)
            if parsed:
                found.append(parsed)

        # 同一习惯在一句话里出现两次（"做了10个，又做了5个"）就合并
        merged: dict[str, tuple[str, float, str]] = {}
        for name, amount, unit in found:
            if name in merged:
                _, previous, unit_previous = merged[name]
                merged[name] = (name, previous + amount, unit_previous or unit)
            else:
                merged[name] = (name, amount, unit)
        return list(merged.values())

    async def _llm_parse(self, clause: str) -> tuple[str, float, str] | None:
        response = await self.llm.chat(
            [
                {"role": "system", "content": _PARSE_SYSTEM},
                {"role": "user", "content": clause},
            ],
            tools=[_PARSE_TOOL],
            temperature=0.0,
            max_tokens=120,
        )
        args = response.first_tool_args()
        if not args or not args.get("is_checkin"):
            return None
        name = str(args.get("name") or "").strip()
        try:
            amount = float(args.get("amount") or 0)
        except (TypeError, ValueError):
            amount = 0.0
        if not name or amount <= 0:
            return None
        return name[:20], amount, str(args.get("unit") or "").strip()

    @staticmethod
    def _observation_text(
        name: str,
        amount: float,
        total: float,
        unit: str,
        progress: HabitProgress | None,
    ) -> str:
        def num(value: float) -> str:
            return str(int(value)) if float(value).is_integer() else f"{value:g}"

        parts = [f"他刚打卡「{name}」{num(amount)}{unit}，今天累计 {num(total)}{unit}"]
        if progress and progress.habit.target:
            gap = progress.habit.target - total
            parts.append(f"目标 {num(progress.habit.target)}，还差 {num(gap)}{unit}" if gap > 0 else "已经够了")
        if progress and progress.streak >= 2:
            parts.append(f"连续 {progress.streak} 天")
        elif progress and progress.done_last_7 == 0:
            parts.append("这周第一次")
        if progress and progress.trend:
            parts.append(progress.trend)
        return "；".join(parts)

    # ------------------------------------------------------------------ #
    # 回答：进度查询
    # ------------------------------------------------------------------ #

    async def handle(self, ctx: TurnContext) -> AgentReply:
        progress = ctx.habits()
        if not progress:
            return self.reply("你还没告诉我你在练啥，先加一个？")

        named = self.memory.find_habit(ctx.text)
        picked = [item for item in progress if named and item.habit.id == named.id] or progress
        lines = [item.summary() for item in picked]
        text = "；".join(lines)
        if named:
            history = self.memory.habit_history(named.id, days=7)
            if not history:
                text += "。最近一周一次都没记"
        return self.reply(truncate(text, 200))
