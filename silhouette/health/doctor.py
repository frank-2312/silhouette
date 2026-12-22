"""每日医生报告：代码算事实，模型写成医生口吻。

和陪伴人格分开走：独立的 system prompt、独立 session 语义（不写进聊天 session）、
不经过陪伴人格的禁句校验（那边禁健康建议，这里是医生报告）。

仍然守项目的老规矩：**数字和初筛交给代码**。模型拿到的不是原始表，而是已经
算好的日/周基线、缺失项和需要留意的信号；它只负责组织成一份像医生写的报告。
"""

from __future__ import annotations

import statistics
from datetime import datetime, timedelta
from typing import Any

from loguru import logger

from silhouette.config.schema import Config
from silhouette.health.store import HealthStore
from silhouette.providers.base import LLMProvider
from silhouette.utils import TZ_CN, fmt_clock, now_cn

DEFAULT_GOAL = 8000
_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

DOCTOR_SYSTEM_PROMPT = """你是一名有循证医学背景的全科医生，擅长解读消费级智能手环的数据。\
根据下面提供的「手环数据事实」，写一份每日健康报告，直接发给用户本人。

要求：
1. 只使用给出的数据与代码初筛结论，不编造任何数字、症状或病史。数据缺失或过期就明确写「这项没有近期数据」，不要猜。
2. 用中文、适合 QQ 纯文本阅读，不用 Markdown 表格、代码块或星号。结构固定：
【总体评估】1~2 句
【睡眠】昨晚睡眠时长、深睡/评分（有则写）、与近 7 天基线比较；无数据就说明
【活动】昨日（或今日截至目前）步数、目标完成度、其他活动指标；无数据就说明
【心率与血氧】静息心率与基线比较、血氧情况；无数据就说明
【建议】2~4 条编号建议，具体、可执行、与今天的数据对应
【数据说明】本次数据时间、缺失项和简短免责声明（手环数据用于健康管理参考，不能替代医学诊断）
3. 语气专业、克制、有同理心：正常指标简短确认，异常指标说清可能原因和下一步，不吓唬人也不敷衍。
4. 不诊断疾病、不开药、不写剂量或处方。若出现需要警惕的信号（如静息心率≥100或≤40次/分、血氧<90%、持续严重睡眠不足、血压明显偏高等），明确建议复测或及时就医。
5. 手环的睡眠分期、单次血氧、运动心率都是消费级读数，受佩戴和算法影响，要适度提醒不能凭单次异常下结论。
6. 全文控制在 350~550 字，不写客套话。"""


def _to_int(value: Any) -> int:
    try:
        return int(float(value or 0))
    except (TypeError, ValueError):
        return 0


