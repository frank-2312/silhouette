"""配置加载。

一条硬规矩：**加载失败就报错，绝不回落默认值**。
nanobot 那边踩过的坑是 schema 不兼容时 pydantic 报一堆校验错，然后上层默默
用默认配置跑起来——模型换成别的、key 变空，人还以为一切正常。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from silhouette.config.paths import get_default_config_path
from silhouette.config.schema import Config


class ConfigError(RuntimeError):
    """配置读不出来，或读出来是坏的。"""


def _read_json(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"读不了配置文件 {path}：{exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"配置文件不是合法 JSON：{path}\n  第 {exc.lineno} 行：{exc.msg}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"配置文件顶层必须是对象：{path}")
    return data


def load_config(path: str | Path | None = None) -> Config:
    """读配置。显式路径不存在 = 错误；默认路径不存在 = 给一份带提示的错误。"""
    explicit = path is not None
    target = Path(path).expanduser() if path else get_default_config_path()

    if not target.exists():
        hint = (
            f"没有配置文件：{target}\n"
            "  从仓库拷一份再改：copy config.example.json "
            f"{target}"
        )
        if explicit:
            raise ConfigError(f"指定的配置文件不存在：{target}")
        raise ConfigError(hint)

    data = _read_json(target)
    legacy = {"llm", "storage", "gateway"} & set(data)
    if legacy:
        raise ConfigError(
            f"这是 v1 配置（含 {', '.join(sorted(legacy))} 段），当前版本不兼容：{target}\n"
            "  按 config.example.json 重写一份；字段对照：\n"
            "    llm.baseUrl/model        → providers.*.apiBase + agents.defaults.model\n"
            "    gateway.onebot           → channels.onebot\n"
            "    storage.workspace/dbFile → agents.defaults.workspace + health.dbFile"
        )
    try:
        # BaseSettings 会用 SILHOUETTE_* 补齐文件里没写的字段；
        # 文件里写了的以文件为准（init kwargs 优先于 env）。
        config = Config(**data)
    except ValidationError as exc:
        raise ConfigError(f"配置校验失败：{target}\n{exc}") from exc
    return config


def describe_config(config: Config) -> str:
    """doctor 用：只说人需要知道的那几项。"""
    name, _ = config.pick_provider()
    key = config.api_key()
    masked = f"{key[:6]}…{key[-4:]}" if len(key) > 12 else ("已设置" if key else "缺失")
    return "\n".join(
        [
            f"工作区      : {config.workspace_path}",
            f"模型        : {config.agents.defaults.model}（provider={name}）",
            f"API Key     : {masked}",
            f"API Base    : {config.api_base() or '（空）'}",
            f"OneBot      : {'开' if config.channels.onebot.enabled else '关'} "
            f"ws={config.channels.onebot.ws_url}",
            f"手环数据面  : {'开' if config.health.enabled else '关'} "
            f"uid={config.health.relative_uid or '自动'}",
            f"主动消息    : {'开' if config.proactive.enabled else '关'} "
            f"上限 {config.proactive.daily_cap} 条/天",
            f"人格        : 名字={config.persona.name or '（未定，占位）'} "
            f"关系={config.persona.relation}",
        ]
    )
