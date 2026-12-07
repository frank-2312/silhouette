from __future__ import annotations

import sys
import types
from datetime import datetime

from silhouette.config.schema import Config, HealthConfig
from silhouette.health.store import HealthStore
from silhouette.health.sync import HealthSync
from silhouette.utils import TZ_CN


def ts(hour: int, minute: int = 0, day: int = 21) -> int:
    return int(datetime(2026, 11, day, hour, minute, tzinfo=TZ_CN).timestamp())


class Model:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)

    def model_dump(self) -> dict:
        return dict(self.__dict__)


def install_fake_sdk(monkeypatch, seen: list[int] | None = None):
    data = types.ModuleType("mi_fitness.client.data")

    def _note(days):
        if seen is not None:
            seen.append(days)

    async def get_sleep(client, uid, days=1):
        _note(days)
        return [
            Model(
                time=ts(7),
                total_duration=350,
                sleep_score=61,
                sleep_deep_duration=48,
                sleep_light_duration=290,
                sleep_rem_duration=12,
                sleep_awake_duration=5,
                avg_hr=58,
                segment_details=[Model(bedtime=ts(1, 12))],
            )
        ]

    async def get_steps(client, uid, days=1):
        _note(days)
        return [Model(time=ts(9), steps=2100, distance=1500, calories=120, goal=8000)]

    async def get_heart_rate(client, uid, days=1):
        _note(days)
        return [Model(time=ts(9), avg_hr=72, avg_rhr=71, max_hr=120, min_hr=55)]

    async def get_latest_data(client, uid):
        return Model(
            updated_time=ts(9),
            sleep=None,
            steps=Model(time=ts(9), steps=2100, distance=1500, calories=120, goal=8000),
            heart_rate=Model(bpm=71, time=ts(9)),
            spo2=Model(spo2=96, time=ts(9)),
            weight=None,
            blood_pressure=None,
        )

    data.get_sleep = get_sleep
    data.get_steps = get_steps
    data.get_heart_rate = get_heart_rate
    data.get_latest_data = get_latest_data

    client_mod = types.ModuleType("mi_fitness.client")
    client_mod.data = data

    relatives = types.ModuleType("mi_fitness.client.relatives")

    async def get_relatives(client):
        return [Model(relative_uid=999, latest_data_time=ts(9), relative_note="自己")]

    relatives.get_relatives = get_relatives

    exceptions = types.ModuleType("mi_fitness.exceptions")

    class DataNotSharedError(Exception):
        pass

    class TokenExpiredError(Exception):
        pass

    exceptions.DataNotSharedError = DataNotSharedError
    exceptions.TokenExpiredError = TokenExpiredError

    class FakeClient:
        @classmethod
        def from_token(cls, path):
            return cls()

    root = types.ModuleType("mi_fitness")
    root.MiHealthClient = FakeClient
    root.AuthError = type("AuthError", (Exception,), {})
    root.TokenExpiredError = TokenExpiredError

    monkeypatch.setitem(sys.modules, "mi_fitness", root)
    monkeypatch.setitem(sys.modules, "mi_fitness.client", client_mod)
    monkeypatch.setitem(sys.modules, "mi_fitness.client.data", data)
    monkeypatch.setitem(sys.modules, "mi_fitness.client.relatives", relatives)
    monkeypatch.setitem(sys.modules, "mi_fitness.exceptions", exceptions)


async def test_sync_normalizes_three_sources(tmp_path, monkeypatch):
    install_fake_sdk(monkeypatch)
    token = tmp_path / "token.json"
    token.write_text("{}", encoding="utf-8")
    config = Config(
        health=HealthConfig(enabled=True, token_file=str(token), db_file="h.db", relative_uid=999)
    )
    store = HealthStore(tmp_path / "h.db")
    sync = HealthSync(config, store)
    sync._vendor_ready = True  # 跳过源码注入

    result = await sync.sync_once()
    assert result.ok and result.uid == 999
    assert store.meta("backfilled") == "1"
    assert store.meta("uid") == "999"
    assert store.meta("needs_relogin") == "0"

    sleep = store.samples("sleep")[0]
    assert sleep["total"] == 350 and sleep["bedtime"] == ts(1, 12)
    steps_latest = store.latest("steps")
    assert steps_latest is not None and steps_latest[1]["steps"] == 2100
    heart_latest = store.latest("heart_rate")
    assert heart_latest is not None and heart_latest[1]["bpm"] == 71
    assert heart_latest[1]["avg_rhr"] == 71  # 从聚合样本补进 latest

    from silhouette.health.perception import Perception

    text = Perception(store, config.health).text(datetime(2026, 11, 21, 9, 30, tzinfo=TZ_CN))
    assert "睡了 5h50m（偏少）" in text
    assert "步数 2100（明显偏少）" in text
    store.close()


async def test_missing_token_marks_relogin(tmp_path):
    config = Config(
        health=HealthConfig(enabled=True, token_file=str(tmp_path / "nope.json"), db_file="h.db")
    )
    store = HealthStore(tmp_path / "h.db")
    sync = HealthSync(config, store)
    sync._vendor_ready = True
    from silhouette.health.sync import HealthAuthError

    try:
        await sync.sync_once()
    except HealthAuthError as exc:
        assert "token" in str(exc).lower()
    else:  # pragma: no cover
        raise AssertionError("应该抛 HealthAuthError")
    assert store.meta("needs_relogin") == "1"
    store.close()


async def test_days_override_and_full_rebackfill(tmp_path, monkeypatch):
    seen: list[int] = []
    install_fake_sdk(monkeypatch, seen)
    token = tmp_path / "token.json"
    token.write_text("{}", encoding="utf-8")
    config = Config(
        health=HealthConfig(enabled=True, token_file=str(token), db_file="h.db", relative_uid=999)
    )
    store = HealthStore(tmp_path / "h.db")
    sync = HealthSync(config, store)
    sync._vendor_ready = True

    # 手动指定窗口：所有聚合接口都要按 7 天拉
    result = await sync.sync_once(days=7)
    assert result.days == 7
    assert seen and all(days == 7 for days in seen)
    assert store.meta("last_sync_days") == "7"
    assert result.per_key["sleep"] == 1 and result.per_key["steps"] == 1
    assert result.upstream_at == ts(9)  # 来自亲友列表的 latest_data_time

    # --full：忽略 backfilled 标记，按 backfillDays 重新回补
    seen.clear()
    result = await sync.sync_once(full=True)
    assert result.days == config.health.backfill_days
    assert seen and all(days == config.health.backfill_days for days in seen)

    # 之后再普通同步，回到 syncDays
    seen.clear()
    result = await sync.sync_once()
    assert result.days == config.health.sync_days
    store.close()
