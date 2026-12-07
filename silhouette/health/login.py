"""手环扫码登录。

SDK 自带的 `mi-fitness-login` 也能用，但它把 token 写死在当前目录，而且要先
搞清 `mi_fitness` 装没装。这里把它收进项目：token 落到配置指定的位置，
二维码在终端里直接渲染一份、再存一张 PNG（终端扫不出来时用图片）。

二维码的渲染/编码在 ``silhouette.qr``，NapCat 登录也用同一套。
"""

from __future__ import annotations

import asyncio
from typing import Awaitable, Callable

from loguru import logger

from silhouette.config.schema import Config
from silhouette.health.vendor import ensure_mi_fitness
from silhouette.qr import build_qr, render_terminal, save_png, to_png_bytes

__all__ = [
    "HealthLoginError",
    "build_qr",
    "login_with_qr",
    "render_terminal",
    "save_png",
    "to_png_bytes",
]

QrCallback = Callable[[str, str], Awaitable[None]]


class HealthLoginError(RuntimeError):
    """扫码失败/超时/缺 SDK。"""


async def login_with_qr(
    config: Config,
    *,
    on_qr: QrCallback | None = None,
    max_wait: float = 300.0,
) -> str:
    """走一遍扫码登录，把 token 存到 ``health.tokenFile``，返回 user_id。"""
    if ensure_mi_fitness(config) is None:
        raise HealthLoginError(
            "找不到 mi_fitness 源码。把 health.miFitnessSrc 指向 "
            "C:/dev/mi-fitness-main/src，或设环境变量 MI_FITNESS_SRC。"
        )

    from mi_fitness.auth import XiaomiAuth
    from mi_fitness.exceptions import AuthError

    token_path = config.health.token_path()

    async with XiaomiAuth() as auth:
        try:
            # SDK 的长轮询单次请求最多挂 60 秒，自己在外面再兜一道墙钟上限
            await asyncio.wait_for(
                auth.login_qr(qr_callback=on_qr, max_wait=max_wait),
                timeout=max_wait + 20,
            )
        except asyncio.TimeoutError as exc:
            raise HealthLoginError(f"扫码超时（{int(max_wait)} 秒），再试一次") from exc
        except AuthError as exc:
            raise HealthLoginError(f"扫码登录失败：{exc}") from exc

        token_path.parent.mkdir(parents=True, exist_ok=True)
        auth.save_token(token_path)
        user_id = str(auth.token.user_id or "")
        logger.info("扫码登录成功，token 已写入 {}", token_path)
        return user_id
