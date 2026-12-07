from datetime import timedelta


def test_fact_upsert_merges_instead_of_duplicating(memory, clock):
    memory.upsert_fact("preference", "spicy", "不吃辣", now=clock.now())
    memory.upsert_fact("preference", "spicy", "完全不吃辣，微辣也不行", now=clock.now())

    facts = memory.recall_facts("辣", limit=5)
    assert len(facts) == 1
    assert "微辣" in facts[0].value
    assert facts[0].weight > 0.7  # 重复提及时加权


def test_stale_fact_falls_out_of_recall(memory, clock):
    old = clock.now() - timedelta(days=200)
    memory.upsert_fact("learning", "rust", "在学 Rust", now=old)
    assert memory.recall_facts("rust") == []


def test_slow_decay_kind_survives(memory, clock):
    old = clock.now() - timedelta(days=200)
    memory.upsert_fact("preference", "coffee", "只喝美式", now=old)
    facts = memory.recall_facts("咖啡")
    assert facts and "美式" in facts[0].value


def test_memory_recall_prefers_relevant_over_recent(memory, clock):
    memory.add_memory("中午吃了螺蛳粉，还行", kind="event", importance=0.4, now=clock.now())
    memory.add_memory(
        "卡在 Rust 的所有权，借用检查器老报错",
        kind="learning",
        importance=0.8,
        now=clock.now() - timedelta(days=2),
    )

    results = memory.recall_memories("所有权还是没搞懂")
    assert results
    assert "Rust" in results[0].content


def test_memory_dedupes_same_content(memory, clock):
    first = memory.add_memory("周三要交实验报告", now=clock.now())
    second = memory.add_memory("周三要交实验报告", now=clock.now())
    assert first == second
    assert memory.memory_total() == 1


def test_prune_drops_expired_memories(memory, clock):
    memory.add_memory("很久以前的一次闲聊", kind="event", now=clock.now() - timedelta(days=400))
    memory.add_memory("今天的", kind="event", now=clock.now())
    removed = memory.prune_memories()
    assert removed == 1
    assert memory.memory_total() == 1


def test_habit_logs_accumulate_within_day(memory, clock):
    habit_id = memory.ensure_habit("引体向上", unit="个", target=20, aliases=["引体"])
    assert memory.log_habit(habit_id, clock.today(), 15) == 15
    assert memory.log_habit(habit_id, clock.today(), 5) == 20

    progress = memory.habit_progress()[0]
    assert progress.done is True
    assert progress.amount == 20


def test_habit_streak_counts_backwards(memory, clock):
    habit_id = memory.ensure_habit("背单词", unit="个", target=50)
    today = clock.today()
    for offset in range(3):
        memory.log_habit(habit_id, today - timedelta(days=offset), 50)

    progress = memory.habit_progress()[0]
    assert progress.streak == 3
    assert progress.done_last_7 == 3


def test_find_habit_matches_longest_alias(memory):
    memory.ensure_habit("引体向上", aliases=["引体"])
    memory.ensure_habit("跑步", aliases=["跑"])
    assert memory.find_habit("今天引体做了15个").name == "引体向上"
    assert memory.find_habit("晚上跑了3公里").name == "跑步"


def test_courses_and_agenda_by_day(memory, clock):
    memory.replace_courses(
        [{"weekday": 5, "start": "10:00", "end": "11:35", "name": "英语", "location": "外语楼"}]
    )
    courses = memory.courses_on(clock.today())  # 2026-11-13 是周五
    assert len(courses) == 1
    assert courses[0]["name"] == "英语"

    memory.add_agenda(clock.today(), "交实验报告", start="20:00")
    assert memory.agenda_on(clock.today())[0]["title"] == "交实验报告"


def test_activity_roundtrip(memory, clock):
    assert memory.last_activity() is None
    memory.note_activity("onebot", "private:123", clock.now())
    channel, chat_id, moment = memory.last_activity()
    assert (channel, chat_id) == ("onebot", "private:123")
    assert moment == clock.now()
