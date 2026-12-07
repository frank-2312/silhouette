"""ScheduleAgent —— 课程与日程。

查表就能回答的问题不交给模型：课表是硬事实，让模型转述只增加幻觉机会。
模型只在 ChatAgent 那一层负责"把话说得像朋友"。
"""

from __future__ import annotations

import re
from datetime import timedelta

from silhouette.agents.base import BaseAgent
from silhouette.agents.context import AgentReply, Observation, TurnContext, describe_schedule
from silhouette.utils import friendly_date

_COURSE_HINT = re.compile(r"(课|第\s*\d+\s*[-到]?\s*\d*\s*节|教室|课表|上课)")
_AGENDA_HINT = re.compile(r"(日程|安排|要做|deadline|ddl|截止)", re.I)


class ScheduleAgent(BaseAgent):
    name = "schedule"

    async def observe(self, ctx: TurnContext) -> Observation | None:
        if not self.settings.enabled:
            return None
        text = ctx.text
        if not (_COURSE_HINT.search(text) or _AGENDA_HINT.search(text)):
            return None

        today_lines = describe_schedule(ctx, ctx.today)
        if not ctx.courses(ctx.today) and not ctx.agenda(ctx.today):
            tomorrow_lines = describe_schedule(ctx, ctx.tomorrow)
            return Observation(
                agent=self.name,
                summary=f"他今天没课没安排；{tomorrow_lines}",
                data={"day": "today"},
            )
        return Observation(
            agent=self.name,
            summary=today_lines,
            data={"day": "today", "courses": ctx.courses(ctx.today)},
        )

    async def handle(self, ctx: TurnContext) -> AgentReply:
        text = ctx.text
        if "明天" in text:
            day = ctx.tomorrow
        elif "昨天" in text:
            day = ctx.today - timedelta(days=1)
        else:
            day = ctx.today

        courses = ctx.courses(day)
        agenda = ctx.agenda(day)
        label = friendly_date(day, ctx.today)
        asks_course = bool(re.search(r"(课|第\s*\d+\s*[-到]?\s*\d*\s*节|教室)", text))

        course_chunks = []
        for course in courses:
            span = f"{course['start']}-{course['end']}" if course.get("end") else course.get("start", "")
            place = f"，{course['location']}" if course.get("location") else ""
            course_chunks.append(f"{span} {course['name']}{place}".strip())

        agenda_chunks = []
        for item in agenda:
            span = f"{item['start']} " if item.get("start") else ""
            agenda_chunks.append(f"{span}{item['title']}".strip())

        if not courses and not agenda:
            return self.reply(f"{label}没课，也没别的安排")

        if courses and agenda:
            text = f"{label}有 {len(courses)} 节课：" + "；".join(course_chunks)
            text += "；另外 " + "；".join(agenda_chunks)
        elif courses:
            prefix = f"{label}有 {len(courses)} 节课：" if asks_course else f"{label}："
            text = prefix + "；".join(course_chunks)
        else:
            text = f"{label}没课，" + "；".join(agenda_chunks)
        return self.reply(text)
