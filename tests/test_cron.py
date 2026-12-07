from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from silhouette.agent.loop import AgentLoop
from silhouette.agent.tools.cron import CronTool
from silhouette.bus.events import InboundMessage, OutboundMessage
from silhouette.bus.queue import MessageBus
from silhouette.config.schema import Config
from silhouette.cron.service import CronService, next_run_after, now_ms, validate_schedule
from silhouette.cron.types import CronJob, CronSchedule
from silhouette.memory.layered import LayeredMemory
from silhouette.proactive.state import StateStore
from silhouette.session.manager import SessionManager
from tests.conftest import FakeProvider


def service(tmp_path: Path, **kwargs) -> CronService:
    return CronService(tmp_path / "cron" / "jobs.json", **kwargs)


# --------------------------------------------------------------------------- #
# 调度计算
# --------------------------------------------------------------------------- #


def test_at_in_the_past_never_runs() -> None:
    now = now_ms()
    assert next_run_after(CronSchedule("at", at_ms=now - 1000), now) is None
    assert next_run_after(CronSchedule("at", at_ms=now + 60_000), now) == now + 60_000


def test_every_advances_from_scheduled_time_not_finish_time() -> None:
    """跑完耗时 20 秒不该让下一轮也晚 20 秒。"""
    scheduled = 1_000_000
    now = scheduled + 20_000
    result = next_run_after(CronSchedule("every", every_ms=60_000), now, from_ms=scheduled)
    assert result == scheduled + 60_000


def test_missed_ticks_are_skipped_not_replayed() -> None:
    scheduled = 1_000_000
    now = scheduled + 150_000
    result = next_run_after(CronSchedule("every", every_ms=60_000), now, from_ms=scheduled)
    assert result == scheduled + 180_000  # 跳过 60/120，只下一个未来时刻


def test_invalid_schedules_are_rejected() -> None:
    with pytest.raises(ValueError):
        validate_schedule(CronSchedule("at"))
    with pytest.raises(ValueError):
        validate_schedule(CronSchedule("every", every_ms=0))
    with pytest.raises(ValueError):
        validate_schedule(CronSchedule("cron"))  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# 服务
# --------------------------------------------------------------------------- #


async def test_add_list_remove_and_persistence(tmp_path: Path) -> None:
    first = service(tmp_path)
    job = first.add_job(
        name="到点问一句",
        schedule=CronSchedule("at", at_ms=now_ms() + 600_000),
        message="问他那件事怎么样了",
        channel="onebot",
        to="private:1",
    )
    assert [j.id for j in first.list_jobs()] == [job.id]

    # 新实例从磁盘读回来，状态不丢
    reloaded = service(tmp_path)
    assert reloaded.list_jobs()[0].payload.message == "问他那件事怎么样了"
    assert reloaded.remove_job(job.id) is True
    assert service(tmp_path).list_jobs() == []


async def test_one_shot_job_disappears_after_running(tmp_path: Path) -> None:
    seen: list[str] = []

    async def on_job(job: CronJob) -> str:
        seen.append(job.payload.message)
        return "嗯"

    svc = service(tmp_path, on_job=on_job)
    job = svc.add_job(
        name="一次性",
        schedule=CronSchedule("at", at_ms=now_ms() - 1),
        message="记得那件事",
    )
    assert await svc.run_job(job.id, force=True) is True
    assert seen == ["记得那件事"]
    assert svc.list_jobs() == []
    assert job.state.runs == 1
    assert job.state.last_status == "ok"


async def test_failed_job_records_error_and_still_reschedules(tmp_path: Path) -> None:
    async def on_job(job: CronJob) -> str:
        raise RuntimeError("投递失败")

    svc = service(tmp_path, on_job=on_job)
    job = svc.add_job(
        name="周期",
        schedule=CronSchedule("every", every_ms=60_000),
        message="说一句",
    )
    await svc.run_job(job.id, force=True)
    assert job.state.last_status == "error"
    assert "投递失败" in job.state.last_error
    assert job.state.next_run_at_ms is not None
    assert job in svc.list_jobs()


