from __future__ import annotations

import asyncio
from datetime import datetime

from silhouette.config.schema import Config
from silhouette.health.doctor import (
    DoctorReportService,
    build_report_facts,
    render_facts,
)
from silhouette.health.service import HealthService
from silhouette.health.store import HealthStore
from silhouette.runtime import build_runtime
from silhouette.utils import TZ_CN
from tests.conftest import FakeProvider


def ts(day: int, hour: int = 0, minute: int = 0, month: int = 12) -> int:
    return int(datetime(2026, month, day, hour, minute, tzinfo=TZ_CN).timestamp())


def seed_store(store: HealthStore) -> None:
    # 昨晚睡眠偏少，前 6 天基线约 7h
    store.upsert_samples(
        1,
        "sleep",
        [
            (ts(21, 0), {"time": ts(21, 0), "total": 380, "score": 68, "deep": 40, "bedtime": ts(21, 1)}),
        ],
    )
    store.upsert_samples(
        1,
        "sleep",
        [
            (ts(day, 0), {"time": ts(day, 0), "total": 420, "deep": 90, "bedtime": ts(day, 1)})
            for day in range(15, 21)
        ],
    )
    # 昨日步数 2000（目标 8000），前 6 天步数 7000
    store.upsert_samples(
        1,
        "steps",
        [(ts(20, 23), {"time": ts(20, 23), "steps": 2000, "goal": 8000, "distance": 1500})],
    )
    store.upsert_samples(
        1,
        "steps",
        [
            (ts(day, 23), {"time": ts(day, 23), "steps": 7000, "goal": 8000, "distance": 5000})
            for day in range(14, 20)
        ],
    )
    store.upsert_samples(
        1,
        "valid_stand",
        [(ts(20, 23), {"time": ts(20, 23), "count": 8})],
    )
    store.upsert_samples(
        1,
        "intensity",
        [(ts(20, 23), {"time": ts(20, 23), "duration": 18})],
    )
    # 静息心率 68，基线 60，升高 8
    store.upsert_samples(
        1,
        "heart_rate",
        [
            (ts(day, 8), {"time": ts(day, 8), "avg_rhr": 60, "avg_hr": 72, "max_hr": 110, "min_hr": 55})
            for day in range(15, 21)
        ],
    )
    store.upsert_samples(
        1,
        "heart_rate",
        [
            (ts(21, 7), {"time": ts(21, 7), "avg_rhr": 68, "avg_hr": 78, "max_hr": 122, "min_hr": 56}),
        ],
    )
    store.upsert_samples(
        1,
        "spo2",
        [(ts(20, 23), {"time": ts(20, 23), "avg": 96, "min": 93, "max": 99})],
    )
    store.set_meta("latest_data_time", str(ts(21, 7, 50)))
    store.set_meta("last_sync_at", str(ts(21, 8, 5)))


def test_facts_compute_baselines_and_flags(tmp_path):
    store = HealthStore(tmp_path / "health.db")
    seed_store(store)
    now = datetime(2026, 12, 21, 8, 30, tzinfo=TZ_CN)
    facts = build_report_facts(store, now, lookback_days=7, stale_hours=2.0)

    assert facts["has_data"] is True
    sleep = facts["sleep"]
    assert sleep["total"] == 380
    assert sleep["baseline"] == 420
    assert sleep["delta"] == -40
    assert sleep["verdict"] == "略少于建议的 7 小时"

    activity = facts["activity"]
    assert activity["day"] == "2026-12-20"
    assert activity["steps"] == 2000
    assert activity["goal"] == 8000
    assert activity["verdict"] == "明显不足"
    assert activity["stand_hours"] == 8
    assert activity["intensity_minutes"] == 18

    heart = facts["heart"]
    assert heart["rhr"] == 68
    assert heart["rhr_baseline"] == 60
    assert heart["rhr_delta"] == 8.0
    assert "升高" in heart["verdict"]

    assert facts["spo2"]["avg"] == 96 and facts["spo2"]["min"] == 93
    assert any("活动量偏少" in flag for flag in facts["flags"])
    assert any("静息心率较近" in flag and "8" in flag for flag in facts["flags"])
    assert any("血氧最低 93%" in flag for flag in facts["flags"])
    assert any("体重" in item for item in facts["missing"])

    rendered = render_facts(facts)
    assert "昨夜睡眠：总睡眠 6 小时 20 分钟" in rendered
    assert "昨日（完整一天）" in rendered
    assert "静息心率 68 次/分" in rendered
    assert "代码初筛" in rendered
    store.close()


def test_missing_data_is_explicit_not_fabricated(tmp_path):
    store = HealthStore(tmp_path / "health.db")
    # 只有一条很久以前的睡眠记录：不应被拿来冒充昨晚
    store.upsert_samples(
        1,
        "sleep",
        [(ts(1, 0), {"time": ts(1, 0), "total": 420, "deep": 90})],
    )
    now = datetime(2026, 12, 21, 8, 30, tzinfo=TZ_CN)
    facts = build_report_facts(store, now)
    assert facts["sleep"] is None
    assert facts["has_data"] is False
    assert "昨夜睡眠" in facts["missing"]
    rendered = render_facts(facts)
    assert "昨夜睡眠：无数据" in rendered
    assert "420" not in rendered
    store.close()


