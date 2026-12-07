from silhouette.utils import friendly_date, tighten_reply, truncate


def test_tighten_reply_collapses_lines():
    assert tighten_reply("诶，15个了？\n\n行啊你") == "诶，15个了？ 行啊你"


def test_tighten_reply_keeps_two_sentences():
    text = "啊，又卡住了。上次不是说搞懂了吗？要不我陪你想。"
    assert tighten_reply(text) == "啊，又卡住了。上次不是说搞懂了吗？"


def test_tighten_reply_hard_cap():
    assert len(tighten_reply("啊" * 300, max_chars=20)) == 20


def test_truncate_adds_ellipsis():
    assert truncate("abcdef", 4) == "abc…"


def test_friendly_date():
    from datetime import date

    today = date(2026, 11, 13)
    assert friendly_date(today, today) == "今天"
    assert friendly_date(date(2026, 11, 14), today) == "明天"
    assert friendly_date(date(2026, 11, 10), today) == "11月10日"
