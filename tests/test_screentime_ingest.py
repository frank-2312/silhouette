from __future__ import annotations

import asyncio
import json
import socket
from datetime import date, datetime

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from silhouette.config.schema import Config, ScreenTimeConfig
from silhouette.health.screentime import (
    INGEST_PATH,
    SCREEN_TIME_KEY,
    ScreenTimeIngest,
    day_start_ts,
    normalize_screen_time,
)
from silhouette.health.store import HealthStore
from silhouette.utils import TZ_CN

TODAY = date(2026, 12, 22)


def _payload(**overrides):
    body = {
        "v": 1,
        "device": "xiaomi14",
        "day": "2026-12-22",
        "unlocks": 12,
        "firstUseAt": 1766368800000,
        "lastUseAt": 1766380000000,
        "apps": [
            {"pkg": "com.tencent.mm", "label": "微信", "ms": 3120000, "launches": 41},
            {"pkg": "tv.danmaku.bili", "label": "哔哩哔哩", "ms": 6480000, "launches": 9},
        ],
    }
    body.update(overrides)
    return body


# --------------------------------------------------------------------------- #
# 归一 / 校验
# --------------------------------------------------------------------------- #


def test_normalize_merges_dedupes_and_sorts():
    body = _payload(
        apps=[
            {"pkg": "com.a", "label": "A", "ms": 1000, "launches": 1},
            {"pkg": "com.b", "label": "", "ms": 5000, "launches": 2},
            {"pkg": "com.a", "label": "别名", "ms": 2000, "launches": 3},
            {"pkg": "com.zero", "label": "零", "ms": 0, "launches": 99},
        ]
    )
    record = normalize_screen_time(body, today=TODAY)
    assert [a["pkg"] for a in record["apps"]] == ["com.b", "com.a"]
    assert record["apps"][0] == {"pkg": "com.b", "label": "", "ms": 5000, "launches": 2}
    assert record["apps"][1] == {"pkg": "com.a", "label": "A", "ms": 3000, "launches": 4}
    assert record["total_ms"] == 8000
    assert record["unlocks"] == 12
    assert record["day"] == "2026-12-22"
    assert record["device"] == "xiaomi14"
    assert record["first_use_at"] == 1766368800000
    assert record["last_use_at"] == 1766380000000
    assert "received_at" not in record  # 落库前才由 handler 补


def test_normalize_total_ignores_client_total():
    record = normalize_screen_time(_payload(totalMs=999999), today=TODAY)
    assert record["total_ms"] == 3120000 + 6480000


@pytest.mark.parametrize(
    "body",
    [
        [],
        "x",
        _payload(v=2),
        _payload(day="2026/12/22"),
        _payload(day="2026-02-30"),
        _payload(day="2026-12-24"),  # 明天之后
        _payload(day="2025-01-01"),  # 太旧
        _payload(unlocks=-1),
        _payload(unlocks="很多"),
        _payload(unlocks=True),
        _payload(apps="nope"),
        _payload(apps=[{"label": "无包名", "ms": 1}]),
        _payload(apps=[{"pkg": "com.a", "ms": -5}]),
        _payload(apps=[{"pkg": "com.a", "ms": 86400001}]),
        _payload(apps=[{"pkg": "com.a", "ms": 1.5}]),
        _payload(apps=[{"pkg": "com.a", "ms": 1, "launches": -1}]),
        _payload(apps=[{"pkg": "com.a", "ms": 1}] * 501),
    ],
)
def test_normalize_rejects_bad_payload(body):
    with pytest.raises(ValueError):
        normalize_screen_time(body, today=TODAY)


def test_normalize_limits():
    # 昨天、明天（跨时区）都收
    assert normalize_screen_time(_payload(day="2026-12-21"), today=TODAY)["day"] == "2026-12-21"
    assert normalize_screen_time(_payload(day="2026-12-23"), today=TODAY)["day"] == "2026-12-23"
    # 空 apps 合法（当天还没用手机）
    record = normalize_screen_time(_payload(apps=[]), today=TODAY)
    assert record["apps"] == [] and record["total_ms"] == 0
    # 超长 label 截断
    long_label = "很长" * 100
    record = normalize_screen_time(
        _payload(apps=[{"pkg": "com.a", "label": long_label, "ms": 1}]), today=TODAY
    )
    assert len(record["apps"][0]["label"]) == 64


def test_day_start_ts_is_cst_midnight():
    ts = day_start_ts("2026-12-22")
    assert datetime.fromtimestamp(ts, tz=TZ_CN) == datetime(2026, 12, 22, tzinfo=TZ_CN)
    assert datetime.fromtimestamp(ts, tz=TZ_CN).strftime("%Y-%m-%d") == "2026-12-22"


# --------------------------------------------------------------------------- #
# HTTP 层
# --------------------------------------------------------------------------- #


def _ingest(tmp_path, token="s3cret", **overrides) -> tuple[ScreenTimeIngest, HealthStore]:
    store = HealthStore(tmp_path / "h.db")
    cfg = ScreenTimeConfig(enabled=True, token=token, **overrides)
    return ScreenTimeIngest(cfg, store), store


