"""
agent/evaluator.py

Chấm kết quả tín hiệu đã ghi sổ (docs/MVP_DESIGN.md §3.4; M2 = 72 giờ, Pan
duyệt 2026-10-26). Ghi signal_outcomes 1 lần/tín hiệu/evaluator_version khi đủ
72 giờ dữ liệu.

Quy tắc (EVALUATOR_VERSION "e2" — đổi quy tắc = version mới, không sửa dòng cũ;
e2 = e1 + bh_return_pct, Pan chốt 2026-10-27, trước khi có dòng e1 nào):
- Tín hiệu có lệnh: vào ở entry_price (close nến 1h vừa đóng lúc as_of), xét
  nến 15m từ as_of: nến đầu tiên chạm SL hoặc TP quyết định kết cục.
  (Thiết kế ghi "1h rồi xuống 15m khi cùng nến"; quét thẳng 15m cho cùng kết
  quả — nến 15m chạm đầu tiên luôn nằm trong nến 1h chạm đầu tiên.)
- Cùng nến 15m chạm cả SL lẫn TP → không biết cái nào trước → tính SL
  ("ambiguous_sl"). Không bao giờ chọn kết cục có lợi.
- 72 giờ không chạm → đóng ở close nến 15m cuối ("expired").
- return_pct = lợi nhuận theo hướng − 2 × phí (0,1 %/chiều, như backtest).
- bh_return_pct (e2) = mua & giữ CÙNG khoảng: từ entry tới close nến 15m kết
  thúc lệnh, − 2 × phí — so công bằng với return_pct (luôn là MUA & giữ, kể
  cả khi lệnh là bán khống: đó là mốc "không làm gì, chỉ cầm coin").
- Mọi tín hiệu (kể cả không lệnh): giá đổi % sau 4/24/72 giờ (theo giá, chưa
  áp hướng — áp ở bước phân tích).
- Thiếu nến trong 72 giờ → raise (lỗ dữ liệu phải lộ ra, không chấm trên lỗ).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, insert, select, text

from data_pipeline.logger import get_logger
from data_pipeline.models import SignalLog, SignalOutcome

logger = get_logger(__name__)

EVALUATOR_VERSION = "e2"
HORIZON = timedelta(hours=72)
FEE = 0.001
STEP_15M = timedelta(minutes=15)
N_15M = int(HORIZON / STEP_15M)  # 288
# Nến 15m cuối (đóng lúc as_of + 72h) được sync ở lượt OHLCV kế tiếp (≤ 1 h).
SYNC_MARGIN = timedelta(hours=1)
FWD_HOURS = (4, 24, 72)


class EvaluationDataError(RuntimeError):
    """Thiếu/lệch nến để chấm — không chấm trên dữ liệu thủng."""


@dataclass(frozen=True)
class Candle:
    open_time: datetime
    high: float
    low: float
    close: float


@dataclass(frozen=True)
class TradeResult:
    outcome: str  # tp | sl | ambiguous_sl | expired
    exit_time: datetime  # open_time nến 15m kết thúc lệnh
    exit_price: float
    return_pct: float
    bars_to_exit: int  # số nến 15m tính cả nến kết thúc
    bh_return_pct: float  # mua & giữ tới close nến kết thúc, − 2 × phí


def _check_15m(candles: list[Candle], as_of: datetime) -> None:
    expected = [as_of + i * STEP_15M for i in range(N_15M)]
    got = [c.open_time for c in candles]
    if got != expected:
        missing = sorted(set(expected) - set(got))
        raise EvaluationDataError(
            f"cần {N_15M} nến 15m liên tục từ {as_of}, có {len(got)}; "
            f"thiếu {len(missing)} (đầu: {missing[:3]})"
        )


def net_return_pct(
    direction: str, entry: float, exit_price: float, fee: float = FEE
) -> float:
    if direction == "long":
        gross = (exit_price - entry) / entry
    elif direction == "short":
        gross = (entry - exit_price) / entry
    else:
        raise ValueError(f"hướng không có lệnh: {direction!r}")
    return (gross - 2 * fee) * 100


def evaluate_trade(
    direction: str,
    entry: float,
    stop_loss: float,
    take_profit: float,
    as_of: datetime,
    candles_15m: list[Candle],
    fee: float = FEE,
) -> TradeResult:
    _check_15m(candles_15m, as_of)
    if direction == "long" and not stop_loss < entry < take_profit:
        raise ValueError("long cần SL < entry < TP")
    if direction == "short" and not take_profit < entry < stop_loss:
        raise ValueError("short cần TP < entry < SL")
    for i, c in enumerate(candles_15m, start=1):
        if direction == "long":
            hit_sl, hit_tp = c.low <= stop_loss, c.high >= take_profit
        else:
            hit_sl, hit_tp = c.high >= stop_loss, c.low <= take_profit
        if hit_sl or hit_tp:
            if hit_sl and hit_tp:
                outcome, px = "ambiguous_sl", stop_loss
            elif hit_sl:
                outcome, px = "sl", stop_loss
            else:
                outcome, px = "tp", take_profit
            return TradeResult(
                outcome,
                c.open_time,
                px,
                net_return_pct(direction, entry, px, fee),
                i,
                net_return_pct("long", entry, c.close, fee),
            )
    last = candles_15m[-1]
    return TradeResult(
        "expired",
        last.open_time,
        last.close,
        net_return_pct(direction, entry, last.close, fee),
        len(candles_15m),
        net_return_pct("long", entry, last.close, fee),
    )


def forward_returns(
    close_at_as_of: float, closes_1h: dict[datetime, float], as_of: datetime
) -> dict[int, float]:
    """Giá đổi % tại as_of + h (close của nến 1h mở lúc as_of + h − 1)."""
    out = {}
    for h in FWD_HOURS:
        key = as_of + timedelta(hours=h - 1)
        if key not in closes_1h:
            raise EvaluationDataError(f"thiếu nến 1h mở {key} để tính lợi nhuận {h} h")
        out[h] = (closes_1h[key] / close_at_as_of - 1) * 100
    return out


def outcome_row(
    row: Any,
    candles_15m: list[Candle],
    closes_1h: dict[datetime, float],
    evaluated_ts: float,
) -> dict[str, Any]:
    """Dòng signal_outcomes cho 1 dòng signal_log (ORM hoặc Row cùng tên cột)."""
    close = float(row.inputs["close"])
    fwd = forward_returns(close, closes_1h, row.as_of)
    base = {
        "signal_id": row.id,
        "evaluator_version": EVALUATOR_VERSION,
        "fwd_return_4h": round(fwd[4], 4),
        "fwd_return_24h": round(fwd[24], 4),
        "fwd_return_72h": round(fwd[72], 4),
        "evaluated_ts": evaluated_ts,
    }
    if not row.should_trade:
        return {**base, "outcome": "no_trade", "exit_time": None, "exit_price": None,
                "return_pct": None, "bars_to_exit": None, "bh_return_pct": None}  # fmt: skip
    r = evaluate_trade(
        row.direction,
        float(row.entry_price),
        float(row.stop_loss),
        float(row.take_profit),
        row.as_of,
        candles_15m,
    )
    return {
        **base,
        "outcome": r.outcome,
        "exit_time": r.exit_time,
        "exit_price": r.exit_price,
        "return_pct": round(r.return_pct, 4),
        "bars_to_exit": r.bars_to_exit,
        "bh_return_pct": round(r.bh_return_pct, 4),
    }


async def due_signals(session, now: datetime) -> list[SignalLog]:
    """Tín hiệu đã đủ 72 giờ (+ biên sync) và chưa có kết quả của version này."""
    res = await session.execute(
        select(SignalLog)
        .outerjoin(
            SignalOutcome,
            and_(
                SignalOutcome.signal_id == SignalLog.id,
                SignalOutcome.evaluator_version == EVALUATOR_VERSION,
            ),
        )
        .where(
            SignalOutcome.id.is_(None),
            SignalLog.as_of <= now - HORIZON - SYNC_MARGIN,
        )
        .order_by(SignalLog.id)
    )
    return list(res.scalars())


async def _candles(
    session, coin: str, tf: str, start: datetime, end: datetime
) -> list[Candle]:
    res = await session.execute(
        text(
            "SELECT open_time, high, low, close FROM ohlcv WHERE coin = :c "
            "AND timeframe = :tf AND open_time >= :s AND open_time < :e ORDER BY open_time"
        ),
        {"c": coin, "tf": tf, "s": start, "e": end},
    )
    return [Candle(r[0], float(r[1]), float(r[2]), float(r[3])) for r in res]


async def evaluate_due(session_factory, now: datetime) -> int:
    """
    Chấm mọi tín hiệu đến hạn, mỗi tín hiệu 1 transaction. Tín hiệu thiếu dữ
    liệu không chặn tín hiệu khác, nhưng cuối lượt RAISE (task đỏ, có cảnh báo).
    """
    if now.tzinfo is not None:
        raise ValueError("now phải là naive UTC")
    async with session_factory() as s:
        due = await due_signals(s, now)
    done, failed = 0, []
    for row in due:
        try:
            async with session_factory() as s:
                c15 = await _candles(s, row.coin, "15m", row.as_of, row.as_of + HORIZON)
                c1h = await _candles(s, row.coin, "1h", row.as_of, row.as_of + HORIZON)
                out = outcome_row(
                    row, c15, {c.open_time: c.close for c in c1h}, time.time()
                )
                await s.execute(insert(SignalOutcome).values(**out))
                await s.commit()
            done += 1
        except EvaluationDataError as e:
            logger.error(f"[EVAL] signal {row.id} {row.coin} @ {row.as_of}: {e}")
            failed.append(row.id)
    logger.info(f"[EVAL] chấm {done}/{len(due)} tín hiệu đến hạn ({EVALUATOR_VERSION})")
    if failed:
        raise EvaluationDataError(
            f"{len(failed)} tín hiệu thiếu dữ liệu: {failed[:10]}"
        )
    return done
