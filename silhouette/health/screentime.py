"""屏幕使用时间的接收端（最小版）。

手机端（小米14 采集 App）每小时把「当天累计」快照 POST 过来：每个 app 用了多久、
打开几次、解锁几次。这里只做三件事：

1. 验 token（没配 token 一律拒绝）；
2. 验字段、归一（重算 total、合并重复包名、丢掉 0ms 的）；
3. 按天 upsert 进 ``samples``（``key='screen_time'``，``ts`` = 东八区当天 0 点）。
   同一个 day 反复上传就是覆盖，天然幂等——手机端不用做重试队列。

不做聚合、不做轮询、不调模型。监听只绑 127.0.0.1，公网由 nginx 反代
（``location = /ingest/screen-time``）。

请求::

    POST /ingest/screen-time
    Authorization: Bearer <screenTime.token>
    Content-Type: application/json

    {
      "v": 1,
      "device": "xiaomi14",
      "day": "2026-12-22",
      "unlocks": 37,
      "firstUseAt": 1766368800000,
      "lastUseAt": 1766380000000,
      "apps": [
        {"pkg": "com.tencent.mm", "label": "微信", "ms": 3120000, "launches": 41}
      ]
    }

响应：200 ``{"ok": true, "day": "...", "apps": 35, "totalMs": 123}``。
"""

from __future__ import annotations

import asyncio
import hmac
import json
import re
import time
from datetime import date, datetime, timedelta
from typing import Any

from aiohttp import web
from loguru import logger

from silhouette.config.schema import ScreenTimeConfig
from silhouette.health.store import HealthStore
from silhouette.utils import TZ_CN, now_cn

SCREEN_TIME_KEY = "screen_time"
SCREEN_TIME_UID = 0  # 手机不是亲友，uid 固定 0；samples 的读接口不看 uid
INGEST_PATH = "/ingest/screen-time"
PAYLOAD_VERSION = 1

MAX_APPS_IN = 500  # 上传里的原始条数上限（防滥用）
MAX_APPS = 300  # 合并后落库的条数上限
MAX_MS_PER_APP = 86_400_000  # 单个 app 最多 24h
MAX_UNLOCKS = 5_000
MAX_PAST_DAYS = 60  # 允许补传多久以内
MAX_LABEL = 64
MAX_EPOCH_MS = 4_102_444_800_000  # 2100-01-01

_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ScreenTimeError(ValueError):
    """上传内容不合法；消息可以直接回给调用方。"""