async def test_ingest_stores_day_and_is_idempotent(tmp_path):
    ingest, store = _ingest(tmp_path)
    async with TestClient(TestServer(ingest.build_app())) as client:
        resp = await client.post(
            INGEST_PATH, json=_payload(), headers={"Authorization": "Bearer s3cret"}
        )
        assert resp.status == 200
        data = await resp.json()
        assert data == {"ok": True, "day": "2026-12-22", "apps": 2, "totalMs": 9600000}

        rows = store.samples(SCREEN_TIME_KEY)
        assert len(rows) == 1
        row = rows[0]
        assert row["day"] == "2026-12-22"
        assert row["total_ms"] == 9600000
        assert row["unlocks"] == 12
        assert row["apps"][0]["pkg"] == "tv.danmaku.bili"
        assert row["received_at"] > 0
        assert store.meta("screen_time_last_at") != ""

        # 同一小时后的下一次快照：覆盖同一行，不翻倍
        again = _payload(unlocks=20, apps=[{"pkg": "com.tencent.mm", "ms": 5000000, "launches": 50}])
        resp = await client.post(
            INGEST_PATH, json=again, headers={"Authorization": "Bearer s3cret"}
        )
        assert resp.status == 200
        rows = store.samples(SCREEN_TIME_KEY)
        assert len(rows) == 1
        assert rows[0]["unlocks"] == 20
        assert rows[0]["total_ms"] == 5000000
        assert [a["pkg"] for a in rows[0]["apps"]] == ["com.tencent.mm"]

        # 新的一天另起一行
        resp = await client.post(
            INGEST_PATH,
            json=_payload(day="2026-12-21"),
            headers={"Authorization": "Bearer s3cret"},
        )
        assert resp.status == 200
        assert {r["day"] for r in store.samples(SCREEN_TIME_KEY)} == {"2026-12-21", "2026-12-22"}
    store.close()


async def test_ingest_auth(tmp_path):
    ingest, store = _ingest(tmp_path)
    async with TestClient(TestServer(ingest.build_app())) as client:
        assert (await client.post(INGEST_PATH, json=_payload())).status == 401
        bad = await client.post(
            INGEST_PATH, json=_payload(), headers={"Authorization": "Bearer wrong"}
        )
        assert bad.status == 401
        assert (await client.get(INGEST_PATH)).status == 405
    assert store.samples(SCREEN_TIME_KEY) == []
    store.close()


async def test_ingest_refuses_empty_token(tmp_path):
    ingest, store = _ingest(tmp_path, token="")
    async with TestClient(TestServer(ingest.build_app())) as client:
        resp = await client.post(
            INGEST_PATH, json=_payload(), headers={"Authorization": "Bearer "}
        )
        assert resp.status == 503
    assert store.samples(SCREEN_TIME_KEY) == []
    store.close()


async def test_ingest_bad_body_is_400(tmp_path):
    ingest, store = _ingest(tmp_path)
    async with TestClient(TestServer(ingest.build_app())) as client:
        headers = {"Authorization": "Bearer s3cret"}
        assert (await client.post(INGEST_PATH, data=b"not json", headers=headers)).status == 400
        assert (await client.post(INGEST_PATH, data=b"", headers=headers)).status == 400
        resp = await client.post(INGEST_PATH, json=_payload(day="bad"), headers=headers)
        assert resp.status == 400
        assert (await resp.json())["ok"] is False
    assert store.samples(SCREEN_TIME_KEY) == []
    store.close()


async def test_ingest_body_size_capped(tmp_path):
    ingest, store = _ingest(tmp_path, max_body_bytes=64)
    async with TestClient(TestServer(ingest.build_app())) as client:
        resp = await client.post(
            INGEST_PATH, json=_payload(), headers={"Authorization": "Bearer s3cret"}
        )
        assert resp.status == 413
    assert store.samples(SCREEN_TIME_KEY) == []
    store.close()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def test_run_starts_listener_and_stops_cleanly(tmp_path):
    port = _free_port()
    ingest, store = _ingest(tmp_path, host="127.0.0.1", port=port)
    task = asyncio.create_task(ingest.run())
    try:
        for _ in range(60):  # 最多等 3 秒
            try:
                await asyncio.open_connection("127.0.0.1", port)
                break
            except OSError:
                await asyncio.sleep(0.05)
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"http://127.0.0.1:{port}{INGEST_PATH}",
                data=json.dumps(_payload()).encode(),
                headers={
                    "Authorization": "Bearer s3cret",
                    "Content-Type": "application/json",
                },
            ) as resp:
                assert resp.status == 200
        assert len(store.samples(SCREEN_TIME_KEY)) == 1
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # 停了以后端口应已释放
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", port))
        store.close()


# --------------------------------------------------------------------------- #
# 配置
# --------------------------------------------------------------------------- #


def test_config_screen_time_block():
    cfg = Config.model_validate(
        {"screenTime": {"enabled": True, "port": 9001, "token": "abc"}}
    )
    assert cfg.screen_time.enabled is True
    assert cfg.screen_time.port == 9001
    assert cfg.screen_time.host == "127.0.0.1"
    assert cfg.screen_time.token == "abc"
    assert cfg.screen_time.max_body_bytes == 65536

    default = Config.model_validate({})
    assert default.screen_time.enabled is False
    assert default.screen_time.token == ""
