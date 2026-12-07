from __future__ import annotations

from silhouette.agent.loop import AgentLoop
from silhouette.bus.events import InboundMessage
from silhouette.bus.queue import MessageBus
from silhouette.config.schema import Config
from silhouette.memory.layered import LayeredMemory
from silhouette.proactive.state import StateStore
from silhouette.session.manager import SessionManager
from tests.conftest import FakeProvider, tool_call


def build(tmp_path, provider: FakeProvider) -> AgentLoop:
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
    bus = MessageBus()
    sessions = SessionManager(workspace)
    memory = LayeredMemory(workspace, config.memory)
    state = StateStore(workspace / "state.json", config.proactive)
    return AgentLoop(
        bus=bus,
        provider=provider,
        config=config,
        workspace=workspace,
        sessions=sessions,
        memory=memory,
        state=state,
    )


def msg(text: str, channel: str = "onebot", chat_id: str = "private:1") -> InboundMessage:
    return InboundMessage(channel=channel, sender_id="1", chat_id=chat_id, content=text)


async def test_reply_is_split_by_marker(tmp_path):
    provider = FakeProvider(["又没睡||你他妈是不是不想活了"])
    agent = build(tmp_path, provider)
    response = await agent._process_message(msg("在吗"))
    assert response is not None
    assert response.parts == ["又没睡", "你他妈是不是不想活了"]
    assert response.content == "又没睡||你他妈是不是不想活了"


async def test_advice_triggers_one_rewrite(tmp_path):
    provider = FakeProvider(["建议你早点睡", "活该"])
    agent = build(tmp_path, provider)
    response = await agent._process_message(msg("我好累"))
    assert response is not None
    assert response.content == "活该"
    assert len(provider.calls) == 2


async def test_advice_line_is_dropped_when_rewrite_fails(tmp_path):
    provider = FakeProvider(["建议你多喝热水。", "早点睡，注意身体。"])
    agent = build(tmp_path, provider)
    response = await agent._process_message(msg("晚安"))
    assert response is None  # 整句违规，宁可不说


async def test_runtime_block_not_saved_as_user_message(tmp_path):
    provider = FakeProvider(["嗯"])
    agent = build(tmp_path, provider)
    await agent._process_message(msg("在吗"))
    session = agent.sessions.get_or_create("onebot:private:1")
    users = [item for item in session.messages if item["role"] == "user"]
    assert users and users[-1]["content"] == "在吗"
    assert "Runtime Context" not in users[-1]["content"]


async def test_proactive_cue_is_not_saved(tmp_path):
    provider = FakeProvider(["醒了||还早"])
    agent = build(tmp_path, provider)
    text = await agent.compose_proactive(
        motive="他刚醒了", channel="onebot", chat_id="private:1"
    )
    assert text == "醒了||还早"
    session = agent.sessions.get_or_create("onebot:private:1")
    assert [item["role"] for item in session.messages] == ["assistant"]


async def test_tool_call_roundtrip(tmp_path):
    provider = FakeProvider(
        [
            tool_call("remember_loop", text="周三面试", emotion="担心"),
            "记着呢",
        ]
    )
    agent = build(tmp_path, provider)
    response = await agent._process_message(msg("我周三有个面试"))
    assert response is not None and response.content == "记着呢"
    assert [loop.text for loop in agent.memory.loops.open_loops()] == ["周三面试"]


async def test_help_and_reset(tmp_path):
    provider = FakeProvider(["随便说点什么"])
    agent = build(tmp_path, provider)
    help_response = await agent._process_message(msg("/help"))
    assert help_response is not None and "/new" in help_response.content

    await agent._process_message(msg("记住这句"))
    provider.push("")
    reset = await agent._process_message(msg("/new"))
    assert reset is not None
    session = agent.sessions.get_or_create("onebot:private:1")
    assert session.messages == []


async def test_gap_since_shutdown_reaches_prompt(tmp_path):
    provider = FakeProvider(["嗯"])
    agent = build(tmp_path, provider)
    # 25 小时前还活着，然后进程停了
    agent.state.state.last_active_at = int(__import__("time").time()) - 25 * 3600
    agent.state.state.last_user_msg_at = int(__import__("time").time()) - 25 * 3600
    await agent._process_message(msg("在吗"))
    user_content = provider.calls[-1][-1]["content"]
    assert "你被关掉了" in user_content
    assert "一天" in user_content
