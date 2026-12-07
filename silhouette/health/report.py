"""同步报告：把「我们拉过」和「手机传上去」两个时间分开说清。

这两件事最容易看混，而它们卡住时该做的事完全不同：

* ``last_sync_at``     —— 我们上一次成功调接口的时间。进程在跑就一直在推进。
* ``latest_data_time`` —— 手机上最后一次把手环数据传上小米云的时间。
  它不动，说明问题在手环/手机/App，不在我们这边。

所以任何「怎么还是老时间」的疑问，都要能一眼看到这两行。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from silhouette.utils import fmt_clock, fmt_gap, now_cn

if TYPE_CHECKING:
    from silhouette.config.schema import HealthConfig
    from silhouette.health.store import HealthStore
    from silhouette.health.sync import SyncResult


def _ago(ts: int, now_ts: int) -> str:
    if not ts:
        return "未知"
    gap = fmt_gap(max(0, now_ts - ts))
    return "刚刚" if gap == "刚刚" else f"{gap}前"


@dataclass
class SyncState:
    now_ts: int
    fetched_at: int  # 我们上次成功拉取
    upstream_at: int  # 手机上次上传
    samples: int
    latest: int
    pending_events: int
    fingerprint: str
    window_days: int = 0

    @property
    def upstream_lag(self) -> int:
        return max(0, self.now_ts - self.upstream_at) if self.upstream_at else 0


def read_state(
    store: "HealthStore", *, now_ts: int | None = None, window_days: int = 0
) -> SyncState:
    counts = store.counts()
    return SyncState(
        now_ts=int(now_ts if now_ts is not None else now_cn().timestamp()),
        fetched_at=int(store.meta("last_sync_at", "0") or 0),
        upstream_at=int(store.meta("latest_data_time", "0") or 0),
        samples=counts["samples"],
        latest=counts["latest"],
        pending_events=counts["pending_events"],
        fingerprint=store.fingerprint(),
        window_days=int(store.meta("last_sync_days", "0") or 0) or window_days,
    )


def rows(state: SyncState, result: "SyncResult | None" = None) -> list[tuple[str, str]]:
    """给 rich 表格用的 (项, 值)。两个时间永远成对出现，且措辞不同。"""
    out: list[tuple[str, str]] = []
    if result is not None:
        out.append(
            ("本次窗口", f"近 {result.days} 天（{fmt_clock(result.window_start, with_date=True)} 起）")
        )
        out.append(("本次取回", f"{result.samples_written} 条（已有时间戳的会覆盖）"))
    out.append(
        ("我们上次拉取", f"{fmt_clock(state.fetched_at, with_date=True)}（{_ago(state.fetched_at, state.now_ts)}）")
        if state.fetched_at
        else ("我们上次拉取", "没拉过")
    )
    out.append(
        ("手机上传", f"{fmt_clock(state.upstream_at, with_date=True)}（{_ago(state.upstream_at, state.now_ts)}）")
        if state.upstream_at
        else ("手机上传", "未知（亲友列表没给 latest_data_time）")
    )
    out.append(("历史样本", f"{state.samples} 条"))
    out.append(("指标", f"{state.latest} 项"))
    if result is not None:
        if result.not_shared:
            out.append(("未共享", ", ".join(result.not_shared)))
        if result.errors:
            out.append(("拉取失败", "; ".join(result.errors)[:120]))
        detail = "，".join(f"{key} {count}" for key, count in result.per_key.items() if count)
        if detail:
            out.append(("各指标行数", detail))
    return out


def hints(
    state: SyncState,
    result: "SyncResult | None" = None,
    config: "HealthConfig | None" = None,
) -> list[str]:
    """为什么是 0 条、下一步该干什么。只给能执行的建议。"""
    stale_hours = float(getattr(config, "stale_hours", 2.0) or 2.0)
    backfill_days = int(getattr(config, "backfill_days", 14) or 14)
    out: list[str] = []

    if result is not None and result.samples_written == 0:
        if state.upstream_at and state.upstream_lag > stale_hours * 3600:
            out.append(
                f"手机最后上传是 {fmt_clock(state.upstream_at, with_date=True)}"
                f"（{_ago(state.upstream_at, state.now_ts)}），所以这次拉不到新数据。"
                "先让手机连上手环、打开小米运动健康同步一次，再跑 sil health sync。"
            )
        elif not state.upstream_at:
            out.append(
                "亲友列表没回 latest_data_time，判断不了手机侧是否停了。"
                "跑 sil health login 看亲友表格里的「最近同步」列。"
            )

        gap_days = math.ceil(state.upstream_lag / 86400) if state.upstream_lag else 0
        if result.days and gap_days > result.days:
            out.append(
                f"上游停在 {gap_days} 天前，已经超出这次 {result.days} 天窗口；"
                f"要补历史跑 sil health sync --days {gap_days + 1}，"
                f"或 sil health sync --full 回补 {backfill_days} 天。"
            )

    if result is not None and result.not_shared:
        out.append(
            f"这些指标没有共享给亲友：{', '.join(result.not_shared)}——"
            "在小米运动健康 App 里补上共享授权。"
        )
    if result is not None and result.errors:
        out.append("部分接口拉取失败（见上）；同一轮里其它指标不受影响。")
    return out
