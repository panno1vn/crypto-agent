"""
trader/engine.py

Trình tự MỞ vị thế cho một quyết định ENTER (thiết kế §4):

  1. ISOLATED + đòn bẩy (idempotent); đòn bẩy sàn trả về phải đúng quyết định
  2. Entry MARKET, clientOrderId = ca-<ví>-<tín hiệu>-in. TRƯỚC khi đặt, tra
     lệnh theo id: đã có (bot chết giữa chừng rồi chạy lại) → KHÔNG đặt lại
  3. Chờ FILLED, lấy giá khớp bằng Query Order (New Order không có avgPrice)
  4. SL: algo STOP_MARKET closePosition, trigger = giá tín hiệu (đã làm tròn)
  5. TP: algo TAKE_PROFIT_MARKET tương tự

Ca nguy hiểm nhất: entry đã khớp mà SL lỗi → vị thế trần, không có cắt lỗ.
  - Thử lại SL tối đa `sl_attempts` lần (cách nhau `retry_delay_s`); lỗi -2021
    (lệnh sẽ kích hoạt ngay = giá đã vượt SL) thì không thử lại.
  - Vẫn lỗi → đóng khẩn cấp MARKET reduceOnly → status EMERGENCY_CLOSED.
  - Đóng khẩn cấp cũng lỗi → status NAKED: bên gọi phải báo ĐỎ và tắt ví.
TP lỗi (SL đã có) ít nguy hiểm hơn → status OPEN_NO_TP (báo vàng, đóng ở 72 h).

Mỗi bước ghi một `Event` (thời điểm + dữ liệu dạng chuỗi), làm nguyên liệu cho
phiếu kiểm: C3 hướng, C4 trigger, C6 đòn bẩy, C7 thời gian trần = sl_placed.ts −
entry_filled.ts. Hàm KHÔNG ghi DB; bên gọi lưu events (append-only).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from trader.exchange import (
    FILLED,
    ORDER_WOULD_IMMEDIATELY_TRIGGER,
    STOP_MARKET,
    TAKE_PROFIT_MARKET,
    AlgoOrder,
    Exchange,
    ExchangeError,
    OrderState,
    check_client_id,
    fmt,
)
from trader.rules import ENTER, Decision, DecisionInput

OPEN = "open"
OPEN_NO_TP = "open_no_tp"
EMERGENCY_CLOSED = "emergency_closed"
NAKED = "naked"


@dataclass(frozen=True)
class Event:
    ts: float
    kind: str
    data: dict


@dataclass
class OpenResult:
    status: str
    entry: OrderState
    sl: Optional[AlgoOrder] = None
    tp: Optional[AlgoOrder] = None
    close: Optional[OrderState] = None
    events: list[Event] = field(default_factory=list)

    def naked_seconds(self) -> Optional[float]:
        """Từ lúc entry khớp tới lúc sàn nhận SL (kiểm C7). None nếu không có SL."""
        t = {e.kind: e.ts for e in self.events}
        if "entry_filled" not in t or "sl_placed" not in t:
            return None
        return t["sl_placed"] - t["entry_filled"]


def client_ids(wallet_id: int, signal_id: int) -> dict[str, str]:
    base = f"ca-{wallet_id}-{signal_id}"
    return {k: check_client_id(f"{base}-{k}") for k in ("in", "sl", "tp", "x")}


def _close_side(side: str) -> str:
    return "BUY" if side == "SELL" else "SELL"


def open_position(
    ex: Exchange,
    wallet_id: int,
    inp: DecisionInput,
    decision: Decision,
    *,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
    sl_attempts: int = 3,
    tp_attempts: int = 3,
    retry_delay_s: float = 1.0,
    fill_polls: int = 10,
    fill_poll_s: float = 0.5,
) -> OpenResult:
    if decision.action != ENTER:
        raise ValueError(
            f"open_position chỉ nhận quyết định ENTER, nhận {decision.action}"
        )
    sym = inp.signal.coin
    ids = client_ids(wallet_id, inp.signal.signal_id)
    events: list[Event] = []

    def ev(kind: str, **data) -> None:
        events.append(Event(clock(), kind, {k: str(v) for k, v in data.items()}))

    # 1. ký quỹ + đòn bẩy
    ex.ensure_isolated(sym)
    lev = ex.set_leverage(sym, decision.leverage)
    if lev != decision.leverage:
        raise RuntimeError(
            f"{sym}: sàn đặt đòn bẩy {lev}, quyết định là {decision.leverage}"
        )
    ev("leverage_set", leverage=lev, margin_type="ISOLATED")

    # 2. entry (idempotent theo clientOrderId)
    existing = ex.get_order(sym, ids["in"])
    if existing is None:
        ev("entry_sent", side=decision.side, qty=fmt(decision.qty), client_id=ids["in"])
        ex.market_order(sym, decision.side, decision.qty, ids["in"])
    else:
        ev("entry_found", status=existing.status, client_id=ids["in"])

    # 3. chờ khớp, lấy giá khớp từ Query Order
    entry = None
    for i in range(fill_polls):
        entry = ex.get_order(sym, ids["in"])
        if entry is not None and entry.status == FILLED:
            break
        sleep(fill_poll_s)
    if entry is None or entry.status != FILLED:
        st = None if entry is None else entry.status
        raise RuntimeError(
            f"{sym}: entry {ids['in']} chưa FILLED sau {fill_polls} lần tra (status={st})"
        )
    if entry.side != decision.side:
        raise RuntimeError(
            f"{sym}: lệnh {ids['in']} trên sàn là {entry.side}, quyết định là {decision.side}"
        )
    ev(
        "entry_filled",
        order_id=entry.order_id,
        avg_price=fmt(entry.avg_price),
        qty=fmt(entry.executed_qty),
    )
    close_side = _close_side(decision.side)
    res = OpenResult(status=OPEN, entry=entry, events=events)

    # 4. SL — ca nguy hiểm nhất
    res.sl = _place_algo(
        ex,
        sym,
        close_side,
        STOP_MARKET,
        decision.sl_trigger,
        ids["sl"],
        "sl",
        sl_attempts,
        retry_delay_s,
        sleep,
        ev,
    )
    if res.sl is None:
        try:
            res.close = ex.market_order(
                sym, close_side, entry.executed_qty, ids["x"], reduce_only=True
            )
            ev("emergency_closed", order_id=res.close.order_id, reason="sl_loi")
            res.status = EMERGENCY_CLOSED
        except ExchangeError as e:
            ev("emergency_error", code=e.code, msg=e.msg)
            res.status = NAKED
        return res

    # 5. TP
    res.tp = _place_algo(
        ex,
        sym,
        close_side,
        TAKE_PROFIT_MARKET,
        decision.tp_trigger,
        ids["tp"],
        "tp",
        tp_attempts,
        retry_delay_s,
        sleep,
        ev,
    )
    if res.tp is None:
        res.status = OPEN_NO_TP
    return res


def _place_algo(
    ex, sym, side, order_type, trigger, cid, tag, attempts, delay, sleep, ev
):
    found = ex.get_algo(cid)
    if found is not None and found.status == "NEW":
        ev(f"{tag}_found", algo_id=found.algo_id, trigger=fmt(found.trigger_price))
        return found
    for attempt in range(1, attempts + 1):
        try:
            a = ex.place_close_algo(sym, side, order_type, trigger, cid)
        except ExchangeError as e:
            ev(f"{tag}_error", attempt=attempt, code=e.code, msg=e.msg)
            if e.code == ORDER_WOULD_IMMEDIATELY_TRIGGER or attempt == attempts:
                return None
            sleep(delay)
            continue
        ev(
            f"{tag}_placed",
            algo_id=a.algo_id,
            trigger=fmt(a.trigger_price),
            attempt=attempt,
        )
        return a
    return None