async def test_doctor_service_uses_facts_prompt(tmp_path):
    store = HealthStore(tmp_path / "health.db")
    seed_store(store)
    config = Config.model_validate(
        {
            "agents": {"defaults": {"workspace": str(tmp_path / "ws"), "model": "fake"}},
            "health": {"enabled": True},
        }
    )
    provider = FakeProvider(
        ["【总体评估】整体尚可，但睡眠和活动量都偏少。\n【建议】1. 今晚早睡。"]
    )
    service = DoctorReportService(config, store, provider)
    now = datetime(2026, 12, 21, 8, 30, tzinfo=TZ_CN)
    text = await service.generate(now)
    assert "总体评估" in text
    assert len(provider.calls) == 1
    call = provider.calls[0]
    assert call[0]["role"] == "system" and "全科医生" in call[0]["content"]
    user_prompt = call[1]["content"]
    assert "手环数据最后上传" in user_prompt
    assert "代码初筛" in user_prompt
    assert "昨日（完整一天）" in user_prompt
    store.close()


async def test_doctor_service_skips_empty_store_without_calling_model(tmp_path):
    store = HealthStore(tmp_path / "health.db")
    config = Config.model_validate(
        {
            "agents": {"defaults": {"workspace": str(tmp_path / "ws"), "model": "fake"}},
            "health": {"enabled": True},
        }
    )
    provider = FakeProvider(["不应该被调用"])
    text = await DoctorReportService(config, store, provider).generate(
        datetime(2026, 12, 21, 8, 30, tzinfo=TZ_CN)
    )
    assert text == ""
    assert provider.calls == []
    store.close()


class StubDoctor:
    def __init__(self) -> None:
        self.calls = 0

    async def generate(self, moment=None) -> str:
        self.calls += 1
        return "医生报告正文"


async def test_health_service_sends_report_once_after_configured_time(tmp_path):
    config = Config.model_validate(
        {
            "agents": {"defaults": {"workspace": str(tmp_path / "ws")}},
            "health": {"enabled": True, "report": {"enabled": True, "time": "08:30"}},
        }
    )
    store = HealthStore(tmp_path / "health.db")
    doctor = StubDoctor()
    delivered: list[tuple[str, str]] = []

    async def on_report(text: str, day: str) -> bool:
        delivered.append((text, day))
        return True

    service = HealthService(
        config, store, sync=object(), doctor=doctor, on_report=on_report
    )
    before = datetime(2026, 12, 21, 8, 29, tzinfo=TZ_CN)
    assert await service.maybe_report(before) is False
    assert doctor.calls == 0 and delivered == []

    due = datetime(2026, 12, 21, 8, 30, tzinfo=TZ_CN)
    assert await service.maybe_report(due) is True
    assert doctor.calls == 1
    assert delivered == [("医生报告正文", "2026-12-21")]
    assert store.meta("doctor_report_day") == "2026-12-21"

    # 同一天再 tick 不重发
    later = datetime(2026, 12, 21, 9, 0, tzinfo=TZ_CN)
    assert await service.maybe_report(later) is False
    assert doctor.calls == 1

    # 第二天同一时间再发
    next_day = datetime(2026, 12, 22, 8, 30, tzinfo=TZ_CN)
    assert await service.maybe_report(next_day) is True
    assert doctor.calls == 2
    store.close()


async def test_runtime_doctor_report_publishes_and_saves(tmp_path):
    config = Config.model_validate(
        {
            "agents": {"defaults": {"workspace": str(tmp_path / "ws"), "model": "fake"}},
            "channels": {"onebot": {"enabled": False}},
            "health": {"enabled": True, "report": {"enabled": True, "time": "08:30"}},
            "proactive": {"enabled": False},
        }
    )
    provider = FakeProvider(["【总体评估】医生报告内容"])
    runtime = build_runtime(config, provider=provider)
    try:
        # 造一个可投递的会话并写入手环数据
        session = runtime.sessions.get_or_create("onebot:private:1")
        session.add_message("user", "在吗")
        runtime.sessions.save(session)
        sleep_ts = int(datetime(2026, 12, 21, 0, tzinfo=TZ_CN).timestamp())
        runtime.health_store.upsert_samples(
            1,
            "sleep",
            [(sleep_ts, {"time": sleep_ts, "total": 430, "deep": 90, "bedtime": sleep_ts - 3600})],
        )
        runtime.health_store.set_meta("latest_data_time", str(sleep_ts + 7 * 3600 + 30 * 60))
        moment = datetime(2026, 12, 21, 8, 30, tzinfo=TZ_CN)
        assert runtime.health is not None
        assert await runtime.health.maybe_report(moment) is True
        outbound = await asyncio.wait_for(runtime.bus.consume_outbound(), timeout=2.0)
        assert outbound.channel == "onebot" and outbound.chat_id == "private:1"
        assert outbound.content == "【总体评估】医生报告内容"
        assert outbound.parts == [outbound.content]
        assert outbound.metadata["_doctor_report"] is True
        assert outbound.metadata["date"] == "2026-12-21"
        saved = runtime.workspace / "reports" / "2026-12-21.md"
        assert saved.exists() and "医生报告内容" in saved.read_text(encoding="utf-8")
    finally:
        await runtime.shutdown()
