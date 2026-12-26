"""
trader/reconcile.py

Đối soát một ví (thiết kế file 19 §5), chạy mỗi phút. SÀN là nguồn sự thật về
vị thế; DB là nhật ký. Hàm này chỉ gọi sàn và trả về báo cáo (giống engine):
cập nhật trạng thái + events cho từng dòng trades, và events cấp ví. Bên gọi ghi
DB bằng store.apply_trade_update / store.record_events.

Với mỗi dòng DB còn sống (open / open_no_tp / naked; `opening` để vòng chạy lo):
  1. Sàn không còn vị thế → đã đóng. Lý do lấy từ sàn, theo thứ tự:
     - lệnh đóng của chính trader (`ca-…-x`) FILLED → `het_han` (dòng open*)
       hoặc `khan_cap_sl_loi` (dòng naked: đóng khẩn cấp tưởng lỗi mà đã khớp);
     - đúng MỘT trong SL/TP ở trạng thái đã kích hoạt → `sl` / `tp`.
     Không xác định được (cả hai, hoặc không cái nào) → KHÔNG đoán: event
     `reconcile_exit_unknown` + báo ĐỎ, dòng giữ nguyên (C8 cấm lối ra "không rõ").
     Sau đó huỷ SL/TP còn NEW (lệnh mồ côi, C9).
  2. Còn vị thế, sai hướng so với DB → báo ĐỎ, không tự xử lý.
  3. Còn vị thế, quá as_of + 72 giờ → đóng MARKET reduceOnly (`ca-…-x`), huỷ
     SL/TP còn lại → `het_han`.
  4. Còn vị thế, thiếu SL NEW trên sàn → đặt lại SL (engine.place_algo: tra
     theo id trước mỗi lượt); vẫn không được → đóng khẩn cấp; đóng cũng lỗi →
     `naked`. Dòng naked mà SL đã có lại → `open`.
Cấp ví:
  - Vị thế trên sàn không có dòng DB nào (kể cả opening) → báo ĐỎ, không đụng
    (có người can thiệp tay, hoặc lỗi logic).
  - Lệnh algo `ca-<ví>-…` còn NEW mà không thuộc dòng sống nào → huỷ (C9).

"SL/TP đã kích hoạt" xác định bằng `actualOrderId` của Query Algo Order (docs
4/12: "Empty string if not triggered; orderId if triggered"), giá thoát bằng
`actualPrice` ("average price if filled"). KHÔNG dựa vào tên `algoStatus`: docs
và SDK không liệt kê các giá trị (bản trước giả định TRIGGERED/FINISHED, đã bỏ).
Response thiếu field → không biết → nhánh "không xác định" (ĐỎ).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Callable, Optional

from trader import engine
from trader.engine import Event, client_ids
from trader.exchange import (
    FILLED,
    STOP_MARKET,
    AlgoOrder,
    Exchange,
    ExchangeError,
    ExchangeUnknown,
    fmt,
)
from trader.store import LiveTrade, ts_to_naive_utc

HORIZON = timedelta(hours=72)  # = agent/evaluator.HORIZON (test giữ bằng nhau)
ALGO_NEW = "NEW"

# Mức cảnh báo cho bên gọi (vòng chạy gửi Telegram).
RED = "red"
YELLOW = "yellow"


class SnapshotUnknown(ExchangeUnknown):
    """Đọc ảnh chụp sàn ĐẦU vòng (vị thế + lệnh điều kiện) không rõ kết cục.

    Tách khỏi ExchangeUnknown thường vì đây là lỗi DUY NHẤT chắc chắn vô hại:
    hai lời gọi đều là GET và đứng trước mọi lệnh ghi của vòng (`_run_wallet`
    gọi đối soát đầu tiên), nên vòng chưa đổi gì trên sàn, chưa ghi gì vào DB.
    ExchangeUnknown ở chỗ khác trong đối soát có thể xảy ra SAU một lệnh ghi
    (vd đóng khẩn cấp rồi get_order lỗi) → không được coi là tạm thời.
    Vòng chạy dùng lớp này để chỉ báo ĐỎ khi lặp nhiều vòng liên tiếp
    (trader/run.py TransientReadGate). Nhật ký bug 2026-12-26."""


@dataclass
class TradeUpdate:
    signal_id: int
    trader_version: str
    from_status: str
    values: dict  # cột testnet_trades cần đổi; rỗng = chỉ ghi events
    events: list[Event] = field(default_factory=list)


@dataclass
class ReconcileReport:
    updates: list[TradeUpdate] = field(default_factory=list)
    wallet_events: list[Event] = field(default_factory=list)
    alerts: list[tuple[str, str]] = field(default_factory=list)  # (mức, nội dung)
    checked_ts: Optional[float] = None
    n_positions: int = 0
    n_algos: int = 0

    def alert(self, level: str, msg: str) -> None:
        self.alerts.append((level, msg))


def _cancel_left(ex, algos: list[AlgoOrder], ev) -> None:
    for a in algos:
        try:
            ex.cancel_algo(a.algo_id)
            ev("orphan_canceled", algo_id=a.algo_id, client_algo_id=a.client_algo_id)
        except (ExchangeError, ExchangeUnknown) as e:
            # Lần đối soát sau thấy lại lệnh mồ côi này và thử tiếp.
            ev("orphan_cancel_error", algo_id=a.algo_id, error=str(e)[:200])


def reconcile_wallet(
    ex: Exchange,
    wallet_id: int,
    trades: list[LiveTrade],
    *,
    opening_symbols: frozenset = frozenset(),
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
    sl_attempts: int = 3,
    retry_delay_s: float = 1.0,
) -> ReconcileReport:
    rep = ReconcileReport()
    try:
        positions = ex.positions()
        algos = ex.open_algos()
    except ExchangeUnknown as e:
        raise SnapshotUnknown(f"ảnh chụp sàn: {e.what}") from e
    now_ts = clock()
    now = ts_to_naive_utc(now_ts)
    owned_cids: set[str] = set()

    def wallet_ev(kind: str, **data) -> None:
        rep.wallet_events.append(
            Event(clock(), kind, {k: str(v) for k, v in data.items()})
        )

    for t in trades:
        if t.status == "opening" or t.wallet_id != wallet_id:
            raise ValueError(
                f"đối soát nhận dòng không hợp lệ: ví {t.wallet_id} trạng thái {t.status}"
            )
        ids = client_ids(wallet_id, t.signal_id)
        owned_cids.update((ids["sl"], ids["tp"]))
        mine = [a for a in algos if a.client_algo_id in (ids["sl"], ids["tp"])]
        upd = TradeUpdate(t.signal_id, t.trader_version, t.status, {})

        def ev(kind: str, **data) -> None:
            upd.events.append(
                Event(clock(), kind, {k: str(v) for k, v in data.items()})
            )

        pos = positions.get(t.symbol)
        if pos is None:
            _closed_on_exchange(ex, t, ids, mine, ev, rep, upd, now)
        else:
            want_short = t.side == "SELL"
            if (pos.amt < 0) != want_short:
                ev("reconcile_side_mismatch", amt=fmt(pos.amt), side=t.side)
                rep.alert(RED, f"{t.symbol}: vị thế {pos.amt} ngược hướng DB {t.side}")
            elif now >= t.as_of + HORIZON:
                _expire(ex, t, ids, pos, mine, ev, rep, upd, now)
            else:
                _ensure_sl(
                    ex,
                    t,
                    ids,
                    pos,
                    mine,
                    ev,
                    rep,
                    upd,
                    now,
                    sleep,
                    sl_attempts,
                    retry_delay_s,
                )
        if upd.values or upd.events:
            rep.updates.append(upd)

    known = {t.symbol for t in trades} | set(opening_symbols)
    for sym, pos in sorted(positions.items()):
        if sym not in known:
            wallet_ev("reconcile_unknown_position", symbol=sym, amt=fmt(pos.amt))
            rep.alert(RED, f"{sym}: vị thế {pos.amt} trên sàn mà DB không biết")

    prefix = f"ca-{wallet_id}-"
    # Lệnh của dòng `opening` (vòng chạy đang mở dở) không phải mồ côi: bỏ qua
    # theo symbol, vì đối soát không nhận signal_id của các dòng đó.
    orphans = [
        a
        for a in algos
        if a.client_algo_id.startswith(prefix)
        and a.client_algo_id not in owned_cids
        and a.symbol not in opening_symbols
        and a.status == ALGO_NEW
    ]
    _cancel_left(ex, orphans, wallet_ev)
    # Không ghi event "xong" mỗi phút (1440 dòng/ngày vô nghĩa trong bảng bằng
    # chứng append-only): số liệu nằm ở báo cáo, vòng chạy dùng cho nhịp.
    rep.checked_ts = now_ts
    rep.n_positions = len(positions)
    rep.n_algos = len(algos)
    return rep


def _closed_on_exchange(ex, t, ids, mine, ev, rep, upd, now) -> None:
    x = ex.get_order(t.symbol, ids["x"])
    reason: Optional[str] = None
    exit_px = None
    if x is not None and x.status == FILLED:
        reason = "khan_cap_sl_loi" if t.status == engine.NAKED else "het_han"
        exit_px = x.avg_price if x.avg_price > 0 else None
    else:
        sl = ex.get_algo(ids["sl"])
        tp = ex.get_algo(ids["tp"])
        # Kết luận chỉ khi ĐÚNG MỘT lệnh đã kích hoạt và không lệnh nào thiếu
        # field (fired() None = response không có actualOrderId → không biết).
        algos = [a for a in (sl, tp) if a is not None]
        fired = [a for a in algos if a.fired() is True]
        unknown = any(a.fired() is None for a in algos)
        if len(fired) == 1 and not unknown:
            hit = fired[0]
            reason = "sl" if hit is sl else "tp"
            exit_px = hit.actual_price if hit.actual_price else None
        else:
            ev(
                "reconcile_exit_unknown",
                sl_status=None if sl is None else sl.status,
                sl_actual_order=None if sl is None else sl.actual_order_id,
                tp_status=None if tp is None else tp.status,
                tp_actual_order=None if tp is None else tp.actual_order_id,
            )
            rep.alert(
                RED,
                f"{t.symbol} (tín hiệu {t.signal_id}): vị thế đã hết trên sàn, "
                "không xác định được lối ra",
            )
            return
    ev("reconcile_closed", reason=reason, exit_avg_price=exit_px)
    _cancel_left(ex, [a for a in mine if a.status == ALGO_NEW], ev)
    upd.values.update(
        status="closed", exit_reason=reason, closed_at=now, exit_avg_price=exit_px
    )


def _close_market(ex, t, ids, pos, ev) -> Optional[object]:
    close_side = "BUY" if pos.amt < 0 else "SELL"
    try:
        o = ex.market_order(
            t.symbol, close_side, abs(pos.amt), ids["x"], reduce_only=True
        )
    except ExchangeError as e:
        ev("close_error", code=e.code, msg=e.msg)
        return None
    except ExchangeUnknown as e:
        ev("close_unknown", what=e.what)  # lần sau: vị thế hết → nhánh đã đóng
        return None
    ev("close_sent", order_id=o.order_id)
    return o


def _expire(ex, t, ids, pos, mine, ev, rep, upd, now) -> None:
    ev("expire_due", as_of=t.as_of.isoformat())
    if _close_market(ex, t, ids, pos, ev) is None:
        rep.alert(RED, f"{t.symbol}: hết 72 giờ, đóng lệnh lỗi")
        return
    _cancel_left(ex, mine, ev)
    filled = ex.get_order(t.symbol, ids["x"])  # New Order không có avgPrice
    px = filled.avg_price if filled is not None and filled.avg_price > 0 else None
    upd.values.update(
        status="closed", exit_reason="het_han", closed_at=now, exit_avg_price=px
    )


def _ensure_sl(
    ex, t, ids, pos, mine, ev, rep, upd, now, sleep, attempts, delay
) -> None:
    has_sl = any(
        a.client_algo_id == ids["sl"] and a.order_type == STOP_MARKET for a in mine
    )
    if has_sl:
        if t.status == engine.NAKED:
            ev("sl_restored_seen")
            upd.values["status"] = engine.OPEN
        return
    ev("reconcile_sl_missing", status=t.status)
    close_side = "BUY" if pos.amt < 0 else "SELL"
    sl = engine.place_algo(
        ex,
        t.symbol,
        close_side,
        STOP_MARKET,
        t.sl_trigger,
        ids["sl"],
        "sl",
        attempts,
        delay,
        sleep,
        ev,
    )
    if sl is not None:
        rep.alert(YELLOW, f"{t.symbol}: thiếu SL, đã đặt lại")
        if t.status == engine.NAKED:
            upd.values["status"] = engine.OPEN
        return
    o = _close_market(ex, t, ids, pos, ev)
    if o is None:
        rep.alert(RED, f"{t.symbol}: thiếu SL, đặt lại lỗi, đóng khẩn cấp lỗi")
        if t.status != engine.NAKED:
            upd.values["status"] = engine.NAKED
        return
    ev("emergency_closed", order_id=o.order_id, reason="sl_thieu_khi_doi_soat")
    rep.alert(RED, f"{t.symbol}: thiếu SL, đặt lại lỗi → đã đóng khẩn cấp")
    _cancel_left(ex, mine, ev)
    filled = ex.get_order(t.symbol, ids["x"])
    px = filled.avg_price if filled is not None and filled.avg_price > 0 else None
    upd.values.update(
        status="closed", exit_reason="khan_cap_sl_loi", closed_at=now, exit_avg_price=px
    )