async def test_start_disables_expired_one_shot_jobs(tmp_path: Path) -> None:
    svc = service(tmp_path)
    job = svc.add_job(
        name="过期",
        schedule=CronSchedule("at", at_ms=now_ms() - 10_000),
        message="忘了",
    )
    await svc.start()
    assert job.enabled is False
    svc.stop()


# --------------------------------------------------------------------------- #
# 工具约束
# --------------------------------------------------------------------------- #


async def test_tool_refuses_to_pick_a_time_by_itself(tmp_path: Path) -> None:
    tool = CronTool(service(tmp_path))
    tool.set_context("onebot", "private:1")
    result = await tool.execute(action="add", message="提醒喝水")
    assert "没说什么时候" in result


async def test_tool_requires_delivery_context(tmp_path: Path) -> None:
    tool = CronTool(service(tmp_path))
    result = await tool.execute(action="add", message="问一句", in_minutes=5)
    assert "不知道该发去哪" in result


async def test_tool_refuses_to_schedule_from_inside_a_job(tmp_path: Path) -> None:
    tool = CronTool(service(tmp_path))
    tool.set_context("onebot", "private:1")
    with tool.in_job():
        result = await tool.execute(action="add", message="再说一句", in_minutes=5)
    assert "别再定新的" in result


async def test_tool_adds_a_one_shot_and_can_list_it(tmp_path: Path) -> None:
    tool = CronTool(service(tmp_path))
    tool.set_context("onebot", "private:1")
    added = await tool.execute(action="add", message="问他那件事", in_minutes=10)
    assert "记下了" in added
    listed = await tool.execute(action="list")
    assert "问他那件事" in listed
    assert "10 分钟后" in listed


# --------------------------------------------------------------------------- #
# 接线
# --------------------------------------------------------------------------- #


def _agent(tmp_path: Path, config: Config, svc: CronService) -> AgentLoop:
    workspace = tmp_path / "ws"
    (workspace / "memory").mkdir(parents=True, exist_ok=True)
    (workspace / "sessions").mkdir(parents=True, exist_ok=True)
    (workspace / "SOUL.md").write_text("你是谁。用 || 断句。", encoding="utf-8")
    return AgentLoop(
        bus=MessageBus(),
        provider=FakeProvider(["嗯"]),
        config=config,
        workspace=workspace,
        sessions=SessionManager(workspace),
        memory=LayeredMemory(workspace, config.memory),
        state=StateStore(workspace / "state.json", config.proactive),
        cron=svc,
    )


async def test_cron_tool_is_off_by_default(tmp_path: Path, config: Config) -> None:
    agent = _agent(tmp_path, config, service(tmp_path))
    assert "cron" not in agent.tools.names()


async def test_cron_tool_registers_when_enabled(tmp_path: Path, config: Config) -> None:
    config.tools.enable_cron_tool = True
    agent = _agent(tmp_path, config, service(tmp_path))
    assert "cron" in agent.tools.names()

    await agent._process_message(
        InboundMessage(channel="onebot", sender_id="1", chat_id="private:1", content="在吗")
    )
    tool = agent.tools.get("cron")
    assert isinstance(tool, CronTool)
    assert tool._channel == "onebot"
    assert tool._chat_id == "private:1"


async def test_runtime_delivers_job_reply_through_bus(tmp_path: Path, config: Config) -> None:
    from silhouette.runtime import build_runtime

    config.tools.enable_cron_tool = True
    runtime = build_runtime(config, provider=FakeProvider(["嗯"]))
    job = runtime.cron.add_job(
        name="到点",
        schedule=CronSchedule("at", at_ms=now_ms() + 60_000),
        message="问一句",
        channel="onebot",
        to="private:1",
    )
    try:
        assert await runtime.cron.run_job(job.id, force=True) is True
        outbound: OutboundMessage = await asyncio.wait_for(
            runtime.bus.consume_outbound(), timeout=2.0
        )
        assert outbound.channel == "onebot"
        assert outbound.chat_id == "private:1"
        assert outbound.content == "嗯"
        assert outbound.parts == ["嗯"]
        assert outbound.metadata["_cron"] is True
        assert outbound.metadata["job_id"] == job.id
    finally:
        await runtime.shutdown()
