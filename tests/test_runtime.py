from __future__ import annotations

from silhouette.config.schema import Config
from silhouette.runtime import build_runtime
from tests.conftest import FakeProvider


def test_runtime_assembles_and_replies(tmp_path):
    config = Config.model_validate(
        {
            "agents": {"defaults": {"workspace": str(tmp_path / "ws"), "model": "fake"}},
            "channels": {"onebot": {"enabled": False}},
            "health": {"enabled": False},
            "proactive": {"enabled": False},
        }
    )
    provider = FakeProvider(["嗯||知道了"])
    runtime = build_runtime(config, provider=provider)

    assert (runtime.workspace / "SOUL.md").exists()
    assert "health_query" not in runtime.agent.tools.names() or runtime.perception is not None

    import asyncio

    reply = asyncio.run(
        runtime.agent.process_direct("在吗", session_key="cli:direct", channel="cli", chat_id="direct")
    )
    assert reply == "嗯||知道了"
    assert runtime.agent.split_reply(reply) == ["嗯", "知道了"]
    asyncio.run(runtime.shutdown())
