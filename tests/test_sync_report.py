from __future__ import annotations

from datetime import datetime

from silhouette.config.schema import HealthConfig
from silhouette.health.report import hints, read_state, rows
from silhouette.health.store import HealthStore
from silhouette.health.sync import SyncResult
from silhouette.utils import TZ_CN


def ts(hour: int, minute: int = 0, day: int = 21) -> int:
    return int(datetime(2026, 11, day, hour, minute, tzinfo=TZ_CN).timestamp())


def test_rows_keep_pull_and_upload_apart(tmp_path):
    store = HealthStore(tmp_path / "h.db")
    store.set_meta("last_sync_at", ts(15))
    store.set_meta("latest_data_time", ts(22, day=19))

    state = read_state(store, now_ts=ts(16))
    data = dict(rows(state))

    # 两个时间必须都能看到，且措辞不同——这是这篇报告存在的理由
    assert data["我们上次拉取"].startswith("11-21 15:00")
    assert data["手机上传"].startswith("11-19 22:00")
    assert "前" in data["手机上传"]
    store.close()


def test_rows_without_result_do_not_invent_window(tmp_path):
    store = HealthStore(tmp_path / "h.db")
    store.set_meta("last_sync_at", ts(15))

    data = dict(rows(read_state(store, now_ts=ts(16))))
    assert "本次窗口" not in data
    assert data["手机上传"].startswith("未知")
    store.close()


def test_hints_explain_zero_samples_and_narrow_window(tmp_path):
    store = HealthStore(tmp_path / "h.db")
    store.set_meta("latest_data_time", ts(22, day=19))  # 上游停在 1 天多以前

    result = SyncResult(ok=True, days=2, samples_written=0)
    state = read_state(store, now_ts=ts(16, day=21))
    tips = hints(state, result, HealthConfig(enabled=True))
    joined = " ".join(tips)

    assert "先让手机连上手环" in joined
    assert "拉不到新数据" in joined
    store.close()


def test_hints_point_at_days_flag_when_gap_exceeds_window(tmp_path):
    store = HealthStore(tmp_path / "h.db")
    store.set_meta("latest_data_time", ts(10, day=16))

    result = SyncResult(ok=True, days=2, samples_written=0)
    state = read_state(store, now_ts=ts(16, day=21))
    tips = hints(state, result, HealthConfig(enabled=True, backfill_days=14))
    joined = " ".join(tips)

    assert "--days 7" in joined
    assert "--full" in joined
    store.close()


def test_hints_flag_unshared_metrics(tmp_path):
    store = HealthStore(tmp_path / "h.db")
    store.set_meta("latest_data_time", ts(15))

    result = SyncResult(ok=True, days=2, samples_written=0, not_shared=["spo2", "weight"])
    state = read_state(store, now_ts=ts(16))
    joined = " ".join(hints(state, result, HealthConfig(enabled=True)))

    assert "spo2" in joined and "共享" in joined
    store.close()
