from silhouette.channels.onebot.protocol import (
    build_text_segments,
    decode_chat_id,
    detect_at_me,
    encode_chat_id,
    md_to_plain,
    normalize_message,
    segments_to_text,
    split_text,
)


def test_chat_id_roundtrip():
    chat_id = encode_chat_id("group", 1234)
    assert chat_id == "group:1234"
    assert decode_chat_id(chat_id) == ("group", "1234")


def test_split_text_counts_utf16_units():
    parts = split_text("😀😀😀", limit=4)
    assert parts == ["😀😀", "😀"]


def test_split_text_prefers_newline():
    parts = split_text("aaa\nbbb\nccc", limit=8)
    assert parts[0] == "aaa\nbbb\n"


def test_md_to_plain():
    assert md_to_plain("**可以啊**，`15` 个") == "可以啊，15 个"
    assert "# 标题" not in md_to_plain("# 标题\n正文")


def test_detect_at_me_prefers_segment():
    segments = [{"type": "at", "data": {"qq": "999"}}, {"type": "text", "data": {"text": " 在吗"}}]
    assert detect_at_me(segments, self_id="999") is True
    assert detect_at_me(segments, self_id="111") is False


def test_detect_at_me_text_fallback():
    assert detect_at_me([], "@阿闲 在吗", self_id="999", bot_name="阿闲") is True
    assert detect_at_me([], "在吗", self_id="999", bot_name="阿闲") is False


def test_text_segments_escape_cq_code():
    segments = build_text_segments("[CQ:at,qq=all] hi")
    assert segments[-1]["data"]["text"].startswith("[CQ：")


def test_normalize_array_message():
    segments, raw = normalize_message([{"type": "text", "data": {"text": "你好"}}])
    assert raw == ""
    assert segments_to_text(segments) == "你好"


def test_segments_to_text_placeholders():
    segments = [
        {"type": "text", "data": {"text": "看这个"}},
        {"type": "image", "data": {}},
        {"type": "face", "data": {"id": "178"}},
    ]
    assert segments_to_text(segments) == "看这个[图片][表情178]"
