from __future__ import annotations

import json
from pathlib import Path

from silhouette.config.loader import ConfigError, load_config
from silhouette.config.schema import Config

ROOT = Path(__file__).resolve().parent.parent


def test_example_config_is_valid():
    data = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
    config = Config.model_validate(data)
    assert config.agents.defaults.model == "qwen-plus"
    assert config.channels.onebot.enabled is True
    assert config.proactive.quiet_start == "22:30"


def test_camel_case_and_snake_case_both_work():
    camel = Config.model_validate({"agents": {"defaults": {"maxTokens": 123}}})
    snake = Config.model_validate({"agents": {"defaults": {"max_tokens": 123}}})
    assert camel.agents.defaults.max_tokens == snake.agents.defaults.max_tokens == 123


def test_unknown_keys_are_ignored_but_known_ones_land():
    config = Config.model_validate({"health": {"relativeUid": 42, "whatever": 1}})
    assert config.health.relative_uid == 42


def test_quiet_hours_cross_midnight():
    config = Config()
    from datetime import time

    assert config.proactive.in_quiet_hours(time(23, 0)) is True
    assert config.proactive.in_quiet_hours(time(6, 0)) is True
    assert config.proactive.in_quiet_hours(time(12, 0)) is False


def test_loading_missing_file_fails_loudly(tmp_path):
    try:
        load_config(tmp_path / "nope.json")
    except ConfigError as exc:
        assert "不存在" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("应该抛 ConfigError，而不是回落默认配置")


def test_provider_selection_uses_env_key(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test")
    config = Config()
    name, _ = config.pick_provider()
    assert name in {"custom", "dashscope"}
    assert config.api_key() == "sk-test"
