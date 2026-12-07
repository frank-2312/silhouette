from __future__ import annotations

from datetime import datetime

from silhouette.config.schema import HealthConfig
from silhouette.health.perception import Perception
from silhouette.health.store import HealthStore
from silhouette.utils import TZ_CN


def ts(hour: int, minute: int = 0, day: int = 21) -> int:
    return int(datetime(2026, 11, day, hour, minute, tzinfo=TZ_CN).timestamp())


def make_store(tmp_path) -> HealthStore:
    return HealthStore(tmp_path / "health.db")


def test_empty_store_gives_empty_string(tmp_path):
    store = make_store(tmp_path)
    assert Perception(store, HealthConfig()).text(datetime(2026, 11, 21, 9, tzinfo=TZ_CN)) == ""
    store.close()


def test_perception_turns_numbers_into_judgements(tmp_path):
    store = make_store(tmp_path)
    store.upsert_latest(1, "sleep", ts(7), {"total": 350, "score": 61, "deep": 48, "bedtime": ts(1, 12)})
    store.upsert_latest(1, "steps", ts(9), {"steps": 2100, "goal": 8000, "distance": 1500})
    store.upsert_latest(1, "heart_rate", ts(9), {"bpm": 71, "avg_rhr": 71})
    store.upsert_latest(1, "spo2", ts(9), {"avg": 96, "min": 91})

    # 近两周静息心率基线 63
    for day in range(7, 21):
        store.upsert_samples(1, "heart_rate", [(ts(8, day=day), {"avg_rhr": 63, "time": ts(8, day=day)})])

    text = Perception(store, HealthConfig()).text(datetime(2026, 11, 21, 9, 12, tzinfo=TZ_CN))
    assert "睡了 5h50m（偏少）" in text
    assert "步数 2100（明显偏少）" in text
    assert "近两周基线 63" in text and "明显偏高" in text
    assert "血氧" in text
    assert "【昨夜】" in text
    store.close()


def test_stale_data_is_called_out(tmp_path):
    store = make_store(tmp_path)
    store.upsert_latest(1, "steps", ts(6), {"steps": 900, "goal": 8000})
    text = Perception(store, HealthConfig(stale_hours=2)).text(
        datetime(2026, 11, 21, 9, tzinfo=TZ_CN)
    )
    assert "没新数据" in text
    store.close()


def test_week_trend_compares_two_windows(tmp_path):
    store = make_store(tmp_path)
    rows = []
    for day in range(8, 21):
        rows.append((ts(7, day=day), {"total": 420 if day < 15 else 360, "time": ts(7, day=day)}))
    store.upsert_samples(1, "sleep", rows)
    text = Perception(store, HealthConfig()).text(datetime(2026, 11, 21, 12, tzinfo=TZ_CN))
    assert "【近一周】" in text
    assert "少" in text
    store.close()


def test_upstream_sync_time_wins_over_day_bucket(tmp_path):
    """按天聚合的 ts 是 00:00，不能拿它判断数据新鲜度。"""
    store = make_store(tmp_path)
    store.upsert_latest(1, "steps", ts(0, day=21), {"steps": 900, "goal": 8000})
    store.set_meta("latest_data_time", str(ts(9, 40, day=21)))  # 上游 9:40 才同步
    text = Perception(store, HealthConfig(stale_hours=2)).text(
        datetime(2026, 11, 21, 10, 0, tzinfo=TZ_CN)
    )
    assert "没新数据" not in text
    store.close()
