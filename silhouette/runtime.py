"""组装根。

只有这里知道各层怎么拼。换模型、关主动、换数据库，都在这一处改。
"""

from __future__ import annotations

import asyncio
import sys
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path

from loguru import logger

from silhouette.agent.loop import AgentLoop
from silhouette.agent.tools.cron import CronTool
from silhouette.bus.events import OutboundMessage
from silhouette.bus.queue import MessageBus
from silhouette.channels.manager import ChannelManager
from silhouette.config.loader import load_config
from silhouette.config.paths import ensure_workspace, sync_workspace_templates
from silhouette.config.schema import Config
from silhouette.cron.service import CronService
from silhouette.cron.types import CronJob
from silhouette.health.doctor import DoctorReportService
from silhouette.health.perception import Perception
from silhouette.health.screentime import ScreenTimeIngest
from silhouette.health.service import HealthService
from silhouette.health.store import HealthStore
from silhouette.memory.layered import LayeredMemory
from silhouette.proactive.service import ProactiveService
from silhouette.proactive.state import StateStore
from silhouette.providers import LLMProvider, build_provider
from silhouette.session.manager import SessionManager


def setup_logging(workspace: Path, verbose: bool = False) -> None:
    logger.remove()
    logger.add(
        sys.stderr,
        level="DEBUG" if verbose else "INFO",
        format="<green>{time:HH:mm:ss}</green> | <level>{level: <7}</level> | <level>{message}</level>",
    )
    log_dir = Path(workspace) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    logger.add(
        log_dir / "silhouette.log",
        level="DEBUG",
        rotation="5 MB",
        retention=5,
        encoding="utf-8",
        enqueue=True,
    )


@dataclass
class Runtime:
    config: Config
    workspace: Path
    bus: MessageBus
    provider: LLMProvider
    sessions: SessionManager
    memory: LayeredMemory
    state: StateStore
    health_store: HealthStore
    perception: Perception
    agent: AgentLoop
    channels: ChannelManager
    proactive: ProactiveService
    cron: CronService
    health: HealthService | None = None
    screen_time: ScreenTimeIngest | None = None
    _tasks: list[asyncio.Task] = field(default_factory=list)

    async def run(self) -> None:
        await self.cron.start()
        self._tasks = [
            asyncio.create_task(self.agent.run(), name="agent"),
            asyncio.create_task(self.channels.start_all(), name="channels"),
            asyncio.create_task(self.proactive.run(), name="proactive"),
        ]
        if self.health is not None:
            self._tasks.append(asyncio.create_task(self.health.run(), name="health"))
        if self.screen_time is not None:
            self._tasks.append(asyncio.create_task(self.screen_time.run(), name="screentime"))
        try:
            await asyncio.gather(*self._tasks)
        except asyncio.CancelledError:
            pass

    async def shutdown(self) -> None:
        self.cron.stop()
        self.proactive.stop()
        if self.health is not None:
            self.health.stop()
        if self.screen_time is not None:
            await self.screen_time.stop()
        self.agent.stop()
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.channels.stop_all()
        close = getattr(self.provider, "close", None)
        if close is not None:
            await close()
        self.health_store.close()

    def describe(self) -> str:
        channels = ", ".join(self.channels.enabled_channels) or "仅 CLI"
        tools = ", ".join(self.agent.tools.names()) or "无"
        health = "开" if self.health is not None else "关"
        report = self.config.health.report
        report_state = "开" if (self.health is not None and report.enabled) else "关"
        screen_time = (
            f"开（{self.config.screen_time.host}:{self.config.screen_time.port}）"
            if self.screen_time is not None
            else "关"
        )
        return (
            f"渠道：{channels}\n"
            f"模型：{self.config.agents.defaults.model}\n"
            f"工具：{tools}\n"
            f"手环数据面：{health}\n"
            f"屏幕时间接收：{screen_time}\n"
            f"每日医生报告：{report_state}（{report.time}）\n"
            f"主动消息：{'开' if self.config.proactive.enabled else '关'}\n"
            f"定时任务：{'开' if self.config.tools.enable_cron_tool else '关'}"
            f"（{self.cron.status()['jobs']} 条）\n"
            f"工作区：{self.workspace}"
        )


