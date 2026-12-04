"""
trader/stats.py

Số liệu cho lệnh bot của Pan (thiết kế file 19 §6, §9; bước 5 ở §11):
  - `/vi_ds`  → `wallet_overview`: mỗi ví (không kèm key), số vị thế đang mở,
    ảnh chụp số dư gần nhất.
  - `/laiLo`  → `collect_day` / `day_stats`: một ví, một NGÀY UTC (khớp sổ
    ledger).

Gom theo NGÀY RA TÍN HIỆU (as_of trong ngày), kể cả kết quả về sau của các lệnh
đó: hỏi lại ngày cũ thì thấy lệnh đã đóng thế nào. Số dư thì theo thời điểm ảnh
chụp nằm trong ngày. Hai cách gom khác nhau, nên tin nhắn ghi rõ cả hai.

Tuân thủ (C1, qua đủ C2–C9, trần) tính bằng CHÍNH `publish.build_status` trên
tập con của ngày: con số trên /laiLo và trên trang công khai cùng một hàm.

CHƯA có lãi/lỗ theo sàn (realized PnL − phí − funding từ /fapi/v1/income, §9):
trader chưa thu dữ liệu này (Pan chọn 4/12: làm /laiLo trước, PnL sau). Biến
động số dư ví giữa 2 ảnh chụp là số GẦN ĐÚNG (gồm phí + funding, lệch tới 1 giờ
ở hai đầu ngày, không gồm lãi/lỗ chưa chốt).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func, select

from data_pipeline.models import TraderBalanceSnapshot, TraderTrade
from trader import publish as P
from trader import store
from trader.rules import ENTER, SKIP


@dataclass(frozen=True)
class WalletOverview:
    brief: store.WalletBrief
    live: int
    last_snapshot: Optional[P.Snapshot]


async def wallet_overview(session) -> list[WalletOverview]:
    briefs = await store.wallet_briefs(session)
    live = dict(
        (
            await session.execute(
                select(TraderTrade.wallet_id, func.count())
                .where(TraderTrade.status.in_(store.LIVE_STATUSES))
                .group_by(TraderTrade.wallet_id)
            )
        ).all()
    )
    out = []
    for b in briefs:
        s = (
            await session.execute(
                select(TraderBalanceSnapshot)
                .where(TraderBalanceSnapshot.wallet_id == b.id)
                .order_by(TraderBalanceSnapshot.ts.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        snap = (
            None
            if s is None
            else P.Snapshot(
                s.ts, s.wallet_balance, s.available_balance, s.unrealized_pnl
            )
        )
        out.append(WalletOverview(b, live.get(b.id, 0), snap))
    return out


@dataclass(frozen=True)
class DayStats:
    wallet: str
    day: date
    partial: bool  # ngày UTC chưa hết lúc tính
    strategy_version: str
    c1: dict  # như status.json: ok, detail, pushed, decided
    skipped: dict[str, int]  # skip_reason → số tín hiệu
    entered: int
    still_open: int  # lệnh của ngày còn đang mở
    closed: dict[str, int]  # exit_reason → số lệnh đã đóng
    aborted: int
    checked: int  # lệnh ở trạng thái cuối (closed + aborted)
    fully_passed: int
    failed_signal_ids: list[int]
    naked_total_s: float
    balance_first: Optional[P.Snapshot]
    balance_last: Optional[P.Snapshot]


def _utc_ts(dt: datetime) -> float:
    return dt.replace(tzinfo=timezone.utc).timestamp()


def day_stats(
    data: P.WalletData,
    *,
    wallet_name: str,
    wallet_autotrade: bool,
    strategy_version: str,
    day: date,
    now_ts: float,
) -> DayStats:
    """Hàm thuần: không DB, không đọc đồng hồ. Ngày chưa tới → ValueError."""
    d0 = datetime(day.year, day.month, day.day)
    d1 = d0 + timedelta(days=1)
    t0, t1 = _utc_ts(d0), _utc_ts(d1)
    if t0 > now_ts:
        raise ValueError(f"ngày {day.isoformat()} (UTC) chưa tới")

    def in_day(as_of: datetime) -> bool:
        return d0 <= as_of < d1

    trades = [t for t in data.trades if in_day(t.as_of)]
    day_sigs = {sid for sid, as_of in data.signals if in_day(as_of)}
    # decision của tín hiệu không nằm trong `signals` (NGOÀI bộ lọc) và không có
    # dòng trades thì không biết as_of → không xếp được vào ngày; trang công
    # khai (toàn bộ lịch sử) vẫn bắt nó ở C1.
    keep = day_sigs | {t.signal_id for t in trades}
    events = {s: e for s, e in data.events_by_signal.items() if s in keep}
    windows = P.autotrade_windows(data.toggles, now_ts)
    pushed = P.pushed_in_windows(
        [(s, a) for s, a in data.signals if in_day(a)], windows
    )
    st = P.build_status(
        now_ts=now_ts,
        strategy_version=strategy_version,
        wallet_name=wallet_name,
        wallet_autotrade=wallet_autotrade,
        trades=trades,
        events_by_signal=events,
        pushed_ids=pushed,
        heartbeat=None,
        snapshots=[],
        history_days=1,
    )
    c = st["compliance"]
    snaps = sorted((s for s in data.snapshots if t0 <= s.ts < t1), key=lambda s: s.ts)
    entered = [t for t in trades if t.decision == ENTER]
    return DayStats(
        wallet=wallet_name,
        day=day,
        partial=now_ts < t1,
        strategy_version=strategy_version,
        c1=c["c1"],
        skipped=dict(Counter(t.skip_reason for t in trades if t.decision == SKIP)),
        entered=len(entered),
        still_open=sum(t.status in P.LIVE_STATUSES for t in entered),
        closed=dict(Counter(t.exit_reason for t in entered if t.status == "closed")),
        aborted=sum(t.status == "aborted" for t in entered),
        checked=c["checked"],
        fully_passed=c["fully_passed"],
        failed_signal_ids=c["failed_signal_ids"],
        naked_total_s=c["naked_total_s"],
        balance_first=snaps[0] if snaps else None,
        balance_last=snaps[-1] if snaps else None,
    )


async def collect_day(
    session,
    *,
    wallet_name: Optional[str],
    strategy_version: str,
    day: date,
    now_ts: float,
) -> DayStats:
    """wallet_name=None → ví công khai. Tên sai / chưa có ví công khai → LookupError."""
    w = (
        await store.public_wallet(session)
        if wallet_name is None
        else await store.wallet_brief(session, wallet_name)
    )
    data = await P.load_wallet_data(session, w.id, strategy_version)
    return day_stats(
        data,
        wallet_name=w.name,
        wallet_autotrade=w.autotrade,
        strategy_version=strategy_version,
        day=day,
        now_ts=now_ts,
    )
