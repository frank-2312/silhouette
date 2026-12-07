"""把小米手环 SDK 注入进来。

``mi_fitness`` 不在 PyPI（原仓库已删），只能靠源码注入。查找顺序：
配置 → ``MI_FITNESS_SRC`` → 已安装 → 常见路径。找不到就明确说找不到，
不要假装数据面正常——空数据会让感知块输出「暂无数据」，一句话就穿帮。
"""

from __future__ import annotations

import importlib.util
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from silhouette.config.schema import Config


@dataclass
class VendorInfo:
    path: Path
    source: str


COMMON_PATHS = (
    Path("C:/dev/mi-fitness-main/src"),
    Path("C:/dev/mi-fitness/src"),
    Path("~/mi-fitness/src").expanduser(),
    Path("~/dev/mi-fitness/src").expanduser(),
)


def _usable(path: Path) -> bool:
    return (path / "mi_fitness" / "__init__.py").is_file()


def ensure_mi_fitness(config: Config | None = None) -> VendorInfo | None:
    """确保 ``import mi_fitness`` 能用。返回解析到的位置，失败返回 None。"""
    candidates: list[tuple[Path, str]] = []
    if config and config.health.mi_fitness_src:
        candidates.append((Path(config.health.mi_fitness_src).expanduser(), "config"))
    env = os.environ.get("MI_FITNESS_SRC", "").strip()
    if env:
        candidates.append((Path(env).expanduser(), "env"))

    if importlib.util.find_spec("mi_fitness") is not None:
        module = sys.modules.get("mi_fitness")
        location = Path(getattr(module, "__file__", "") or "").parent
        logger.debug("mi_fitness 已可用：{}", location)
        return VendorInfo(path=location, source="installed")

    for base, source in candidates:
        for candidate in (base, base / "src"):
            if _usable(candidate):
                sys.path.insert(0, str(candidate))
                logger.info("mi_fitness 已从 {} 注入（{}）", candidate, source)
                return VendorInfo(path=candidate, source=source)

    for candidate in COMMON_PATHS:
        if _usable(candidate):
            sys.path.insert(0, str(candidate))
            logger.info("mi_fitness 已从默认路径注入：{}", candidate)
            return VendorInfo(path=candidate, source="common")

    logger.warning(
        "找不到 mi_fitness 源码。三种解法：配置 health.miFitnessSrc、"
        "设环境变量 MI_FITNESS_SRC、或 pip install -e 到源码目录。"
    )
    return None
