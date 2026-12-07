"""OneBot 11 协议里的纯函数：CQ 转义、UTF-16 切分、@ 识别。

刻意不依赖网络和 asyncio —— 这些琐碎规则最容易出错，抽出来才能单独测。
"""

from __future__ import annotations

import re
from typing import Any, Iterable

# markdown 剥离与切分是所有 Channel 共用的，实现挪到了 gateway.toolkit。
# 这里保留同名导出，外部照旧 ``from ...onebot.protocol import split_text``。
from silhouette.channels.onebot.text import md_to_plain, split_text  # noqa: F401

GROUP = "group"
PRIVATE = "private"
_CHAT_KINDS = (GROUP, PRIVATE)


def encode_chat_id(kind: str, target: str | int) -> str:
    """``group:123`` / ``private:456``。把类型编进 id，发消息就不用维护缓存。"""
    if kind not in _CHAT_KINDS:
        raise ValueError(f"unknown chat kind: {kind!r}")
    return f"{kind}:{target}"


def decode_chat_id(chat_id: str) -> tuple[str, str]:
    kind, _, target = str(chat_id).partition(":")
    if kind not in _CHAT_KINDS or not target:
        raise ValueError(f"malformed OneBot chat_id: {chat_id!r}")
    return kind, target


# --------------------------------------------------------------------------- #
# CQ 字符串
# --------------------------------------------------------------------------- #

_CQ_RE = re.compile(r"\[CQ:([A-Za-z0-9_.\-]+)((?:,[^\]]*)?)\]")
_CQ_AT_RE = re.compile(r"\[CQ:at(?:,[^\]]*?)?qq=(\d+)[^\]]*\]")
_CQ_UNESCAPE = (("&#91;", "["), ("&#93;", "]"), ("&#44;", ","))


def _cq_unescape(value: str) -> str:
    # &amp; 必须最后处理，否则 "&amp;#91;" 会被二次解码成 "["
    for entity, char in _CQ_UNESCAPE:
        value = value.replace(entity, char)
    return value.replace("&amp;", "&")


def _parse_cq_params(raw: str) -> dict[str, str]:
    params: dict[str, str] = {}
    for token in raw.split(","):
        if not token:
            continue
        key, _, value = token.partition("=")
        params[key.strip()] = _cq_unescape(value)
    return params


def parse_cq_string(raw: str) -> list[dict[str, Any]]:
    segments: list[dict[str, Any]] = []
    cursor = 0
    for match in _CQ_RE.finditer(raw):
        if match.start() > cursor:
            text = _cq_unescape(raw[cursor : match.start()])
            if text:
                segments.append({"type": "text", "data": {"text": text}})
        segments.append(
            {"type": match.group(1), "data": _parse_cq_params(match.group(2).lstrip(","))}
        )
        cursor = match.end()
    if cursor < len(raw):
        text = _cq_unescape(raw[cursor:])
        if text:
            segments.append({"type": "text", "data": {"text": text}})
    return segments


def normalize_message(message: Any) -> tuple[list[dict[str, Any]], str]:
    """数组格式优先，CQ 字符串兜底，返回 ``(segments, raw_cq_text)``。"""
    if isinstance(message, list):
        segments = [
            seg for seg in message if isinstance(seg, dict) and isinstance(seg.get("type"), str)
        ]
        return segments, ""
    if isinstance(message, str):
        return parse_cq_string(message), message
    return [], ""


def segments_to_text(segments: Iterable[dict[str, Any]]) -> str:
    """把消息段渲染成给模型看的纯文本，非文本段用方括号占位。"""
    out: list[str] = []
    for seg in segments or []:
        if not isinstance(seg, dict):
            continue
        kind = seg.get("type")
        data = seg.get("data") or {}
        if kind == "text":
            out.append(str(data.get("text") or ""))
        elif kind == "at":
            qq = str(data.get("qq") or "")
            out.append("@全体成员" if qq == "all" else f"@{data.get('name') or qq}")
        elif kind == "face":
            out.append(f"[表情{data.get('id') or ''}]")
        elif kind == "mface":
            out.append("[表情]")
        elif kind == "image":
            out.append("[图片]")
        elif kind == "record":
            out.append("[语音]")
        elif kind == "video":
            out.append("[视频]")
        elif kind == "file":
            out.append(f"[文件{data.get('name') or ''}]")
        elif kind == "reply":
            out.append("[引用消息]")
        elif kind == "json":
            out.append("[卡片消息]")
        elif kind == "forward":
            out.append("[合并转发聊天记录]")
        elif kind:
            out.append(f"[{kind}]")
    return "".join(out).strip()


def extract_media(segments: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """收集媒体元信息，不下载。URL 里的 rkey 一小时就过期，别当永久地址。"""
    media: list[dict[str, Any]] = []
    for seg in segments or []:
        if not isinstance(seg, dict):
            continue
        kind = seg.get("type")
        data = seg.get("data") or {}
        if kind == "image":
            media.append(
                {
                    "kind": "image",
                    "file": str(data.get("file") or ""),
                    "url": str(data.get("url") or ""),
                    "summary": str(data.get("summary") or ""),
                }
            )
        elif kind in ("video", "record"):
            media.append(
                {"kind": kind, "file": str(data.get("file") or ""), "url": str(data.get("url") or "")}
            )
    return media


# --------------------------------------------------------------------------- #
# @ 识别
# --------------------------------------------------------------------------- #

def detect_at_me(
    segments: Iterable[dict[str, Any]],
    raw_text: str = "",
    *,
    self_id: str = "",
    self_nickname: str = "",
    bot_name: str = "",
) -> bool:
    """三层判断：at 段 → 文本 @昵称 → 裸 CQ 码。"""
    ats = [
        str((seg.get("data") or {}).get("qq"))
        for seg in segments or []
        if isinstance(seg, dict) and seg.get("type") == "at"
    ]
    if ats:
        return bool(self_id) and self_id in ats

    text = str(raw_text or "")
    if not text:
        return False
    for name in (self_nickname, bot_name):
        name = str(name or "").strip()
        if name and f"@{name}" in text:
            return True
    if self_id:
        return self_id in _CQ_AT_RE.findall(text)
    return False


# --------------------------------------------------------------------------- #
# 出站
# --------------------------------------------------------------------------- #

def escape_cq_text(text: str) -> str:
    """把 ``[CQ:`` 的半角冒号换掉，防止网关把用户内容当指令执行。"""
    return re.sub(r"\[CQ:", "[CQ：", str(text or ""), flags=re.IGNORECASE)


# md_to_plain / split_text 由 gateway.toolkit 提供（见文件顶部导入）。


def build_text_segments(
    text: str,
    *,
    reply_to: str | int | None = None,
    at_user: str | int | None = None,
) -> list[dict[str, Any]]:
    segments: list[dict[str, Any]] = []
    if reply_to is not None and str(reply_to).strip() != "":
        segments.append({"type": "reply", "data": {"id": str(reply_to).strip()}})
    if at_user is not None and str(at_user).strip() != "":
        segments.append({"type": "at", "data": {"qq": str(at_user).strip()}})
        # 没有这个空格，QQ 会渲染成 "@bot你好"
        segments.append({"type": "text", "data": {"text": " "}})
    segments.append({"type": "text", "data": {"text": escape_cq_text(text)}})
    return segments