def build_runtime(
    config: Config | None = None,
    *,
    config_path: str | Path | None = None,
    verbose: bool = False,
    provider: LLMProvider | None = None,
) -> Runtime:
    config = config or load_config(config_path)
    workspace = ensure_workspace(config.workspace_path)
    sync_workspace_templates(workspace)
    setup_logging(workspace, verbose)

    bus = MessageBus()
    provider = provider or build_provider(config)
    sessions = SessionManager(workspace)
    memory = LayeredMemory(workspace, config.memory)
    state = StateStore(workspace / "state.json", config.proactive)

    health_store = HealthStore(workspace / config.health.db_file)
    perception = Perception(health_store, config.health)
    cron = CronService(
        workspace / config.tools.cron_store_file,
        max_jobs=config.tools.cron_max_jobs,
    )

    agent = AgentLoop(
        bus=bus,
        provider=provider,
        config=config,
        workspace=workspace,
        sessions=sessions,
        memory=memory,
        health_store=health_store,
        perception=perception,
        state=state,
        cron=cron,
    )
    channels = ChannelManager(config, bus)
    proactive = ProactiveService(
        config=config,
        state=state,
        agent=agent,
        bus=bus,
        sessions=sessions,
        health=health_store,
    )
    health_service = (
        HealthService(config, health_store) if config.health.enabled else None
    )
    screen_time = (
        ScreenTimeIngest(config.screen_time, health_store)
        if config.screen_time.enabled
        else None
    )
    if health_service is not None:
        health_service.doctor = DoctorReportService(config, health_store, provider)

        async def on_doctor_report(text: str, day: str) -> bool:
            """医生报告发到最近活跃会话，同时在 reports/ 留一份文本。"""
            target = proactive.pick_target()
            if target is None:
                logger.warning("每日医生报告找不到投递目标，稍后重试")
                return False
            channel, chat_id = target
            try:
                reports_dir = workspace / "reports"
                reports_dir.mkdir(parents=True, exist_ok=True)
                (reports_dir / f"{day}.md").write_text(text + "\n", encoding="utf-8")
            except OSError as exc:
                logger.warning("医生报告写入工作区失败：{}", exc)
            await bus.publish_outbound(
                OutboundMessage(
                    channel=channel,
                    chat_id=chat_id,
                    content=text,
                    parts=[text],
                    metadata={"_doctor_report": True, "date": day},
                )
            )
            return True

        health_service.on_report = on_doctor_report

    async def on_cron_job(job: CronJob) -> str | None:
        """到点把那句话发回原会话；照走人格校验和连发拆分。"""
        channel = job.payload.channel
        chat_id = job.payload.to
        if not channel or not chat_id:
            target = proactive.pick_target()
            if target is not None:
                channel, chat_id = target
        if not channel or not chat_id:
            logger.warning("定时任务 {} 找不到投递目标", job.id)
            return ""

        tool = agent.tools.get("cron")
        with ExitStack() as stack:
            if isinstance(tool, CronTool):
                stack.enter_context(tool.in_job())
            text = await agent.process_direct(
                job.payload.message,
                session_key=f"cron:{job.id}",
                channel=channel,
                chat_id=chat_id,
            )
        if not text:
            return ""
        await bus.publish_outbound(
            OutboundMessage(
                channel=channel,
                chat_id=chat_id,
                content=text,
                parts=agent.split_reply(text),
                metadata={"_cron": True, "job_id": job.id},
            )
        )
        return text

    cron.on_job = on_cron_job

    return Runtime(
        config=config,
        workspace=workspace,
        bus=bus,
        provider=provider,
        sessions=sessions,
        memory=memory,
        state=state,
        health_store=health_store,
        perception=perception,
        agent=agent,
        channels=channels,
        proactive=proactive,
        cron=cron,
        health=health_service,
        screen_time=screen_time,
    )
