from __future__ import annotations

from silhouette.agent.context import ContextBuilder
from silhouette.config.schema import MemoryConfig
from silhouette.memory.layered import LayeredMemory
from silhouette.memory.loops import OpenLoopStore
from silhouette.session.manager import Session
from tests.conftest import at, tool_call


def test_open_loops_add_resolve_and_prioritize(tmp_path):
    store = OpenLoopStore(tmp_path / "loops.json")
    first = store.add("周三面试", "担心")
    store.add("等体检报告", "普通")
    assert first is not None and first.id == "L1"
    assert len(store.open_loops()) == 2

    # 焦虑的那条排前面
    ranked = store.prioritized(now=at(10))
    assert ranked[0].text == "周三面试"

    assert store.resolve(loop_id="L1")
    assert [loop.id for loop in store.open_loops()] == ["L2"]


async def test_memory_consolidation_writes_three_layers(tmp_path, provider):
    memory = LayeredMemory(tmp_path, MemoryConfig())
    memory.loops.add("面试", "担心")
    session = Session(key="onebot:private:1")
    for index in range(6):
        session.add_message("user" if index % 2 == 0 else "assistant", f"消息 {index}")

    provider.push(
        tool_call(
            "save_memory",
            memory_update="## 关于他\n- 大三，在准备面试",
            history_entry="[2026-11-21 10:00] 他说周三有面试，很紧张。",
            new_loops=[{"text": "周三面试结果", "emotion": "担心"}],
            resolved_loops=["L1"],
        )
    )

    result = await memory.consolidate(session, provider, "fake", keep=2)
    assert result.ok
    assert "大三" in memory.read_semantic()
    assert "周三有面试" in memory.episodic_path.read_text(encoding="utf-8")
    assert [loop.text for loop in memory.loops.open_loops()] == ["周三面试结果"]
    assert session.last_consolidated == 4
    assert result.new_loops == 1


def test_memory_context_contains_semantic_and_loops(tmp_path):
    memory = LayeredMemory(tmp_path, MemoryConfig())
    memory.write_semantic("他讨厌被劝")
    memory.loops.add("等 offer", "焦虑")
    text = memory.context_text()
    assert "他讨厌被劝" in text
    assert "等 offer" in text


def test_strip_runtime_uses_tail_marker():
    raw = (
        f"{ContextBuilder._RUNTIME_CONTEXT_TAG}\n现在：x\n【手环】睡了 5h\n"
        f"{ContextBuilder._RUNTIME_CONTEXT_END}\n\n你他妈又熬夜"
    )
    assert ContextBuilder.strip_runtime(raw) == "你他妈又熬夜"
    assert ContextBuilder.strip_runtime("普通消息") == "普通消息"


def test_strip_runtime_legacy_without_marker():
    raw = f"{ContextBuilder._RUNTIME_CONTEXT_TAG}\n只有旧格式\n\n在吗"
    assert ContextBuilder.strip_runtime(raw) == "在吗"
