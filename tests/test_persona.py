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


def test_reply_parts_default_allows_three():
    from silhouette.config.schema import AgentDefaults

    assert AgentDefaults().reply_parts == 3


def test_proactive_shape_cue_varies_and_mostly_single():
    import random
    from collections import Counter

    from silhouette.agent.loop import _SHAPE_CUES, pick_shape_cue

    rng = random.Random(20261222)
    picks = [pick_shape_cue(rng) for _ in range(600)]
    counts = Counter(picks)
    assert set(counts) == {cue for _, cue in _SHAPE_CUES}  # 三种都有，不会永远两条
    single_cue = _SHAPE_CUES[0][1]
    assert counts[single_cue] > 300  # 六成左右是「一条就说完」
    assert counts[single_cue] > counts[_SHAPE_CUES[1][1]] > counts[_SHAPE_CUES[2][1]]
