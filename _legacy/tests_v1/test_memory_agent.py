from __future__ import annotations

import pytest

from silhouette.agents.memory import MemoryAgent
from silhouette.providers.openai_compat import loads_tolerant
from tests.fakes import FakeLLM


@pytest.mark.asyncio
async def test_ingest_writes_facts_and_moments(memory, profile, clock):
    llm = FakeLLM(
        tool_args={
            "facts": [
                {"kind": "learning", "key": "rust_ownership", "value": "卡在 Rust 所有权", "confidence": 0.8}
            ],
            "moments": [{"content": "说周三要交操作系统实验", "kind": "event", "importance": 0.7}],
        }
    )
    agent = MemoryAgent(llm=llm, memory=memory, profile=profile, clock=clock)

    written = await agent.ingest_turn("在学 rust，卡在所有权了", "那块确实绕", clock.now())

    assert written == 2
    assert memory.recall_facts("rust")[0].value == "卡在 Rust 所有权"
    assert memory.memory_total() == 1


@pytest.mark.asyncio
async def test_ingest_skips_empty_payload(memory, profile, clock):
    agent = MemoryAgent(
        llm=FakeLLM(tool_args={"facts": [], "moments": []}),
        memory=memory,
        profile=profile,
        clock=clock,
    )
    assert await agent.ingest_turn("哈哈哈", "笑死", clock.now()) == 0
    assert memory.memory_total() == 0


@pytest.mark.asyncio
async def test_compress_writes_summary(memory, profile, clock):
    memory.add_memory("在学 Rust，卡在所有权", kind="learning", importance=0.8, now=clock.now())
    memory.upsert_fact("learning", "rust", "在学 Rust", now=clock.now())
    agent = MemoryAgent(
        llm=FakeLLM(replies=["他在学 Rust，最近卡在所有权和借用检查器上，情绪有点急。"]),
        memory=memory,
        profile=profile,
        clock=clock,
    )

    assert await agent.compress(force=True) is True
    assert "Rust" in memory.read_summary()
    assert memory.get_kv("last_compress_at") is not None


def test_should_compress_after_threshold(memory, profile, clock):
    agent = MemoryAgent(llm=FakeLLM(), memory=memory, profile=profile, clock=clock)
    assert agent.should_compress() is False

    for index in range(6):
        memory.add_memory(f"片段 {index}", now=clock.now())
    assert agent.should_compress() is True


def test_loads_tolerant_handles_fences_and_noise():
    assert loads_tolerant('```json\n{"a": 1}\n```') == {"a": 1}
    assert loads_tolerant('好的：{"a": 2}') == {"a": 2}
    assert loads_tolerant("") == {}
