from silhouette.agent.persona import guard
from silhouette.utils import split_parts


def test_split_parts_uses_marker_not_punctuation():
    parts = split_parts("好的。我来帮你看看。||你他妈又熬夜", limit=4)
    # 句号绝对不能切开——按句号切会切出「好的。我来帮你看看。」这种一眼假的话
    assert parts == ["好的。我来帮你看看", "你他妈又熬夜"]


def test_split_parts_strips_trailing_punctuation_and_blank():
    assert split_parts("  在吗？ ||  || 没事  ") == ["在吗", "没事"]


def test_split_parts_merges_overflow():
    parts = split_parts("a||b||c||d||e", limit=3)
    assert parts == ["a", "b", "c d e"]


def test_split_parts_empty():
    assert split_parts("   ") == []


def test_guard_catches_advice_only():
    assert guard.scan("建议你早点睡") == ["建议你", "早点睡"]
    assert guard.scan("你他妈又熬夜") == []
    assert guard.scan("宝贝，想你了") == []
    assert guard.is_clean("行吧，活该")


def test_guard_strip_offending_removes_whole_sentence():
    text = "又没睡。记得多喝水。活该。"
    assert guard.strip_offending(text) == "又没睡。活该。"


def test_guard_strip_returns_empty_when_all_bad():
    assert guard.strip_offending("建议你早点睡。") == ""


def test_rewrite_note_names_the_problem():
    note = guard.rewrite_note(["建议你", "按时吃饭"])
    assert "建议你" in note and "按时吃饭" in note and "重写" in note
    assert "甜言蜜语" not in note