def _to_float(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _median(values: list[float]) -> float | None:
    clean = [float(value) for value in values if value]
    return statistics.median(clean) if clean else None


def _fmt_duration(minutes: float | int | None) -> str:
    total = int(round(float(minutes or 0)))
    if total <= 0:
        return "0 分钟"
    hours, mins = divmod(total, 60)
    if hours and mins:
        return f"{hours} 小时 {mins} 分钟"
    if hours:
        return f"{hours} 小时"
    return f"{mins} 分钟"


def _samples_by_day(
    store: HealthStore, key: str, start_day: str, limit: int = 200
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    rows = store.samples(key, since_day=start_day, limit=limit)
    by_day: dict[str, dict[str, Any]] = {}
    for row in rows:
        day = str(row.get("day") or "")
        if day and day not in by_day:
            by_day[day] = row
    return by_day, rows


def _fresh_payload(
    store: HealthStore,
    key: str,
    rows: list[dict[str, Any]],
    now_ts: int,
    max_age_seconds: int,
) -> tuple[int, dict[str, Any]] | None:
    """samples 与 latest 里挑一条仍然新鲜的记录。"""
    best: tuple[int, dict[str, Any]] | None = None
    if rows:
        row = rows[0]
        ts = _to_int(row.get("time"))
        if ts and now_ts - ts <= max_age_seconds:
            best = (ts, row)
    latest = store.latest(key)
    if latest:
        ts, payload = latest
        if ts and now_ts - ts <= max_age_seconds and (best is None or ts >= best[0]):
            best = (ts, dict(payload))
    return best


def build_report_facts(
    store: HealthStore,
    now: datetime,
    *,
    lookback_days: int = 7,
    stale_hours: float = 2.0,
) -> dict[str, Any]:
    """把手环库汇总成一份确定性的「事实 + 初筛」，供模型写报告。"""
    moment = now.astimezone(TZ_CN)
    now_ts = int(moment.timestamp())
    lookback = max(1, int(lookback_days))
    today = moment.date().isoformat()
    yesterday = (moment.date() - timedelta(days=1)).isoformat()
    start_day = (moment.date() - timedelta(days=lookback)).isoformat()
    month_start = (moment.date() - timedelta(days=30)).isoformat()
    missing: list[str] = []
    flags: list[str] = []

    # ------------------------------------------------------------------ 睡眠
    sleep_by_day, _ = _samples_by_day(store, "sleep", start_day)
    sleep: dict[str, Any] | None = None
    raw_sleep = sleep_by_day.get(today)
    if not raw_sleep or _to_int(raw_sleep.get("total")) <= 0:
        missing.append("昨夜睡眠")
    else:
        total = _to_int(raw_sleep.get("total"))
        deep = _to_int(raw_sleep.get("deep"))
        rem = _to_int(raw_sleep.get("rem"))
        base_values = [
            _to_int(item.get("total"))
            for day, item in sleep_by_day.items()
            if day != today and _to_int(item.get("total")) > 0
        ]
        baseline = _median(base_values)
        if total < 300:
            verdict = "明显不足"
        elif total < 360:
            verdict = "偏少"
        elif total < 420:
            verdict = "略少于建议的 7 小时"
        elif total <= 540:
            verdict = "基本充足"
        else:
            verdict = "偏长"
        delta = round(total - baseline) if baseline else None
        deep_ratio = round(deep / total, 3) if deep > 0 and total > 0 else None
        sleep = {
            "day": today,
            "total": total,
            "verdict": verdict,
            "score": _to_int(raw_sleep.get("score")) or None,
            "deep": deep or None,
            "light": _to_int(raw_sleep.get("light")) or None,
            "rem": rem or None,
            "awake": _to_int(raw_sleep.get("awake")) or None,
            "avg_hr": _to_int(raw_sleep.get("avg_hr")) or None,
            "bedtime": fmt_clock(raw_sleep.get("bedtime")) if raw_sleep.get("bedtime") else "",
            "baseline": round(baseline) if baseline else None,
            "baseline_days": len(base_values),
            "delta": delta,
            "deep_ratio": deep_ratio,
        }
        if total < 240:
            flags.append(
                f"睡眠严重不足（{_fmt_duration(total)}，明显低于成人每晚 7~9 小时的建议）"
            )
        elif total < 360:
            flags.append(f"睡眠不足（{_fmt_duration(total)}，低于 7 小时）")
        if baseline and delta is not None and delta <= -45:
            flags.append(
                f"昨晚睡眠比近 {lookback} 天基线少 {abs(delta)} 分钟"
                f"（{_fmt_duration(total)} vs {_fmt_duration(baseline)}）"
            )
        if deep_ratio is not None and deep_ratio < 0.10 and total >= 300:
            flags.append(
                f"深睡占比约 {deep_ratio * 100:.0f}%，偏低（手环睡眠分期仅供趋势参考）"
            )

    # ------------------------------------------------------------------ 活动
    steps_by_day, _ = _samples_by_day(store, "steps", start_day)
    stand_by_day, _ = _samples_by_day(store, "valid_stand", start_day)
    intensity_by_day, _ = _samples_by_day(store, "intensity", start_day)
    target_day = yesterday if moment.hour < 12 else today
    target_name = "昨日（完整一天）" if target_day == yesterday else "今日截至目前"
    raw_steps = steps_by_day.get(target_day)
    activity: dict[str, Any] | None = None
    if raw_steps is None:
        earlier = sorted(day for day in steps_by_day if day < target_day)
        if earlier:
            activity_day = earlier[-1]
            raw_steps = steps_by_day[activity_day]
            activity_label = f"最近一次记录（{activity_day}）"
            missing.append(f"{target_day} 步数（以 {activity_day} 的记录代替，可能不是同一天）")
        else:
            activity_day = ""
            activity_label = target_name
            missing.append(f"{'昨日' if target_day == yesterday else '今日'}步数")
    else:
        activity_day = target_day
        activity_label = target_name

    if raw_steps is not None:
        steps = _to_int(raw_steps.get("steps"))
        goal = _to_int(raw_steps.get("goal")) or DEFAULT_GOAL
        distance = _to_int(raw_steps.get("distance"))
        ratio = steps / goal if goal else 0.0
        if ratio < 0.3:
            verdict = "明显不足"
        elif ratio < 0.6:
            verdict = "偏少"
        elif ratio < 1.0:
            verdict = "接近目标但未达标"
        else:
            verdict = "已达标"
        base_steps = _median(
            [
                _to_int(item.get("steps"))
                for day, item in steps_by_day.items()
                if day != activity_day
            ]
        )
        stand_row = stand_by_day.get(activity_day) or {}
        intensity_row = intensity_by_day.get(activity_day) or {}
        activity = {
            "day": activity_day,
            "label": activity_label,
            "steps": steps,
            "goal": goal,
            "ratio": round(ratio, 2),
            "verdict": verdict,
            "distance_m": distance,
            "stand_hours": _to_int(stand_row.get("count")) or None,
            "intensity_minutes": _to_int(intensity_row.get("duration")) or None,
            "baseline": round(base_steps) if base_steps else None,
            "baseline_days": len(steps_by_day) - (1 if activity_day in steps_by_day else 0),
        }
        if ratio < 0.6:
            flags.append(f"活动量偏少（{steps} 步，目标 {goal} 步）")
        if base_steps and steps < base_steps * 0.6:
            flags.append(
                f"活动量明显低于近 {lookback} 天基线（中位数约 {round(base_steps)} 步）"
            )

    # ------------------------------------------------------------------ 心率
    hr_by_day, hr_rows = _samples_by_day(store, "heart_rate", start_day)
    heart: dict[str, Any] | None = None
    max_hr_age = max(lookback, 2) * 86400
    hr_fresh = _fresh_payload(store, "heart_rate", hr_rows, now_ts, max_hr_age)
    if hr_fresh is None:
        missing.append("近期心率")
    else:
        hr_ts, hr_payload = hr_fresh
        newest_row = hr_rows[0] if hr_rows else {}
        for field in ("avg_rhr", "avg_hr", "max_hr", "min_hr", "bpm"):
            if not hr_payload.get(field) and newest_row.get(field):
                hr_payload[field] = newest_row[field]
        rhr = _to_int(hr_payload.get("avg_rhr"))
        avg_hr = _to_int(hr_payload.get("avg_hr"))
        max_hr = _to_int(hr_payload.get("max_hr"))
        min_hr = _to_int(hr_payload.get("min_hr"))
        bpm = _to_int(hr_payload.get("bpm"))
        latest_day = str(newest_row.get("day") or "")
        rhr_baseline = None
        delta = None
        verdict = ""
        if rhr:
            base_vals = [
                _to_int(row.get("avg_rhr"))
                for row in hr_rows
                if _to_int(row.get("avg_rhr")) > 0 and str(row.get("day") or "") != latest_day
            ]
            if not base_vals:
                base_vals = [
                    _to_int(row.get("avg_rhr"))
                    for row in hr_rows
                    if _to_int(row.get("avg_rhr")) > 0
                ]
            rhr_baseline = _median(base_vals)
            if rhr_baseline:
                delta = round(rhr - rhr_baseline, 1)
            if rhr >= 100:
                verdict = "明显偏快（≥100 次/分）"
                flags.append(
                    f"静息心率 {rhr} 次/分，达到警戒值（≥100）；安静状态下复测仍高，"
                    "或伴心悸、胸闷、气短，建议尽快就医"
                )
            elif rhr <= 40:
                verdict = "明显偏慢（≤40 次/分）"
                flags.append(
                    f"静息心率 {rhr} 次/分，明显偏慢；若伴头晕、乏力、黑矇建议就医"
                )
            elif rhr_baseline and delta is not None and delta >= 8:
                verdict = "较基线明显升高"
                flags.append(
                    f"静息心率较近 {lookback} 天基线升高 {delta:g} 次/分"
                    f"（{rhr} vs {round(rhr_baseline)}），可能与睡眠不足、饮酒、压力、"
                    "感染或恢复不足有关，建议复测并观察"
                )
            elif rhr_baseline and delta is not None and delta >= 4:
                verdict = "较基线轻度升高"
                flags.append(
                    f"静息心率较近 {lookback} 天基线轻度升高 {delta:g} 次/分"
                    f"（{rhr} vs {round(rhr_baseline)}），建议结合睡眠和疲劳情况观察"
                )
            elif rhr_baseline and delta is not None and delta <= -6:
                verdict = "较基线偏低"
            elif rhr_baseline:
                verdict = "较基线平稳"
            elif 60 <= rhr <= 100:
                verdict = "在成人常见范围（60~100 次/分）内"
            elif rhr < 60:
                verdict = "低于 60 次/分（若长期训练且无症状，通常无需处理）"
        heart = {
            "rhr": rhr or None,
            "rhr_baseline": round(rhr_baseline) if rhr_baseline else None,
            "rhr_delta": delta,
            "avg_hr": avg_hr or None,
            "max_hr": max_hr or None,
            "min_hr": min_hr or None,
            "bpm": bpm or None,
            "verdict": verdict,
            "time_label": fmt_clock(hr_ts, with_date=True),
            "day": newest_row.get("day") or "",
        }

    # ------------------------------------------------------------------ 血氧
    _, spo2_rows = _samples_by_day(store, "spo2", start_day)
    spo2: dict[str, Any] | None = None
    spo2_fresh = _fresh_payload(store, "spo2", spo2_rows, now_ts, max_hr_age)
    if spo2_fresh is None:
        missing.append("近期血氧")
    else:
        spo2_ts, spo2_payload = spo2_fresh
        avg_spo2 = _to_int(spo2_payload.get("avg") or spo2_payload.get("spo2"))
        if not avg_spo2:
            missing.append("近期血氧")
        else:
            min_spo2 = _to_int(spo2_payload.get("min")) or None
            max_spo2 = _to_int(spo2_payload.get("max")) or None
            spo2 = {
                "avg": avg_spo2,
                "min": min_spo2,
                "max": max_spo2,
                "time_label": fmt_clock(spo2_ts, with_date=True),
            }
            if avg_spo2 < 90 or (min_spo2 is not None and min_spo2 < 90):
                flags.append(
                    f"血氧饱和度偏低（平均 {avg_spo2}%"
                    + (f"，最低 {min_spo2}%" if min_spo2 else "")
                    + "，低于 90%）；先确认佩戴贴合后复测，若仍低或伴气促、胸闷、口唇发紫请及时就医"
                )
            elif avg_spo2 < 95:
                flags.append(f"平均血氧 {avg_spo2}% 偏低（正常一般 ≥95%），建议复测")
            elif min_spo2 is not None and min_spo2 < 94:
                flags.append(
                    f"血氧最低 {min_spo2}%，略偏低；单次读数受佩戴影响，建议连续观察"
                )

    # ------------------------------------------------------------------ 体重 / 血压
    _, weight_rows = _samples_by_day(store, "weight", month_start)
    _, bp_rows = _samples_by_day(store, "blood_pressure", month_start)
    month_age = 30 * 86400
    weight: dict[str, Any] | None = None
    weight_fresh = _fresh_payload(store, "weight", weight_rows, now_ts, month_age)
    if weight_fresh is not None:
        weight_ts, weight_payload = weight_fresh
        kg = round(_to_float(weight_payload.get("weight")), 1)
        bmi = round(_to_float(weight_payload.get("bmi")), 1)
        if kg > 0:
            weight = {
                "kg": kg,
                "bmi": bmi or None,
                "time_label": fmt_clock(weight_ts, with_date=True),
            }
            if bmi and bmi >= 28:
                flags.append(
                    f"BMI {bmi}，达到肥胖范围（中国标准 ≥28），建议体重管理并咨询医生"
                )
            elif bmi and bmi >= 24:
                flags.append(f"BMI {bmi}，属于超重范围（24~27.9）")
            elif bmi and bmi < 18.5:
                flags.append(f"BMI {bmi}，偏低")
    else:
        missing.append("体重（近 30 天无记录）")

    bp: dict[str, Any] | None = None
    bp_fresh = _fresh_payload(
        store, "blood_pressure", bp_rows, now_ts, month_age
    )
    if bp_fresh is not None:
        bp_ts, bp_payload = bp_fresh
        systolic = _to_int(bp_payload.get("systolic"))
        diastolic = _to_int(bp_payload.get("diastolic"))
        pulse = _to_int(bp_payload.get("pulse")) or None
        if systolic and diastolic:
            bp = {
                "systolic": systolic,
                "diastolic": diastolic,
                "pulse": pulse,
                "time_label": fmt_clock(bp_ts, with_date=True),
            }
            if systolic >= 160 or diastolic >= 100:
                flags.append(
                    f"血压 {systolic}/{diastolic} mmHg 明显偏高，建议尽快复测并就医评估"
                )
            elif systolic >= 140 or diastolic >= 90:
                flags.append(
                    f"血压 {systolic}/{diastolic} mmHg 偏高（≥140/90），"
                    "建议不同日复测，持续偏高请就医"
                )
            elif systolic >= 130 or diastolic >= 85:
                flags.append(
                    f"血压 {systolic}/{diastolic} mmHg 处于正常高值，建议定期复测"
                )
    else:
        missing.append("血压（近 30 天无记录）")

    # ------------------------------------------------------------------ 新鲜度
    upstream = _to_int(store.meta("latest_data_time", "0"))
    if not upstream:
        upstream = max((ts for ts, _ in store.all_latest().values()), default=0)
    last_sync = _to_int(store.meta("last_sync_at", "0"))
    age_hours = round((now_ts - upstream) / 3600, 1) if upstream else None
    freshness = {
        "upstream_at": upstream,
        "upstream_label": fmt_clock(upstream, with_date=True) if upstream else "",
        "age_hours": age_hours,
        "stale": bool(age_hours is not None and age_hours > stale_hours),
        "last_sync_label": fmt_clock(last_sync, with_date=True) if last_sync else "",
    }

    has_data = any(item is not None for item in (sleep, activity, heart, spo2))
    return {
        "day": today,
        "weekday": _WEEKDAYS[moment.weekday()],
        "time": moment.strftime("%H:%M"),
        "lookback_days": lookback,
        "freshness": freshness,
        "sleep": sleep,
        "activity": activity,
        "heart": heart,
        "spo2": spo2,
        "weight": weight,
        "bp": bp,
        "missing": missing,
        "flags": flags,
        "has_data": has_data,
    }


def render_facts(facts: dict[str, Any]) -> str:
    """把事实字典渲染成给模型的纯文本块。"""
    lines: list[str] = []
    lookback = facts.get("lookback_days", 7)
    lines.append(f"报告日期：{facts['day']}（{facts['weekday']}）{facts['time']}")

    fresh = facts["freshness"]
    if fresh.get("upstream_label"):
        age = fresh.get("age_hours")
        suffix = f"，距现在约 {age} 小时" if age is not None else ""
        stale = "（已超过陈旧阈值，可能手机/手环未同步）" if fresh.get("stale") else ""
        lines.append(f"手环数据最后上传：{fresh['upstream_label']}{suffix}{stale}")
    else:
        lines.append("手环数据最后上传：未知")
    if fresh.get("last_sync_label"):
        lines.append(f"我们最近一次成功同步：{fresh['last_sync_label']}")

    sleep = facts.get("sleep")
    if sleep:
        bits = [f"总睡眠 {_fmt_duration(sleep['total'])}（{sleep['verdict']}）"]
        if sleep.get("score"):
            bits.append(f"评分 {sleep['score']}")
        if sleep.get("deep"):
            deep_txt = f"深睡 {_fmt_duration(sleep['deep'])}"
            if sleep.get("deep_ratio") is not None:
                deep_txt += f"（占 {sleep['deep_ratio'] * 100:.0f}%）"
            bits.append(deep_txt)
        if sleep.get("rem"):
            bits.append(f"REM {_fmt_duration(sleep['rem'])}")
        if sleep.get("awake"):
            bits.append(f"清醒 {_fmt_duration(sleep['awake'])}")
        if sleep.get("bedtime"):
            bits.append(f"入睡 {sleep['bedtime']}")
        if sleep.get("avg_hr"):
            bits.append(f"睡眠平均心率 {sleep['avg_hr']} 次/分")
        lines.append("昨夜睡眠：" + "，".join(bits))
        if sleep.get("baseline"):
            delta = sleep.get("delta")
            rel = (
                f"（昨晚{'多' if delta > 0 else '少'} {abs(delta)} 分钟）"
                if delta
                else ""
            )
            lines.append(
                f"睡眠基线：近 {lookback} 天中位数 {_fmt_duration(sleep['baseline'])}"
                f"（{sleep['baseline_days']} 天数据）{rel}"
            )
        else:
            lines.append("睡眠基线：历史样本不足，无法比较")
    else:
        lines.append("昨夜睡眠：无数据")

    activity = facts.get("activity")
    if activity:
        bits = [f"步数 {activity['steps']}（{activity['verdict']}，目标 {activity['goal']}）"]
        if activity.get("distance_m"):
            bits.append(f"距离 {activity['distance_m'] / 1000:.1f} 公里")
        if activity.get("stand_hours"):
            bits.append(f"有效站立 {activity['stand_hours']} 小时")
        if activity.get("intensity_minutes"):
            bits.append(f"中高强度活动 {activity['intensity_minutes']} 分钟")
        lines.append(f"{activity['label']}：" + "，".join(bits))
        if activity.get("baseline"):
            lines.append(
                f"活动基线：近 {lookback} 天步数中位数约 {activity['baseline']} 步"
                f"（{activity['baseline_days']} 天数据）"
            )
    else:
        lines.append("活动：无数据")

    heart = facts.get("heart")
    if heart:
        bits = []
        if heart.get("rhr"):
            rhr_txt = f"静息心率 {heart['rhr']} 次/分"
            if heart.get("verdict"):
                rhr_txt += f"（{heart['verdict']}）"
            bits.append(rhr_txt)
            if heart.get("rhr_baseline"):
                delta = heart.get("rhr_delta")
                base_txt = f"近 {lookback} 天静息基线 {heart['rhr_baseline']} 次/分"
                if delta is not None:
                    base_txt += f"（差值 {delta:+g}）"
                bits.append(base_txt)
        if heart.get("avg_hr"):
            bits.append(f"日均心率 {heart['avg_hr']}")
        if heart.get("max_hr") or heart.get("min_hr"):
            bits.append(
                f"范围 {heart.get('min_hr') or '?'}~{heart.get('max_hr') or '?'} 次/分"
            )
        if heart.get("bpm"):
            bits.append(f"最新单次心率 {heart['bpm']}")
        if heart.get("time_label"):
            bits.append(f"记录于 {heart['time_label']}")
        lines.append("心率：" + "，".join(bits))
    else:
        lines.append("心率：无数据")

    spo2 = facts.get("spo2")
    if spo2:
        bits = [f"平均 {spo2['avg']}%"]
        if spo2.get("min"):
            bits.append(f"最低 {spo2['min']}%")
        if spo2.get("max"):
            bits.append(f"最高 {spo2['max']}%")
        if spo2.get("time_label"):
            bits.append(f"记录于 {spo2['time_label']}")
        lines.append("血氧：" + "，".join(bits))
    else:
        lines.append("血氧：无数据")

    weight = facts.get("weight")
    if weight:
        bits = [f"{weight['kg']} kg"]
        if weight.get("bmi"):
            bits.append(f"BMI {weight['bmi']}")
        if weight.get("time_label"):
            bits.append(f"记录于 {weight['time_label']}")
        lines.append("体重：" + "，".join(bits))

    bp = facts.get("bp")
    if bp:
        bits = [f"{bp['systolic']}/{bp['diastolic']} mmHg"]
        if bp.get("pulse"):
            bits.append(f"脉搏 {bp['pulse']} 次/分")
        if bp.get("time_label"):
            bits.append(f"记录于 {bp['time_label']}")
        lines.append("血压：" + "，".join(bits))

    missing = facts.get("missing") or []
    if missing:
        lines.append("缺失/不完整数据：" + "；".join(missing))

    flags = facts.get("flags") or []
    if flags:
        lines.append("代码初筛（需要关注，供参考）：")
        lines.extend(f"- {flag}" for flag in flags)
    else:
        lines.append("代码初筛：在可评估的指标中未见明显异常")
    return "\n".join(lines)


class DoctorReportService:
    """调用模型，把确定性事实写成每日医生报告。"""

    def __init__(
        self,
        config: Config,
        store: HealthStore,
        provider: LLMProvider,
        *,
        now_fn=now_cn,
    ):
        self.config = config
        self.store = store
        self.provider = provider
        self.now_fn = now_fn

    async def generate(self, now: datetime | None = None) -> str:
        moment = now or self.now_fn()
        report_cfg = self.config.health.report
        facts = build_report_facts(
            self.store,
            moment,
            lookback_days=report_cfg.lookback_days,
            stale_hours=self.config.health.stale_hours,
        )
        if not facts["has_data"]:
            logger.warning("医生报告：没有任何手环数据，跳过")
            return ""
        prompt = (
            "以下是今天的手环数据事实（由代码从原始记录计算）：\n\n"
            f"{render_facts(facts)}\n\n"
            "请据此写今天的每日健康报告。"
        )
        response = await self.provider.chat(
            messages=[
                {"role": "system", "content": DOCTOR_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            model=self.config.agents.defaults.model,
            temperature=report_cfg.temperature,
            max_tokens=report_cfg.max_tokens,
        )
        if not response.ok:
            logger.warning("医生报告生成失败：{}", response.error or response.finish_reason)
            return ""
        text = (response.content or "").strip()
        if not text:
            logger.warning("医生报告生成结果为空")
            return ""
        return text
