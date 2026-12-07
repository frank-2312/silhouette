from __future__ import annotations

import random

from silhouette.bus.queue import MessageBus
from silhouette.config.schema import Config
from silhouette.proactive.service import ProactiveService
from silhouette.proactive.state import StateStore
from silhouette.session.manager import SessionManager
from silhouette.utils import split_parts
from tests.conftest import at


class StubAgent:
    def __init__(self) -> None:
        self.calls = 0

    async def compose_proactive(self, **kwargs) -> str:
        self.calls += 1
        return "行吧||活该"

    def split_reply(self, text: str) -> list[str]:
        return split_parts(text)


class RiggedRandom(random.Random):
    """掷骰必中。"""

    def random(self) -> float:  # noqa: D102
        return 0.0


async def build(tmp_path, config: Config, now_provider):
    bus = MessageBus()
    sessions = SessionManager(tmp_path / "ws")
    sessions.save(sessions.get_or_create("onebot:private:10086"))
    state = StateStore(tmp_path / "state.json", config.proactive)
    agent = StubAgent()
    service = ProactiveService(
        config=config,
        state=state,
        agent=agent,  # type: ignore[arg-type]
        bus=bus,
        sessions=sessions,
        health=None,
        rng=RiggedRandom(1),
        now_fn=now_provider,
    )
    return service, state, agent, bus


async def test_quiet_hours_block_idle_chatter(tmp_path):
    config = Config.model_validate(
        {"agents": {"defaults": {"workspace": str(tmp_path / "ws")}}, "proactive": {"enabled": True}}
    )
    moment = at(23, 30)
    service, state, agent, bus = await build(tmp_path, config, lambda: moment)
    state.state.boredom = 1.0
    assert await service.tick(moment) is False
    assert agent.calls == 0
    assert bus.pending_outbound == 0


async def test_daily_cap_blocks(tmp_path):
    config = Config.model_validate(
        {
            "agents": {"defaults": {"workspace": str(tmp_path / "ws")}},
            "proactive": {"enabled": True, "dailyCap": 2, "quietStart": "23:00", "quietEnd": "07:00"},
        }
    )
    moment = at(15)
    service, state, agent, bus = await build(tmp_path, config, lambda: moment)
    state.state.sent_day = "2026-11-21"
    state.state.sent_today = 2
    state.state.boredom = 1.0
    assert await service.tick(moment) is False
    assert agent.calls == 0


async def test_min_gap_since_last_proactive(tmp_path):
    config = Config.model_validate(
        {
            "agents": {"defaults": {"workspace": str(tmp_path / "ws")}},
            "proactive": {"enabled": True, "minGapMinutes": 50, "quietStart": "23:00", "quietEnd": "07:00"},
        }
    )
    moment = at(15)
    service, state, agent, bus = await build(tmp_path, config, lambda: moment)
    state.state.last_proactive_at = int(moment.timestamp()) - 600  # 10 分钟前
    state.state.boredom = 1.0
    assert await service.tick(moment) is False
    assert agent.calls == 0


async def test_sends_when_dice_hits_and_publishes_parts(tmp_path):
    config = Config.model_validate(
        {
            "agents": {"defaults": {"workspace": str(tmp_path / "ws")}},
            "proactive": {"enabled": True, "quietStart": "23:00", "quietEnd": "07:00"},
        }
    )
    moment = at(15)
    service, state, agent, bus = await build(tmp_path, config, lambda: moment)
    state.state.boredom = 1.0
    assert await service.tick(moment) is True
    assert agent.calls == 1
    message = await bus.consume_outbound()
    assert message is not None
    assert message.parts == ["行吧", "活该"]
    assert message.metadata["_proactive"] is True
    assert state.state.sent_today == 1


async def test_just_chatted_blocks_proactive(tmp_path):
    config = Config.model_validate(
        {
            "agents": {"defaults": {"workspace": str(tmp_path / "ws")}},
            "proactive": {
                "enabled": True,
                "quietAfterChatMinutes": 20,
                "quietStart": "23:00",
                "quietEnd": "07:00",
            },
        }
    )
    moment = at(15)
    service, state, agent, bus = await build(tmp_path, config, lambda: moment)
    state.state.last_user_msg_at = int(moment.timestamp()) - 300
    state.state.boredom = 1.0
    assert await service.tick(moment) is False
    assert agent.calls == 0
