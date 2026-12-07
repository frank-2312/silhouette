"""三类接口归一。

小米那套接口有分工，混着用会出问题：

* ``get_latest_data``      —— 当前快照（一次拿全，写 ``latest``）
* ``get_aggregated_data``  —— 按天聚合（7 个 key，写 ``samples``）
* ``get_fitness_data``     —— 原始测量（体重/血压，API 不做聚合，也写 ``samples``）

首次运行回补 14 天，让基线立刻存在；之后每次只拉 2 天，够覆盖延迟就行。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from loguru import logger

from silhouette.config.schema import Config
from silhouette.health.store import HealthStore
from silhouette.health.vendor import ensure_mi_fitness


class HealthAuthError(RuntimeError):
    """token 失效/缺失，需要重新扫码。"""


@dataclass
class SyncResult:
    ok: bool = False
    uid: int = 0
    samples_written: int = 0
    latest_keys: list[str] = field(default_factory=list)
    fingerprint: str = ""
    error: str = ""

    # 这一轮到底拉了多大窗口、覆盖到哪儿、上游停在哪
    days: int = 0
    window_start: int = 0
    upstream_at: int = 0
    last_sync_at: int = 0
    per_key: dict[str, int] = field(default_factory=dict)
    not_shared: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def updated(self) -> bool:
        return bool(self.latest_keys)


# --------------------------------------------------------------------------- #
# 规范化：SDK 模型 → 我们自己的扁平 payload
# --------------------------------------------------------------------------- #


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _sleep_payload(model: Any) -> dict[str, Any]:
    bedtime = 0
    segments = getattr(model, "segment_details", None) or []
    if segments:
        bedtime = _int(getattr(segments[0], "bedtime", 0))
    return {
        "time": _int(getattr(model, "time", 0)),
        "total": _int(getattr(model, "total_duration", 0)),
        "score": _int(getattr(model, "sleep_score", 0)),
        "deep": _int(getattr(model, "sleep_deep_duration", 0)),
        "light": _int(getattr(model, "sleep_light_duration", 0)),
        "rem": _int(getattr(model, "sleep_rem_duration", 0)),
        "awake": _int(getattr(model, "sleep_awake_duration", 0)),
        "avg_hr": _int(getattr(model, "avg_hr", 0)),
        "bedtime": bedtime,
    }


def _steps_payload(model: Any) -> dict[str, Any]:
    return {
        "time": _int(getattr(model, "time", 0)),
        "steps": _int(getattr(model, "steps", 0)),
        "distance": _int(getattr(model, "distance", 0)),
        "calories": _int(getattr(model, "calories", 0)),
        "goal": _int(getattr(model, "goal", 0)),
    }


def _heart_payload(model: Any) -> dict[str, Any]:
    return {
        "time": _int(getattr(model, "time", 0)),
        "avg_hr": _int(getattr(model, "avg_hr", 0)),
        "avg_rhr": _int(getattr(model, "avg_rhr", 0)),
        "max_hr": _int(getattr(model, "max_hr", 0)),
        "min_hr": _int(getattr(model, "min_hr", 0)),
    }


def _spo2_payload(model: Any) -> dict[str, Any]:
    if hasattr(model, "avg_spo2"):
        return {
            "time": _int(getattr(model, "time", 0)),
            "avg": _int(getattr(model, "avg_spo2", 0)),
            "min": _int(getattr(model, "min_spo2", 0)),
            "max": _int(getattr(model, "max_spo2", 0)),
        }
    value = _int(getattr(model, "spo2", 0))
    return {"time": _int(getattr(model, "time", 0)), "avg": value, "min": value, "max": value}


def _weight_payload(model: Any) -> dict[str, Any]:
    return {
        "time": _int(getattr(model, "time", 0)),
        "weight": float(getattr(model, "weight", 0) or 0),
        "bmi": float(getattr(model, "bmi", 0) or 0),
    }


def _bp_payload(model: Any) -> dict[str, Any]:
    return {
        "time": _int(getattr(model, "time", 0)),
        "systolic": _int(getattr(model, "systolic", 0)),
        "diastolic": _int(getattr(model, "diastolic", 0)),
        "pulse": _int(getattr(model, "pulse", 0) or 0),
    }


_AGGREGATED = {
    "sleep": ("get_sleep", _sleep_payload),
    "steps": ("get_steps", _steps_payload),
    "heart_rate": ("get_heart_rate", _heart_payload),
    "calories": ("get_calories_history", None),
    "valid_stand": ("get_valid_stand_history", None),
    "intensity": ("get_intensity_history", None),
    "spo2": ("get_spo2_history", _spo2_payload),
}

_FITNESS = {
    "weight": ("get_weight_history", _weight_payload),
    "blood_pressure": ("get_blood_pressure_history", _bp_payload),
}


class HealthSync:
    def __init__(self, config: Config, store: HealthStore):
        self.config = config
        self.store = store
        self._vendor_ready = False

    # ------------------------------------------------------------------ #

    def _ensure_vendor(self) -> None:
        if self._vendor_ready:
            return
        if ensure_mi_fitness(self.config) is None:
            raise HealthAuthError(
                "找不到 mi_fitness 源码；把 health.miFitnessSrc 指向 "
                "C:/dev/mi-fitness-main/src，或设 MI_FITNESS_SRC"
            )
        self._vendor_ready = True

    def _token_path(self) -> Path:
        return self.config.health.token_path()

    async def resolve_uid(self, client: Any) -> int:
        """确定读哪个亲友，并顺手记下「上游最后一次同步」的时间。

        ``latest_data_time`` 是判断数据新不新鲜的正确来源：按天聚合的 ts 是
        当天 00:00，拿它算陈旧度会一直误报「十几小时没同步」。
        """
        from mi_fitness.client.relatives import get_relatives

        members = await get_relatives(client)
        if not members:
            raise HealthAuthError(
                "亲友列表是空的。先在小米运动健康 App 里用另一个号把自己加成亲友，"
                "并授权共享数据（SDK 只能读亲友，不能读自己）。"
            )

        wanted = int(self.config.health.relative_uid or 0)
        member = next((m for m in members if int(m.relative_uid) == wanted), None) if wanted else None
        if member is None:
            member = members[0]
            if wanted:
                logger.warning("relativeUid={} 不在亲友列表里，改用 {}", wanted, member.relative_uid)
        uid = int(member.relative_uid)
        upstream = int(getattr(member, "latest_data_time", 0) or 0)
        if upstream:
            self.store.set_meta("latest_data_time", str(upstream))
            self.store.set_meta("member_note", str(getattr(member, "relative_note", "") or ""))
        logger.info(
            "读取亲友 {}（上游最后同步 {}）",
            uid,
            time.strftime("%m-%d %H:%M", time.localtime(upstream)) if upstream else "未知",
        )
        return uid

    async def sync_once(self, *, days: int | None = None, full: bool = False) -> SyncResult:
        """拉一轮数据。指纹不变也算成功，只是没有新东西。

        ``days`` 临时指定窗口（``sil health sync --days 7`` 补历史缺口）；
        ``full`` 强制按 ``backfill_days`` 重新回补，不看 ``meta.backfilled``。
        """
        token = self._token_path()
        if not token.exists():
            self.store.set_meta("needs_relogin", "1")
            raise HealthAuthError(f"token 文件不存在：{token}（先跑 sil health login）")

        self._ensure_vendor()
        from mi_fitness import AuthError, MiHealthClient, TokenExpiredError
        from mi_fitness.client import data as hdata

        try:
            client = MiHealthClient.from_token(token)
        except Exception as exc:
            self.store.set_meta("needs_relogin", "1")
            raise HealthAuthError(f"token 读不出来：{exc}") from exc

        first_run = full or self.store.meta("backfilled") != "1"
        window = int(days or 0) or (
            self.config.health.backfill_days if first_run else self.config.health.sync_days
        )
        window = max(1, window)

        try:
            uid = await self.resolve_uid(client)
            result = SyncResult(
                uid=uid,
                days=window,
                window_start=int(time.time()) - window * 86400,
            )
            self.store.set_meta("uid", str(uid))
            await self._sync_aggregated(hdata, client, uid, window, result)
            await self._sync_fitness(hdata, client, uid, window, result)
            await self._sync_latest(hdata, client, uid, result)
        except (TokenExpiredError, AuthError) as exc:
            self.store.set_meta("needs_relogin", "1")
            raise HealthAuthError(f"登录态失效：{exc}") from exc

        result.last_sync_at = int(time.time())
        self.store.set_meta("last_sync_at", result.last_sync_at)
        self.store.set_meta("last_sync_days", window)
        self.store.set_meta("needs_relogin", "0")
        if first_run:
            self.store.set_meta("backfilled", "1")
        result.upstream_at = _int(self.store.meta("latest_data_time", "0"))
        result.fingerprint = self.store.fingerprint()
        result.ok = True
        logger.info(
            "同步完成：uid={} 窗口 {} 天，样本 {} 条，最新指标 {} 个",
            uid,
            window,
            result.samples_written,
            len(result.latest_keys),
        )
        return result

    # ------------------------------------------------------------------ #

    async def _sync_aggregated(self, hdata, client, uid: int, days: int, result: SyncResult) -> None:
        from mi_fitness.exceptions import DataNotSharedError

        for key, (func_name, mapper) in _AGGREGATED.items():
            func = getattr(hdata, func_name, None)
            if func is None:
                continue
            try:
                items = await func(client, uid, days=days)
            except DataNotSharedError:
                logger.debug("{} 未共享给亲友，跳过", key)
                result.not_shared.append(key)
                continue
            except Exception as exc:
                logger.warning("拉取 {} 失败：{}", key, exc)
                result.errors.append(f"{key}: {exc}")
                continue
            rows: list[tuple[int, dict[str, Any]]] = []
            for item in items:
                payload = mapper(item) if mapper else item.model_dump()
                ts = _int(payload.get("time") or 0)
                if ts:
                    rows.append((ts, payload))
            result.per_key[key] = len(rows)
            if rows:
                result.samples_written += self.store.upsert_samples(uid, key, rows)

    async def _sync_fitness(self, hdata, client, uid: int, days: int, result: SyncResult) -> None:
        from mi_fitness.exceptions import DataNotSharedError

        for key, (func_name, mapper) in _FITNESS.items():
            func = getattr(hdata, func_name, None)
            if func is None:
                continue
            try:
                items = await func(client, uid, days=days)
            except DataNotSharedError:
                result.not_shared.append(key)
                continue
            except Exception as exc:
                logger.warning("拉取 {} 失败：{}", key, exc)
                result.errors.append(f"{key}: {exc}")
                continue
            rows = []
            for item in items:
                payload = mapper(item)
                ts = _int(payload.get("time") or 0)
                if ts:
                    rows.append((ts, payload))
            result.per_key[key] = len(rows)
            if rows:
                result.samples_written += self.store.upsert_samples(uid, key, rows)

    async def _sync_latest(self, hdata, client, uid: int, result: SyncResult) -> None:
        from mi_fitness.exceptions import DataNotSharedError

        try:
            snapshot = await hdata.get_latest_data(client, uid)
        except DataNotSharedError:
            logger.warning("所有数据都未共享，latest 为空")
            return
        except Exception as exc:
            logger.warning("拉取最新快照失败：{}", exc)
            return

        fallback_ts = _int(getattr(snapshot, "updated_time", 0)) or int(time.time())
        mapping = {
            "sleep": (_sleep_payload, "sleep"),
            "steps": (_steps_payload, "steps"),
            "spo2": (_spo2_payload, "spo2"),
            "weight": (_weight_payload, "weight"),
            "blood_pressure": (_bp_payload, "blood_pressure"),
        }
        for key, (mapper, attr) in mapping.items():
            model = getattr(snapshot, attr, None)
            if model is None:
                continue
            payload = mapper(model)
            ts = _int(payload.get("time")) or fallback_ts
            self.store.upsert_latest(uid, key, ts, payload)
            result.latest_keys.append(key)

        heart = getattr(snapshot, "heart_rate", None)
        if heart is not None:
            payload = {
                "time": _int(getattr(heart, "time", 0)) or fallback_ts,
                "bpm": _int(getattr(heart, "bpm", 0)),
            }
            newest = self.store.samples("heart_rate", limit=1)
            if newest:
                for field in ("avg_rhr", "avg_hr", "max_hr", "min_hr"):
                    payload.setdefault(field, newest[0].get(field, 0))
            self.store.upsert_latest(uid, "heart_rate", _int(payload["time"]), payload)
            result.latest_keys.append("heart_rate")

        # latest 缺的指标（有时快照只给一部分）用当天样本兜底，感知层才不会瞎
        for key in ("sleep", "steps", "heart_rate", "spo2"):
            if key in result.latest_keys:
                continue
            samples = self.store.samples(key, limit=1)
            if samples:
                payload = dict(samples[0])
                self.store.upsert_latest(uid, key, _int(payload.get("time") or 0), payload)
                result.latest_keys.append(f"{key}(fallback)")

        if result.latest_keys:
            self.store.set_meta("latest_synced_at", int(time.time()))
