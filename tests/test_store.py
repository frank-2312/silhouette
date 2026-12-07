from __future__ import annotations

from silhouette.health.store import HealthStore


def test_samples_are_idempotent(tmp_path):
    store = HealthStore(tmp_path / "h.db")
    store.upsert_samples(1, "steps", [(100, {"steps": 10})])
    store.upsert_samples(1, "steps", [(100, {"steps": 20})])
    rows = store.samples("steps")
    assert len(rows) == 1
    assert rows[0]["steps"] == 20
    assert rows[0]["day"]
    store.close()


def test_fingerprint_changes_only_when_latest_changes(tmp_path):
    store = HealthStore(tmp_path / "h.db")
    store.upsert_latest(1, "steps", 100, {"steps": 10})
    first = store.fingerprint()
    store.upsert_latest(1, "steps", 100, {"steps": 99})
    assert store.fingerprint() == first  # 时间戳没变，指纹不变
    store.upsert_latest(1, "steps", 200, {"steps": 99})
    assert store.fingerprint() != first
    store.close()


def test_event_dedupes_on_kind_and_data_at(tmp_path):
    store = HealthStore(tmp_path / "h.db")
    assert store.enqueue_event(1, "woke_up", "high", 1000, 900, {}) is True
    assert store.enqueue_event(1, "woke_up", "high", 1000, 900, {}) is False
    pending = store.pending_events()
    assert len(pending) == 1 and pending[0].high
    store.mark_consumed(pending[0].id)
    assert store.pending_events() == []
    store.close()


def test_meta_roundtrip(tmp_path):
    store = HealthStore(tmp_path / "h.db")
    store.set_meta("needs_relogin", "1")
    assert store.meta("needs_relogin") == "1"
    assert store.meta("missing", "x") == "x"
    store.close()
