"""OpenAI 兼容 chat/completions（httpx，无 SDK）。

百炼、DeepSeek、OpenRouter、本地 vLLM 都是这套协议，差别只在 base_url。

相对旧实现加了两点：
* ``reasoning_effort`` 透传（qwen3 系列 / o 系要），不填就不带这个字段；
* 失败时把 HTTP 状态和响应片段塞进 ``error``，doctor 和日志能直接看出是
  key 错、模型名错，还是网络不通。
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import httpx
from loguru import logger

from silhouette.providers.base import LLMProvider, LLMResponse, ToolCallRequest

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def loads_tolerant(raw: str | None) -> Any:
    """模型吐的 JSON 经常带围栏或尾逗号，尽量抢救。"""
    if raw is None:
        return {}
    if not isinstance(raw, str):
        return raw
    text = raw.strip()
    if not text:
        return {}
    for candidate in (text, _FENCE.sub("", text).strip()):
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            pass
    match = re.search(r"[\[{].*[\]}]", text, re.S)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            pass
    try:
        from json_repair import loads as repair_loads

        return repair_loads(text)
    except Exception:
        return {}


class OpenAICompatProvider(LLMProvider):
    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        temperature: float = 0.9,
        max_tokens: int = 500,
        timeout: float = 90.0,
        proxy: str | None = None,
        extra_headers: dict[str, str] | None = None,
        max_retries: int = 2,
    ):
        super().__init__(model=model, temperature=temperature, max_tokens=max_tokens)
        self._base_url = str(base_url).rstrip("/")
        self._api_key = api_key
        self._timeout = timeout
        self._proxy = proxy or None
        self._headers = {"Content-Type": "application/json", **(extra_headers or {})}
        if api_key:
            self._headers["Authorization"] = f"Bearer {api_key}"
        self._max_retries = max_retries
        self._client: httpx.AsyncClient | None = None

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self._timeout, connect=15.0),
                proxy=self._proxy,
                headers=self._headers,
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": model or self.model,
            "messages": messages,
            "temperature": self.temperature if temperature is None else temperature,
            "max_tokens": max(1, max_tokens or self.max_tokens),
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if reasoning_effort:
            payload["reasoning_effort"] = reasoning_effort

        last_error = ""
        for attempt in range(1, self._max_retries + 2):
            try:
                response = await self._ensure_client().post(
                    f"{self._base_url}/chat/completions", json=payload
                )
                if response.status_code >= 400:
                    last_error = f"HTTP {response.status_code}: {response.text[:300]}"
                    if response.status_code != 429:
                        break
                else:
                    return self._parse(response.json())
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            except Exception as exc:  # 解析失败也归这里
                last_error = f"{type(exc).__name__}: {exc}"
                break

            if attempt <= self._max_retries:
                await asyncio.sleep(0.8 * attempt)

        logger.warning("LLM 调用失败：{}", last_error)
        return LLMResponse(finish_reason="error", error=last_error)

    def _parse(self, body: dict[str, Any]) -> LLMResponse:
        choices = body.get("choices") or []
        if not choices:
            return LLMResponse(finish_reason="error", error="响应里没有 choices")
        choice = choices[0]
        message = choice.get("message") or {}

        tool_calls: list[ToolCallRequest] = []
        for index, call in enumerate(message.get("tool_calls") or []):
            fn = call.get("function") or {}
            tool_calls.append(
                ToolCallRequest(
                    id=call.get("id") or f"call_{index}",
                    name=fn.get("name") or "",
                    arguments=loads_tolerant(fn.get("arguments")) or {},
                )
            )

        usage = body.get("usage") or {}
        return LLMResponse(
            content=message.get("content"),
            tool_calls=[tc for tc in tool_calls if tc.name],
            finish_reason=choice.get("finish_reason") or "stop",
            usage={
                "prompt_tokens": usage.get("prompt_tokens", 0),
                "completion_tokens": usage.get("completion_tokens", 0),
                "total_tokens": usage.get("total_tokens", 0),
            },
        )
