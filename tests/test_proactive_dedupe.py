from __future__ import annotations

import random

from silhouette.agent.loop import AgentLoop, is_similar_text
from silhouette.bus.queue import MessageBus
from silhouette.config.schema import Config
from silhouette.memory.layered import LayeredMemory
from silhouette.proactive.state import StateStore
from silhouette.session.manager import SessionManager
from tests.conftest import FakeProvider, at


def _agent(tmp_path, provider: FakeProvider) -> AgentLoop:
    config = Config.model_validate(
        {
            "agents": {
                "defaults": {
                    "workspace": str(tmp_path / "ws"),
                    "model": "fake",
                    "maxToolIterations": 3,
                    "consolidateAfter": 999,
                }
            }
        }
    )
    workspace = tmp_path / "ws"
    (workspace / "memory").mkdir(parents=True, exist_ok=True)
    (workspace / "sessions").mkdir(parents=True, exist_ok=True)
    (workspace / "SOUL.md").write_text("你是谁。用 || 断句。", encoding="utf-8")
    return AgentLoop(
        bus=MessageBus(),
        provider=provider,
        config=config,
        workspace=workspace,
        sessions=SessionManager(workspace),
        memory=LayeredMemory(workspace, config.memory),
        state=StateStore(workspace / "state.json", config.proactive),
    )


def test_similarity_detects_repeats_but_not_new_thoughts():
    assert is_similar_text("银杏叶又落了一地。", "银杏叶又落了一地")
    assert is_similar_text("银杏叶落了一地", "银杏叶落了一地，铺得到处都是")
    assert is_similar_text("嗯", "嗯。")
    assert not is_similar_text("银杏叶又落了一地", "楼下便利店的招牌换了")
    # 很短的句子只有完全一样才算复读
    assert not is_similar_text("行吧", "行")


async def test_compose_proactive_retries_when_duplicate(tmp_path):
    provider = FakeProvider(["银杏叶又落了一地。", "楼下便利店的招牌换了"])
    agent = _agent(tmp_path, provider)
    session = agent.sessions.get_or_create("onebot:private:1")
    # 模拟线上已经堆了多条重复的历史主动消息（旧记录没有 proactive 标记）
    for _ in range(3):
        session.add_message("assistant", "银杏叶又落了一地")

    text = await agent.compose_proactive(
        motive="随口说一句",
        fallback_motive="换个完全不相干的念头",
        channel="onebot",
        chat_id="private:1",
    )
    assert text == "楼下便利店的招牌换了"
    assert len(provider.calls) == 2
    # 第一次的复读没有写进历史，只留下真正发出的那条
    own = [m for m in session.messages if m["role"] == "assistant"]
    assert [m["content"] for m in own] == ["银杏叶又落了一地"] * 3 + ["楼下便利店的招牌换了"]
    assert own[-1].get("proactive") is True


async def test_compose_proactive_skips_when_both_attempts_repeat(tmp_path):
    provider = FakeProvider(["银杏叶又落了一地。", "银杏叶又落了一地……"])
    agent = _agent(tmp_path, provider)
    session = agent.sessions.get_or_create("onebot:private:1")
    session.add_message("assistant", "银杏叶又落了一地")

    text = await agent.compose_proactive(
        motive="随口说一句",
        fallback_motive="换个完全不相干的念头",
        channel="onebot",
        chat_id="private:1",
    )
    assert text == ""
    assert len(provider.calls) == 2
    assert [m["content"] for m in session.messages] == ["银杏叶又落了一地"]


async def test_proactive_service_skips_repeat_without_touching_state(tmp_path):
    from tests.test_proactive import build as build_service

    config = Config.model_validate(
        {
            "agents": {"defaults": {"workspace": str(tmp_path / "ws")}},
            "proactive": {"enabled": True, "quietStart": "23:00", "quietEnd": "07:00"},
        }
    )
    moment = at(15)
    service, state, _stub, bus = await build_service(tmp_path, config, lambda: moment)
    # 换成真实 AgentLoop，两轮都给复读
    provider = FakeProvider(["银杏叶又落了一地", "银杏叶又落了一地"])
    agent = _agent(tmp_path, provider)
    session = agent.sessions.get_or_create("onebot:private:10086")
    session.messages.clear()
    session.add_message("assistant", "银杏叶又落了一地")
    service.agent = agent
    state.state.boredom = 1.0

    assert await service.tick(moment) is False
    assert bus.pending_outbound == 0
    assert state.state.sent_today == 0


def test_unanswered_context_is_vague_and_varies(tmp_path):
    config = Config.model_validate({"proactive": {"enabled": True}})
    store = StateStore(tmp_path / "state.json", config.proactive, rng=random.Random(7))
    store.state.unanswered = 4
    lines = []
    for _ in range(30):
        lines.extend(store.context_lines(at(15)))
    answered_lines = [line for line in lines if "应声" in line or "接话" in line or "落" in line or "安静" in line or "自言自语" in line]
    assert answered_lines
    assert len(set(answered_lines)) >= 3
    for line in answered_lines:
        assert "连着" not in line
        assert "4" not in line
        assert "没等到" not in line


async def test_proactive_service_passes_fallback_motive(tmp_path):
    from tests.test_proactive import build as build_service

    config = Config.model_validate(
        {
            "agents": {"defaults": {"workspace": str(tmp_path / "ws")}},
            "proactive": {"enabled": True, "quietStart": "23:00", "quietEnd": "07:00"},
        }
    )
    moment = at(15)
    service, state, _stub, _bus = await build_service(tmp_path, config, lambda: moment)
    seen: dict = {}

    class CaptureAgent:
        def __init__(self) -> None:
            self.calls = 0

        async def compose_proactive(self, **kwargs) -> str:
            self.calls += 1
            seen.update(kwargs)
            return "行吧"

        def split_reply(self, text: str) -> list[str]:
            from silhouette.utils import split_parts

            return split_parts(text)

    service.agent = CaptureAgent()
    state.state.boredom = 1.0
    assert await service.tick(moment) is True
    assert "fallback_motive" in seen
    assert seen["fallback_motive"] != seen["motive"]