def _as_int(value: Any, name: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or value is None:
        raise ScreenTimeError(f"{name} 必须是整数")
    try:
        num = int(value)
    except (TypeError, ValueError):
        raise ScreenTimeError(f"{name} 必须是整数") from None
    if isinstance(value, float) and not value.is_integer():
        raise ScreenTimeError(f"{name} 必须是整数")
    if not (lo <= num <= hi):
        raise ScreenTimeError(f"{name} 超出范围（{lo}..{hi}）")
    return num


def normalize_screen_time(payload: Any, *, today: date | None = None) -> dict[str, Any]:
    """把一次上传归一成落库的 payload。不合法就抛 ``ScreenTimeError``。"""
    if not isinstance(payload, dict):
        raise ScreenTimeError("body 必须是 JSON 对象")

    version = payload.get("v", PAYLOAD_VERSION)
    if version != PAYLOAD_VERSION:
        raise ScreenTimeError(f"不支持的版本 v={version!r}")

    day_raw = payload.get("day")
    if not isinstance(day_raw, str) or not _DAY_RE.fullmatch(day_raw):
        raise ScreenTimeError("day 必须是 YYYY-MM-DD")
    try:
        day = date.fromisoformat(day_raw)
    except ValueError:
        raise ScreenTimeError(f"day 不是有效日期：{day_raw}") from None
    today = today or now_cn().date()
    if day > today + timedelta(days=1):
        raise ScreenTimeError("day 在未来")
    if day < today - timedelta(days=MAX_PAST_DAYS):
        raise ScreenTimeError(f"day 太旧（超过 {MAX_PAST_DAYS} 天）")

    unlocks = _as_int(payload.get("unlocks", 0), "unlocks", 0, MAX_UNLOCKS)

    apps_raw = payload.get("apps")
    if not isinstance(apps_raw, list):
        raise ScreenTimeError("apps 必须是数组")
    if len(apps_raw) > MAX_APPS_IN:
        raise ScreenTimeError(f"apps 条数超过 {MAX_APPS_IN}")

    merged: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(apps_raw):
        if not isinstance(item, dict):
            raise ScreenTimeError(f"apps[{index}] 必须是对象")
        pkg = item.get("pkg")
        if not isinstance(pkg, str) or not pkg.strip() or len(pkg) > 200:
            raise ScreenTimeError(f"apps[{index}].pkg 必须是非空字符串")
        pkg = pkg.strip()
        ms = _as_int(item.get("ms", 0), f"apps[{index}].ms", 0, MAX_MS_PER_APP)
        if ms <= 0:
            continue
        launches = _as_int(item.get("launches", 0), f"apps[{index}].launches", 0, 100_000)
        label = item.get("label")
        label = " ".join(label.split())[:MAX_LABEL] if isinstance(label, str) else ""
        entry = merged.get(pkg)
        if entry is None:
            merged[pkg] = {"pkg": pkg, "label": label, "ms": ms, "launches": launches}
        else:
            entry["ms"] += ms
            entry["launches"] += launches
            if not entry["label"] and label:
                entry["label"] = label

    if len(merged) > MAX_APPS:
        raise ScreenTimeError(f"app 数量超过 {MAX_APPS}")
    apps = sorted(merged.values(), key=lambda a: (-a["ms"], a["pkg"]))
    total_ms = sum(a["ms"] for a in apps)

    record: dict[str, Any] = {
        "day": day_raw,
        "total_ms": total_ms,
        "unlocks": unlocks,
        "apps": apps,
    }
    device = payload.get("device")
    if isinstance(device, str) and device.strip():
        record["device"] = device.strip()[:64]
    for src, dst in (("firstUseAt", "first_use_at"), ("lastUseAt", "last_use_at")):
        value = payload.get(src)
        if value is not None:
            record[dst] = _as_int(value, src, 0, MAX_EPOCH_MS)
    return record


def day_start_ts(day: str) -> int:
    """``YYYY-MM-DD`` → 东八区当天 0 点的 epoch 秒（samples 的主键）。"""
    parsed = date.fromisoformat(day)
    return int(datetime(parsed.year, parsed.month, parsed.day, tzinfo=TZ_CN).timestamp())


class ScreenTimeIngest:
    """挂在 silhouette 事件循环里的 HTTP 接收端。不新起进程、不装新依赖。"""

    def __init__(self, config: ScreenTimeConfig, store: HealthStore):
        self.config = config
        self.store = store
        self._runner: web.AppRunner | None = None

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #

    def build_app(self) -> web.Application:
        app = web.Application(client_max_size=int(self.config.max_body_bytes))
        app.router.add_post(INGEST_PATH, self._handle)
        return app

    async def start(self) -> None:
        if self._runner is not None:
            return
        runner = web.AppRunner(self.build_app(), access_log=None)
        await runner.setup()
        try:
            site = web.TCPSite(runner, self.config.host, int(self.config.port))
            await site.start()
        except OSError:
            await runner.cleanup()
            raise
        self._runner = runner
        logger.info(
            "屏幕时间接收端已监听 http://{}:{}{}", self.config.host, self.config.port, INGEST_PATH
        )

    async def stop(self) -> None:
        runner, self._runner = self._runner, None
        if runner is not None:
            await runner.cleanup()

    async def run(self) -> None:
        """跑在 Runtime 的任务列表里：起监听后一直等，直到被取消。"""
        try:
            await self.start()
        except OSError as exc:
            logger.error(
                "屏幕时间接收端起不来（{}:{}）：{}", self.config.host, self.config.port, exc
            )
            return
        try:
            await asyncio.Event().wait()
        finally:
            await self.stop()

    # ------------------------------------------------------------------ #
    # 请求处理
    # ------------------------------------------------------------------ #

    @staticmethod
    def _error(status: int, message: str) -> web.Response:
        return web.json_response({"ok": False, "error": message}, status=status)

    def _authorized(self, request: web.Request) -> bool:
        token = self.config.token or ""
        if not token:
            return False  # 没配 token 就不收，绝不放行空 token
        header = request.headers.get("Authorization", "")
        prefix = "Bearer "
        if not header.startswith(prefix):
            return False
        return hmac.compare_digest(header[len(prefix) :].strip().encode(), token.encode())

    async def _handle(self, request: web.Request) -> web.Response:
        if not self.config.token:
            return self._error(503, "screenTime.token 没配置，接收端不收")
        if not self._authorized(request):
            logger.warning("屏幕时间上传鉴权失败（{}）", request.remote or "?")
            return self._error(401, "unauthorized")

        raw = await request.read()
        if not raw:
            return self._error(400, "空 body")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return self._error(400, "body 不是合法 JSON")

        try:
            record = normalize_screen_time(payload)
        except ScreenTimeError as exc:
            logger.warning("屏幕时间上传不合法：{}", exc)
            return self._error(400, str(exc))

        record["received_at"] = int(time.time())
        ts = day_start_ts(record["day"])
        self.store.upsert_samples(SCREEN_TIME_UID, SCREEN_TIME_KEY, [(ts, record)])
        self.store.set_meta("screen_time_last_at", str(record["received_at"]))

        logger.info(
            "屏幕时间 {} → {} 个 app，共 {} 分钟，解锁 {} 次",
            record["day"],
            len(record["apps"]),
            record["total_ms"] // 60_000,
            record["unlocks"],
        )
        return web.json_response(
            {
                "ok": True,
                "day": record["day"],
                "apps": len(record["apps"]),
                "totalMs": record["total_ms"],
            }
        )
