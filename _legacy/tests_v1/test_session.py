from __future__ import annotations

from silhouette.memory.session import MAX_MESSAGES, Session, SessionStore


def test_append_ignores_empty_content():
    session = Session(key="k")
    session.append("user", "")
    assert session.messages == []


def test_history_drops_leading_assistant():
    session = Session(key="k")
    session.append("assistant", "先开口的")
    session.append("user", "你好")
    session.append("assistant", "在")
    assert session.history() == [
        {"role": "user", "content": "你好"},
        {"role": "assistant", "content": "在"},
    ]


def test_history_respects_limit():
    session = Session(key="k")
    for index in range(30):
        session.append("user", f"m{index}")
        session.append("assistant", f"r{index}")
    assert len(session.history(4)) == 4


def test_append_trims_old_messages():
    session = Session(key="k")
    for index in range(MAX_MESSAGES + 50):
        session.append("user", f"m{index}")

    assert len(session.messages) == MAX_MESSAGES
    assert session.messages[0]["content"] == "m50"
    assert session.messages[-1]["content"] == f"m{MAX_MESSAGES + 49}"


def test_save_and_load_roundtrip(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    session = store.get_or_create("onebot:private:1")
    session.append("user", "今天引体做了15个")
    session.append("assistant", "可以啊")
    store.save(session)

    # 换一个实例，绕过内存缓存，强制从磁盘读
    fresh = SessionStore(tmp_path / "sessions")
    loaded = fresh.get_or_create("onebot:private:1")
    assert [message["content"] for message in loaded.messages] == ["今天引体做了15个", "可以啊"]


def test_clear_empties_session(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    session = store.get_or_create("cli:direct")
    session.append("user", "在吗")
    store.save(session)

    assert store.clear("cli:direct").messages == []
