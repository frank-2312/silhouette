"""读写 config.json / profile.json，并把默认人设铺到工作区。"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from loguru import logger

from silhouette.config.schema import AppConfig, Profile

CONFIG_ENV = "SILHOUETTE_CONFIG"
DEFAULT_HOME = "~/.silhouette"

_current_config_path: Path | None = None


def set_config_path(path: Path) -> None:
    global _current_config_path
    _current_config_path = path


def get_config_path() -> Path:
    if _current_config_path:
        return _current_config_path
    override = os.environ.get(CONFIG_ENV)
    if override:
        return Path(override).expanduser()
    return Path(DEFAULT_HOME).expanduser() / "config.json"


def default_profile_path() -> Path:
    """包内自带的 profile.json，作为工作区缺失时的模板。"""
    return Path(__file__).resolve().parent.parent / "prompts" / "profile.json"


def load_config(path: Path | None = None) -> AppConfig:
    config_path = path or get_config_path()
    if config_path.exists():
        try:
            data = json.loads(config_path.read_text(encoding="utf-8-sig"))
            return AppConfig.model_validate(data)
        except Exception as exc:  # 配置坏了不该让进程起不来
            logger.warning("读取配置失败 {}: {}（使用默认值）", config_path, exc)
    return AppConfig()


def save_config(config: AppConfig, path: Path | None = None) -> Path:
    config_path = path or get_config_path()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        json.dumps(config.model_dump(by_alias=True), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return config_path


def load_profile(workspace: Path, path: Path | None = None) -> Profile:
    """载入行为配置；缺失时把包内模板复制过去再读。"""
    profile_path = path or (workspace / "profile.json")
    if not profile_path.exists():
        template = default_profile_path()
        if template.exists():
            profile_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(template, profile_path)
            logger.info("已生成默认人设：{}", profile_path)
    if not profile_path.exists():
        return Profile()
    try:
        data = json.loads(profile_path.read_text(encoding="utf-8-sig"))
        return Profile.model_validate(data)
    except Exception as exc:
        logger.warning("读取人设失败 {}: {}（使用默认值）", profile_path, exc)
        return Profile()


def save_profile(profile: Profile, workspace: Path, path: Path | None = None) -> Path:
    profile_path = path or (workspace / "profile.json")
    profile_path.parent.mkdir(parents=True, exist_ok=True)
    profile_path.write_text(
        json.dumps(profile.model_dump(by_alias=True), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return profile_path


def ensure_workspace(workspace: Path) -> dict[str, Path]:
    """建好工作区骨架，返回常用路径。"""
    dirs = {
        "root": workspace,
        "sessions": workspace / "sessions",
        "logs": workspace / "logs",
        "media": workspace / "media",
    }
    for path in dirs.values():
        path.mkdir(parents=True, exist_ok=True)
    return dirs
