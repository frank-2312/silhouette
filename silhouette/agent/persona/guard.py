"""后置输出校验：把说教味按死在发送前。

prompt 里的禁句区会随时间漂移——模型训练先验太强，聊五十轮就会开始「早点睡呀」。
所以必须有代码兜底：发送前扫一遍，命中就带着修正指令重写一次；还命中就把
那句话删掉。

这里只拦「助理味」的说教/健康建议。亲昵、想念、撒娇这类话不再做关键词拦截：
硬拦会把语气压得很假，交给 prompt 和上下文自己把握。
"""

from __future__ import annotations

import re

ADVICE = (
    "建议你",
    "建议您",
    "为了你的健康",
    "为了您好",
    "要注意",
    "记得多喝",
    "多喝热水",
    "按时吃饭",
    "注意身体",
    "早点休息",
    "早点睡",
    "别熬夜了",
    "要好好照顾自己",
    "应该多",
    "最好还是",
)

_SENTENCE = re.compile(r"[^。！？!?\n]*[。！？!?\n]?")


def scan(text: str) -> list[str]:
    """返回命中的特征词。空列表 = 干净。"""
    body = str(text or "")
    return [word for word in ADVICE if word in body]


def is_clean(text: str) -> bool:
    return not scan(text)


def strip_offending(text: str) -> str:
    """把含违规词的句子整句删掉。删完为空就返回空串，由调用方兜底。"""
    kept: list[str] = []
    for sentence in _SENTENCE.findall(str(text or "")):
        if not sentence.strip():
            continue
        if scan(sentence):
            continue
        kept.append(sentence)
    return "".join(kept).strip()


def rewrite_note(hits: list[str]) -> str:
    """给模型的修正指令。不说「请不要」，直接给替代写法。"""
    joined = "、".join(hits[:4])
    return (
        f"（系统提示，用户看不到）你刚才那句里有「{joined}」，这不是你会说的话。"
        "重写一遍：别说教，别给健康建议，别写叮嘱。"
        "你可以损他一句、说自己的事，或者干脆只回两三个字。"
    )
