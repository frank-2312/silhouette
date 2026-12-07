from silhouette.config.schema import Config
from silhouette.providers.base import LLMProvider, LLMResponse, ToolCallRequest, function_tool
from silhouette.providers.openai_compat import OpenAICompatProvider


def build_provider(config: Config) -> LLMProvider:
    """配置 → provider。provider 选错是静默失败的头号来源，所以 key 缺失只告警不兜底。"""
    from loguru import logger

    api_key = config.api_key()
    base_url = config.api_base()
    name, provider_conf = config.pick_provider()
    if not api_key:
        logger.warning("没有找到 API Key（provider={}），模型调用会失败；跑 sil doctor 看缺哪个", name)
    if not base_url:
        logger.warning("provider={} 没有 baseUrl，请求会发不出去", name)
    defaults = config.agents.defaults
    return OpenAICompatProvider(
        api_key=api_key,
        base_url=base_url or "https://api.openai.com/v1",
        model=defaults.model,
        temperature=defaults.temperature,
        max_tokens=defaults.max_tokens,
        proxy=provider_conf.proxy,
        extra_headers=provider_conf.extra_headers or None,
    )


__all__ = [
    "LLMProvider",
    "LLMResponse",
    "OpenAICompatProvider",
    "ToolCallRequest",
    "build_provider",
    "function_tool",
]
