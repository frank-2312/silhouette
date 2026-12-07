"""聊天文本处理：剥 markdown、按 UTF-16 切分。

QQ 的长度口径是 UTF-16 码元（emoji 算两个），不是字符数。切错了会在网关侧
静默截断，所以这里单独实现，也方便单测。
"""

from __future__ import annotations

import re

_CODE_FENCE_RE = re.compile(r"```[A-Za-z0-9_+\-]*\n?([\s\S]*?)```")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_IMAGE_MD_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
_LINK_MD_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")


def _is_table_separator(line: str) -> bool:
    return "|" in line and not re.sub(r"[\s:|\-]", "", line)


def md_to_plain(text: str) -> str:
    """聊天软件不渲染 markdown，先把符号剥掉再发。"""
    out = str(text or "")
    out = _CODE_FENCE_RE.sub(lambda m: m.group(1).rstrip("\n"), out)
    out = _INLINE_CODE_RE.sub(r"\1", out)
    out = _IMAGE_MD_RE.sub(lambda m: m.group(1) or m.group(2), out)
    out = _LINK_MD_RE.sub(r"\1 (\2)", out)
    out = re.sub(r"\*\*\*([^*]+)\*\*\*", r"\1", out)
    out = re.sub(r"\*\*([^*]+)\*\*", r"\1", out)
    out = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"\1", out)
    out = re.sub(r"~~([^~\n]+)~~", r"\1", out)
    out = re.sub(r"^#{1,6}\s+", "", out, flags=re.MULTILINE)
    out = re.sub(r"^>\s?", "", out, flags=re.MULTILINE)
    out = re.sub(r"^\s*[-*+]\s+", "• ", out, flags=re.MULTILINE)
    out = "\n".join(line for line in out.split("\n") if not _is_table_separator(line))
    out = re.sub(r"^[ \t]*\|", "", out, flags=re.MULTILINE)
    out = re.sub(r"\|[ \t]*$", "", out, flags=re.MULTILINE)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


def utf16_len(text: str) -> int:
    return sum(2 if ord(char) > 0xFFFF else 1 for char in text)


def split_text(text: str, limit: int = 1200) -> list[str]:
    """按 UTF-16 码元切分，尽量落在换行处。"""
    if not text:
        return []
    limit = max(1, int(limit))
    parts: list[str] = []
    rest = text
    while rest:
        units = 0
        cut = 0
        last_newline = -1
        for char in rest:
            width = 2 if ord(char) > 0xFFFF else 1
            if units + width > limit:
                break
            units += width
            cut += 1
            if char == "\n":
                last_newline = cut
        if cut >= len(rest):
            parts.append(rest)
            break
        if last_newline > 0:
            cut = last_newline
        elif cut == 0:
            cut = 1
        parts.append(rest[:cut])
        rest = rest[cut:]
    return parts
