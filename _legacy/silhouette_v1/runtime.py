"""组装根（composition root）。

只有这里知道所有层怎么拼在一起。想换 LLM、加 Agent、关掉主动消息，都在
这一处改，其他模块彼此不引用。
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from silhouette.agents.base import BaseAgent
from silhouette.agents.registry import build_agents
from silhouette.bus.queue import MessageBus
from silhouette.clock import Clock
from silhouette.config.loader import ensure_workspace, load_config, load_profile
from silhouette.config.schema import AppConfig, Profile
from silhouette.gateway.manager import ChannelManager
from silhouette.memory.db import Database
from silhouette.memory.session import SessionStore
from silhouette.memory.store import MemoryStore
from silhouette.orchestrator.core import Orchestrator
from silhouette.orchestrator.router import Router
from silhouette.providers.base import LLMProvider
from silhouette.providers.openai_compat import OpenAICompatProvider
from silhouette.scheduler.service import ProactiveScheduler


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


def build_llm(config: AppConfig) -> LLMProvider:
    api_key = config.llm.resolved_api_key()
    if not api_key:
        logger.warning(
            "没有找到 API Key（{} 为空），模型调用会失败", config.llm.api_key_env
        )
    return OpenAICompatProvider(
        api_key=api_key,
        base_url=config.llm.base_url,
        model=config.llm.model,
        temperature=config.llm.temperature,
        max_tokens=config.llm.max_tokens,
        timeout=config.llm.timeout,
        proxy=config.llm.proxy,
        extra_headers=config.llm.extra_headers,
        max_retries=config.llm.max_retries,
    )


@dataclass
class Runtime:
    config: AppConfig
    profile: Profile
    database: Database
    memory: MemoryStore
    sessions: SessionStore
    llm: LLMProvider
    agents: dict[str, BaseAgent]
    orchestrator: Orchestrator
    channels: ChannelManager
    scheduler: ProactiveScheduler
    clock: Clock
    _tasks: list[asyncio.Task] | None = None

    async def run(self) -> None:
        self._tasks = [
            asyncio.create_task(self.orchestrator.run(), name="orchestrator"),
            asyncio.create_task(self.scheduler.run(), name="scheduler"),
            asyncio.create_task(self.channels.start_all(), name="channels"),
        ]
        try:
            await asyncio.gather(*self._tasks)
        except asyncio.CancelledError:
            pass

    async def shutdown(self) -> None:
        self.scheduler.stop()
        self.orchestrator.stop()
        for task in self._tasks or []:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks = None
        await self.channels.stop_all()
        await self.orchestrator.shutdown()
        await self.llm.close()
        self.memory.close()

    def describe(self) -> str:
        channels = ", ".join(self.channels.enabled_channels) or "仅 CLI"
        scenes = ", ".join(scene.id for scene in self.profile.proactive.scenes) or "无"
        return (
            f"频道：{channels}\n"
            f"模型：{self.config.llm.model} @ {self.config.llm.base_url}\n"
            f"Agent：{', '.join(self.agents)}\n"
            f"主动消息场景：{scenes}\n"
            f"工作区：{self.config.workspace}"
        )


def build_runtime(
    config: AppConfig | None = None,
    profile: Profile | None = None,
    clock: Clock | None = None,
    verbose: bool = False,
) -> Runtime:
    config = config or load_config()
    workspace = config.workspace
    ensure_workspace(workspace)
    setup_logging(workspace, verbose)

    profile = profile or load_profile(workspace)
    clock = clock or Clock()

    database = Database(workspace / config.storage.db_file)
    memory = MemoryStore(database, workspace, clock, summary_file=config.storage.summary_file)
    memory.seed(profile)
    sessions = SessionStore(workspace / "sessions")

    llm = build_llm(config)
    agents = build_agents(llm=llm, memory=memory, profile=profile, clock=clock)
    bus = MessageBus()

    orchestrator = Orchestrator(
        bus=bus,
        agents=agents,
        memory=memory,
        sessions=sessions,
        profile=profile,
        router=Router(profile),
        clock=clock,
    )
    channels = ChannelManager(config.gateway, bus)
    scheduler = ProactiveScheduler(
        profile.proactive, orchestrator, memory, clock=clock
    )

    return Runtime(
        config=config,
        profile=profile,
        database=database,
        memory=memory,
        sessions=sessions,
        llm=llm,
        agents=agents,
        orchestrator=orchestrator,
        channels=channels,
        scheduler=scheduler,
        clock=clock,
    )
