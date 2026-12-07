"""路径与工作区初始化。

工作区（默认 ``~/.silhouette``）是**用户数据**，仓库里只放模板：
第一次启动把模板拷进去，之后除非用户删掉，否则不再覆盖——她的人味是攒出来的，
不能被一次升级冲掉。
"""

from __future__ import annotations

import shutil
from pathlib import Path

from loguru import logger

TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates"

# 模板 → 工作区内的相对路径
WORKSPACE_TEMPLATES = {
    "SOUL.md": "SOUL.md",
    "USER.md": "USER.md",
    "AGENTS.md": "AGENTS.md",
    "memory/MEMORY.md": "memory/MEMORY.md",
}


def get_default_config_path() -> Path:
    return Path("~/.silhouette/config.json").expanduser()


def ensure_workspace(workspace: Path) -> Path:
    workspace = Path(workspace).expanduser()
    for sub in ("memory", "sessions", "logs", "media"):
        (workspace / sub).mkdir(parents=True, exist_ok=True)
    return workspace


def sync_workspace_templates(workspace: Path) -> list[str]:
    """缺失的模板补上，已存在的一律不动。返回本次新建的文件。"""
    created: list[str] = []
    workspace = Path(workspace).expanduser()
    for source_name, target_name in WORKSPACE_TEMPLATES.items():
        source = TEMPLATE_DIR / source_name
        target = workspace / target_name
        if not source.exists() or target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        created.append(target_name)
    if created:
        logger.info("工作区模板已补齐：{}", ", ".join(created))
    return created
