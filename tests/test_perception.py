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


# --------------------------------------------------------------------------- #
# 屏幕时间（手机每小时上传的当天累计）
# --------------------------------------------------------------------------- #

MIN = 60_000


def _screen_row(day: str, total_min: int, *, received_at: int, apps=None, **extra):
    payload = {
        "day": day,
        "total_ms": total_min * MIN,
        "unlocks": extra.pop("unlocks", 0),
        "apps": apps
        or [{"pkg": "com.tencent.mm", "label": "微信", "ms": total_min * MIN, "launches": 3}],
        "received_at": received_at,
    }
    payload.update(extra)
    return payload


def test_screen_time_without_wearable_still_renders(tmp_path):
    """只有屏幕时间、还没有手环数据时，感知层也不能是空串。"""
    store = make_store(tmp_path)
    store.upsert_samples(0, "screen_time", [(ts(0, day=21), _screen_row("2026-11-21", 42, received_at=ts(14, day=21)))])
    text = Perception(store, HealthConfig()).text(datetime(2026, 11, 21, 14, 30, tzinfo=TZ_CN))
    assert "【屏幕】今天到 14:00 已用 42m" in text
    store.close()


def test_screen_time_today_and_yesterday_with_baseline(tmp_path):
    store = make_store(tmp_path)
    rows = []
    # 11-08 .. 11-19 基线：每天 3h30m
    for day in range(8, 20):
        rows.append(
            (
                ts(0, day=day),
                _screen_row(
                    f"2026-11-{day:02d}",
                    210,
                    received_at=ts(23, day=day),
                    apps=[{"pkg": "com.tencent.mm", "label": "微信", "ms": 210 * MIN}],
                ),
            )
        )
    # 昨天 5h，最多 B站 3h20m、微信 1h40m，最晚到 23:40
    rows.append(
        (
            ts(0, day=20),
            _screen_row(
                "2026-11-20",
                300,
                received_at=ts(23, day=20),
                unlocks=55,
                last_use_at=ts(23, 40, day=20) * 1000,
                apps=[
                    {"pkg": "tv.danmaku.bili", "label": "哔哩哔哩", "ms": 200 * MIN},
                    {"pkg": "com.tencent.mm", "label": "微信", "ms": 100 * MIN},
                ],
            ),
        )
    )
    # 今天到 14:00：1h，凌晨 01:12 就在用
    rows.append(
        (
            ts(0, day=21),
            _screen_row(
                "2026-11-21",
                60,
                received_at=ts(14, day=21),
                unlocks=12,
                first_use_at=ts(1, 12, day=21) * 1000,
                apps=[
                    {"pkg": "tv.danmaku.bili", "label": "哔哩哔哩", "ms": 50 * MIN},
                    {"pkg": "com.tencent.mm", "label": "微信", "ms": 10 * MIN},
                ],
            ),
        )
    )
    store.upsert_samples(0, "screen_time", rows)

    text = Perception(store, HealthConfig()).text(datetime(2026, 11, 21, 14, 30, tzinfo=TZ_CN))
    assert "【屏幕】今天到 14:00 已用 1h00m" in text
    assert "解锁 12 次" in text and "凌晨 01:12 就在用" in text
    assert "最多：哔哩哔哩 50m、微信 10m" in text

    assert "【昨天屏幕】5h00m" in text
    assert "近两周中位 3h30m" in text and "偏多" in text
    assert "最多：哔哩哔哩 3h20m、微信 1h40m" in text
    assert "最晚到 23:40" in text
    assert "解锁 55 次" in text
    store.close()


def test_screen_time_yesterday_without_baseline_or_label(tmp_path):
    store = make_store(tmp_path)
    store.upsert_samples(
        0,
        "screen_time",
        [
            (
                ts(0, day=20),
                _screen_row(
                    "2026-11-20",
                    95,
                    received_at=ts(22, day=20),
                    apps=[
                        {"pkg": "com.example.notes", "label": "", "ms": 95 * MIN},
                        {"pkg": "com.a.tiny", "label": "小", "ms": 20_000},
                    ],
                ),
            )
        ],
    )
    text = Perception(store, HealthConfig()).text(datetime(2026, 11, 21, 14, 0, tzinfo=TZ_CN))
    assert "【昨天屏幕】1h35m，最多：notes 1h35m" in text
    assert "中位" not in text
    assert "最晚到" not in text  # 22 点不算深夜
    assert "小" not in text  # 不到 1 分钟的 app 不列
    store.close()


def test_screen_time_today_flags_stale_snapshot(tmp_path):
    store = make_store(tmp_path)
    store.upsert_samples(
        0,
        "screen_time",
        [(ts(0, day=21), _screen_row("2026-11-21", 30, received_at=ts(8, day=21)))],
    )
    # 早上 9 点：4–10 点本来就不上传，不该报警
    morning = Perception(store, HealthConfig()).text(datetime(2026, 11, 21, 9, 0, tzinfo=TZ_CN))
    assert "数据是旧的" not in morning
    # 下午 1 点：停在那 8 点的快照，超过 3 小时，要说清
    afternoon = Perception(store, HealthConfig()).text(datetime(2026, 11, 21, 13, 0, tzinfo=TZ_CN))
    assert "今天到 08:00" in afternoon and "数据是旧的" in afternoon
    store.close()
