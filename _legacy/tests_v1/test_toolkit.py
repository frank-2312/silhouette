from __future__ import annotations

import pytest

from silhouette.gateway.toolkit import (
    OutboundGuard,
    RateLimitedError,
    md_to_plain,
    split_text,
    utf16_len,
)


def test_md_to_plain_strips_markup():
    assert md_to_plain("**粗** 和 `code`") == "粗 和 code"
    assert md_to_plain("## 标题") == "标题"
    assert md_to_plain("") == ""


def test_utf16_len_counts_emoji_as_two_units():
    assert utf16_len("ab") == 2
    assert utf16_len("😀") == 2
    assert utf16_len("a😀") == 3


def test_split_text_keeps_utf16_budget():
    text = "你好世界" * 30
    parts = split_text(text, limit=40)
    assert all(utf16_len(part) <= 40 for part in parts)
    assert "".join(parts) == text


def test_guard_skips_duplicate_within_window():
    guard = OutboundGuard(dedupe_window_ms=5000)
    assert not guard.is_duplicate("c1", "在吗")
    guard.mark_sent("c1", "在吗")
    assert guard.is_duplicate("c1", "在吗")
    # 不同会话互不影响
    assert not guard.is_duplicate("c2", "在吗")


def test_guard_raises_on_minute_quota():
    guard = OutboundGuard(max_per_minute=2)
    guard.check_rate("c1")
    guard.check_rate("c1")
    with pytest.raises(RateLimitedError):
        guard.check_rate("c1")


def test_guard_without_quota_never_raises():
    guard = OutboundGuard()
    for _ in range(50):
        guard.check_rate("c1")


def test_guard_gap_is_bounded():
    guard = OutboundGuard(min_gap_ms=100, max_gap_ms=200)
    gap = guard.gap("很短的句子")
    assert 0.0 <= gap <= 12.0
