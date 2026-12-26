"""
trader/store.py

Ghi/đọc DB cho trader (bảng testnet_*, thiết kế file 19 §3–§5, §13).

Hai loại bảng, hai cách ghi:
  - BẰNG CHỨNG (testnet_events, testnet_balance_snapshots): chỉ INSERT; trigger
    Postgres cấm UPDATE/DELETE. Phiếu kiểm C1–C9 tính từ đây.
  - TRẠNG THÁI (testnet_trades): 1 dòng cho mỗi (ví, tín hiệu), sửa được, để
    vòng chạy và đối soát tra nhanh. Mọi lần chuyển trạng thái đi kèm ít nhất 1
    event, nên trạng thái dựng lại được từ events.

Trình tự cho một tín hiệu (chống vào lệnh trùng khi bot chết giữa chừng):
  1. `record_decision`: event `decision` (đầu vào đầy đủ của rules.decide +
     quyết định) VÀ dòng trades (skip → `skipped`; enter → `opening`) trong CÙNG
     một transaction. Khoá duy nhất (wallet_id, signal_id) làm tín hiệu đã quyết
     thì không quyết lại được (IntegrityError, không im lặng).
  2. Gửi lệnh (engine.open_position, idempotent theo clientOrderId).
  3. `record_open_result`: events của engine + chuyển `opening` → trạng thái
     mới. Chỉ chuyển từ `opening`; dòng ở trạng thái khác → raise.
  Chết giữa 1 và 3 → dòng kẹt ở `opening` → `opening_trades` trả lại để chạy
  lại bước 2 với ĐÚNG đầu vào và quyết định đã ghi (không quyết lại).

Mọi hàm nhận AsyncSession và tự commit (một hàm = một transaction), giống
bot/db.py. Không gọi mạng.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Iterable, Optional

from sqlalchemy import and_, exists, func, insert, select, update

from data_pipeline.models import (
    BOT_HEARTBEAT_TRADER,
    Advisory,
    BotHeartbeat,
    SignalLog,
    TraderBalanceSnapshot,
    TraderEvent,
    TraderTrade,
    TraderWallet,
)
from trader import engine
from trader.exchange import Balance
from trader.rules import ENTER, SKIP, Decision, DecisionInput, SignalIn

OPENING = "opening"
SKIPPED = "skipped"
CLOSED = "closed"
ABORTED = "aborted"
EV_AUTOTRADE_ON = "autotrade_on"
EV_AUTOTRADE_OFF = "autotrade_off"
# Vị thế còn trên sàn theo DB (đối soát duyệt những dòng này).
LIVE_STATUSES = (OPENING, engine.OPEN, engine.OPEN_NO_TP, engine.NAKED)

# engine.OpenResult.status → (status DB, exit_reason). Đóng khẩn cấp đã là đóng.
_RESULT_STATUS = {
    engine.OPEN: (engine.OPEN, None),
    engine.OPEN_NO_TP: (engine.OPEN_NO_TP, None),
    engine.NAKED: (engine.NAKED, None),
    engine.EMERGENCY_CLOSED: (CLOSED, "khan_cap_sl_loi"),
}

EV_DECISION = "decision"


def ts_to_naive_utc(ts: float) -> datetime:
    """time.time() → datetime naive UTC (quy ước cột TIMESTAMP của repo)."""
    return datetime.fromtimestamp(ts, tz=timezone.utc).replace(tzinfo=None)


@dataclass(frozen=True)
class PendingSignal:
    """Tín hiệu qua bộ lọc push mà ví chưa có quyết định."""

    advisory_id: int
    signal: SignalIn


async def undecided_signals(
    session,
    wallet_id: int,
    strategy_version: str,
    since_as_of: datetime,
    limit: int = 50,
) -> list[PendingSignal]:
    """Tín hiệu NGƯỜI DÙNG ĐƯỢC GỬI (bot/push.py: có advisory, đúng version,
    should_trade) với as_of ≥ since_as_of, chưa có dòng testnet_trades cho ví.

    KHÔNG lọc tuổi ở đây: tín hiệu cũ hơn 2 giờ vẫn trả về để rules.decide ghi
    `qua_han`. Nhờ vậy mọi tín hiệu trong khoảng bật auto-trade đều có đúng 1
    quyết định (kiểm C1), kể cả khi trader chết vài giờ.
    """
    if since_as_of.tzinfo is not None:
        raise ValueError("since_as_of phải là naive UTC")
    decided = exists().where(
        and_(TraderTrade.wallet_id == wallet_id, TraderTrade.signal_id == SignalLog.id)
    )
    res = await session.execute(
        select(Advisory.id, SignalLog)
        .join(SignalLog, SignalLog.id == Advisory.signal_id)
        .where(
            SignalLog.strategy_version == strategy_version,
            SignalLog.should_trade.is_(True),
            SignalLog.as_of >= since_as_of,
            ~decided,
        )
        .order_by(Advisory.id)
        .limit(limit)
    )
    out = []
    for adv_id, sig in res.all():
        out.append(
            PendingSignal(
                advisory_id=adv_id,
                signal=SignalIn(
                    signal_id=sig.id,
                    coin=sig.coin,
                    direction=sig.direction,
                    entry_price=sig.entry_price,
                    stop_loss=sig.stop_loss,
                    take_profit=sig.take_profit,
                    as_of=sig.as_of,
                ),
            )
        )
    return out


async def record_decision(
    session,
    wallet_id: int,
    inp: DecisionInput,
    decision: Decision,
    *,
    ts: Optional[float] = None,
) -> int:
    """Ghi event `decision` + dòng trades trong 1 transaction. Trả id dòng trades.

    Tín hiệu đã quyết trên ví này → IntegrityError (uq_testnet_trades_wallet_signal)
    và KHÔNG ghi gì (rollback cả event)."""
    if decision.action not in (ENTER, SKIP):
        raise ValueError(f"action lạ: {decision.action!r}")
    ts = time.time() if ts is None else ts
    sig = inp.signal
    row = dict(
        wallet_id=wallet_id,
        signal_id=sig.signal_id,
        trader_version=inp.trader_version,
        symbol=sig.coin,
        decision=decision.action,
        created_ts=ts,
        updated_ts=ts,
    )
    if decision.action == SKIP:
        row.update(status=SKIPPED, skip_reason=decision.reason)
    else:
        row.update(
            status=OPENING,
            side=decision.side,
            qty=decision.qty,
            sl_trigger=decision.sl_trigger,
            tp_trigger=decision.tp_trigger,
        )
    try:
        await session.execute(
            insert(TraderEvent).values(
                wallet_id=wallet_id,
                signal_id=sig.signal_id,
                trader_version=inp.trader_version,
                kind=EV_DECISION,
                ts=ts,
                data={
                    "input": inp.to_json_dict(),
                    "decision": decision.to_json_dict(),
                },
            )
        )
        trade_id = (
            await session.execute(
                insert(TraderTrade).values(**row).returning(TraderTrade.id)
            )
        ).scalar_one()
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    return trade_id


async def record_events(
    session,
    wallet_id: int,
    signal_id: Optional[int],
    trader_version: str,
    events: Iterable[engine.Event],
) -> int:
    """Chỉ INSERT events (không đổi trạng thái). Trả số event đã ghi."""
    rows = [
        dict(
            wallet_id=wallet_id,
            signal_id=signal_id,
            trader_version=trader_version,
            kind=e.kind,
            ts=e.ts,
            data=e.data,
        )
        for e in events
    ]
    if rows:
        await session.execute(insert(TraderEvent), rows)
        await session.commit()
    return len(rows)


async def record_open_result(
    session,
    wallet_id: int,
    signal_id: int,
    trader_version: str,
    result: engine.OpenResult,
) -> str:
    """Events của engine + chuyển trades `opening` → trạng thái theo result.
    Trả status DB mới. Dòng không ở `opening` → RuntimeError, không ghi gì."""
    if result.status not in _RESULT_STATUS:
        raise ValueError(f"status engine lạ: {result.status!r}")
    status, exit_reason = _RESULT_STATUS[result.status]
    t = {e.kind: e.ts for e in result.events}
    if "entry_filled" not in t:
        raise ValueError("OpenResult thiếu event entry_filled")
    now = time.time()
    values = dict(
        status=status,
        entry_avg_price=result.entry.avg_price,
        opened_at=ts_to_naive_utc(t["entry_filled"]),
        updated_ts=now,
    )
    if exit_reason is not None:
        if "emergency_closed" not in t:
            raise ValueError("EMERGENCY_CLOSED mà thiếu event emergency_closed")
        # Response New Order không có avgPrice (exchange.py) → 0 = chưa biết;
        # để NULL, không ghi 0 như thể giá thật.
        px = result.close.avg_price if result.close is not None else Decimal(0)
        values.update(
            exit_reason=exit_reason,
            closed_at=ts_to_naive_utc(t["emergency_closed"]),
            exit_avg_price=px if px > 0 else None,
        )
    rows = [
        dict(
            wallet_id=wallet_id,
            signal_id=signal_id,
            trader_version=trader_version,
            kind=e.kind,
            ts=e.ts,
            data=e.data,
        )
        for e in result.events
    ]
    try:
        upd = await session.execute(
            update(TraderTrade)
            .where(
                TraderTrade.wallet_id == wallet_id,
                TraderTrade.signal_id == signal_id,
                TraderTrade.status == OPENING,
            )
            .values(**values)
        )
        if upd.rowcount != 1:
            raise RuntimeError(
                f"ví {wallet_id} tín hiệu {signal_id}: không có dòng trades ở "
                f"'{OPENING}' để chuyển sang '{status}' (rowcount={upd.rowcount})"
            )
        if rows:
            await session.execute(insert(TraderEvent), rows)
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    return status


@dataclass(frozen=True)
class OpeningTrade:
    inp: DecisionInput
    decision: Decision
    decided_ts: float  # ts của event decision: gốc của cửa sổ thử lại


async def opening_trades(session, wallet_id: int) -> list[OpeningTrade]:
    """Dòng kẹt ở `opening` (bot chết / OpenAborted giữa lúc mở) + ĐÚNG đầu
    vào/quyết định đã ghi, để chạy lại open_position mà không quyết lại."""
    res = await session.execute(
        select(TraderEvent.data, TraderEvent.ts)
        .join(
            TraderTrade,
            and_(
                TraderTrade.wallet_id == TraderEvent.wallet_id,
                TraderTrade.signal_id == TraderEvent.signal_id,
            ),
        )
        .where(
            TraderTrade.wallet_id == wallet_id,
            TraderTrade.status == OPENING,
            TraderEvent.kind == EV_DECISION,
        )
        .order_by(TraderTrade.id)
    )
    return [
        OpeningTrade(
            DecisionInput.from_json_dict(data["input"]),
            Decision.from_json_dict(data["decision"]),
            ts,
        )
        for data, ts in res.all()
    ]


async def abandon_opening(
    session,
    wallet_id: int,
    signal_id: int,
    trader_version: str,
    events: Iterable[engine.Event],
) -> None:
    """opening → aborted (entry không khớp sau cửa sổ thử lại) + events."""
    await _transition(
        session,
        wallet_id,
        signal_id,
        trader_version,
        OPENING,
        {"status": ABORTED},
        events,
    )


def decision_from_json_dict(d: dict) -> Decision:
    return Decision.from_json_dict(d)


@dataclass(frozen=True)
class LiveTrade:
    """Một dòng trades còn vị thế theo DB, kèm as_of của tín hiệu (mốc 72 giờ
    tính từ as_of, giống agent/evaluator.py, để so được với kết cục "giấy")."""

    wallet_id: int
    signal_id: int
    trader_version: str
    symbol: str
    status: str
    side: str
    qty: Decimal
    sl_trigger: Decimal
    tp_trigger: Decimal
    as_of: datetime
    opened_at: Optional[datetime]
    closed_at: Optional[datetime]


async def live_trades(session, wallet_id: int) -> list[LiveTrade]:
    """Dòng mà DB cho là còn vị thế trên sàn (đối soát duyệt)."""
    res = await session.execute(
        select(TraderTrade, SignalLog.as_of)
        .join(SignalLog, SignalLog.id == TraderTrade.signal_id)
        .where(
            TraderTrade.wallet_id == wallet_id, TraderTrade.status.in_(LIVE_STATUSES)
        )
        .order_by(TraderTrade.id)
    )
    return [
        LiveTrade(
            wallet_id=t.wallet_id,
            signal_id=t.signal_id,
            trader_version=t.trader_version,
            symbol=t.symbol,
            status=t.status,
            side=t.side,
            qty=t.qty,
            sl_trigger=t.sl_trigger,
            tp_trigger=t.tp_trigger,
            as_of=as_of,
            opened_at=t.opened_at,
            closed_at=t.closed_at,
        )
        for t, as_of in res.all()
    ]


async def apply_trade_update(
    session,
    wallet_id: int,
    signal_id: int,
    trader_version: str,
    from_status: str,
    values: dict,
    events: Iterable[engine.Event],
) -> None:
    """Chuyển trạng thái 1 dòng trades (CHỈ khi đang ở from_status) + ghi events,
    cùng transaction. Dòng đã đổi trạng thái bởi ai khác → RuntimeError."""
    if from_status not in LIVE_STATUSES or from_status == OPENING:
        raise ValueError(f"đối soát không chuyển từ trạng thái {from_status!r}")
    await _transition(
        session, wallet_id, signal_id, trader_version, from_status, values, events
    )


async def _transition(
    session, wallet_id, signal_id, trader_version, from_status, values, events
) -> None:
    rows = [
        dict(
            wallet_id=wallet_id,
            signal_id=signal_id,
            trader_version=trader_version,
            kind=e.kind,
            ts=e.ts,
            data=e.data,
        )
        for e in events
    ]
    try:
        upd = await session.execute(
            update(TraderTrade)
            .where(
                TraderTrade.wallet_id == wallet_id,
                TraderTrade.signal_id == signal_id,
                TraderTrade.status == from_status,
            )
            .values(updated_ts=time.time(), **values)
        )
        if upd.rowcount != 1:
            raise RuntimeError(
                f"ví {wallet_id} tín hiệu {signal_id}: không còn ở '{from_status}' "
                f"(rowcount={upd.rowcount})"
            )
        if rows:
            await session.execute(insert(TraderEvent), rows)
        await session.commit()
    except Exception:
        await session.rollback()
        raise


# ---------------------------------------------------------------- ví


async def add_wallet(
    session,
    *,
    name: str,
    api_key_enc: str,
    private_key_enc: str,
    key_tail: str,
    is_public: bool,
    created_at: datetime,
) -> int:
    """Ví mới luôn TẮT auto-trade (bật riêng qua set_autotrade để có event mốc)."""
    try:
        wid = (
            await session.execute(
                insert(TraderWallet)
                .values(
                    name=name,
                    api_key_enc=api_key_enc,
                    private_key_enc=private_key_enc,
                    key_tail=key_tail,
                    is_public=is_public,
                    autotrade=False,
                    created_at=created_at,
                )
                .returning(TraderWallet.id)
            )
        ).scalar_one()
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    return wid


@dataclass(frozen=True)
class WalletBrief:
    """Ví KHÔNG kèm key đã mã hoá. Bot (/vi_ds, /autotrade, /laiLo) và
    publisher chỉ dùng dạng này: ở prod, role bot_rw được cấp quyền theo CỘT
    (đúng các cột dưới đây), nên truy vấn `select(TraderWallet)` (mọi cột) từ
    bot sẽ bị Postgres từ chối thay vì lặng lẽ kéo key về."""

    id: int
    name: str
    key_tail: str
    is_public: bool
    autotrade: bool
    disabled_reason: Optional[str]


_BRIEF_COLS = (
    TraderWallet.id,
    TraderWallet.name,
    TraderWallet.key_tail,
    TraderWallet.is_public,
    TraderWallet.autotrade,
    TraderWallet.disabled_reason,
)


async def wallet_briefs(session) -> list[WalletBrief]:
    res = await session.execute(select(*_BRIEF_COLS).order_by(TraderWallet.id))
    return [WalletBrief(*r) for r in res.all()]


async def wallet_brief(session, name: str) -> WalletBrief:
    r = (
        await session.execute(select(*_BRIEF_COLS).where(TraderWallet.name == name))
    ).one_or_none()
    if r is None:
        raise LookupError(f"không có ví tên {name!r}")
    return WalletBrief(*r)


async def public_wallet(session) -> WalletBrief:
    r = (
        await session.execute(select(*_BRIEF_COLS).where(TraderWallet.is_public))
    ).one_or_none()
    if r is None:
        raise LookupError("chưa có ví công khai (trader.vi them --cong-khai)")
    return WalletBrief(*r)


async def toggle_autotrade(
    session, name: str, on: bool, *, reason: str, trader_version: str
) -> str:
    """Bật/tắt theo tên (CLI `trader.vi` và lệnh bot `/autotrade` dùng chung).
    Bật ví đang bật: KHÔNG ghi event (mốc C1 giữ nguyên). Tên sai → LookupError."""
    w = await wallet_brief(session, name)
    if on and w.autotrade:
        return f"ví {name} đã bật sẵn (không ghi event mới, mốc C1 giữ nguyên)"
    await set_autotrade(session, w.id, on, reason=reason, trader_version=trader_version)
    return f"ví {name}: auto-trade {'BẬT' if on else 'TẮT'}"


async def wallets_to_run(session) -> list[TraderWallet]:
    """Ví bật auto-trade, HOẶC còn dòng sống: tắt auto-trade không đóng vị thế
    (file 19 §6), nên vẫn phải đối soát tới khi vị thế kết thúc."""
    has_live = exists().where(
        and_(
            TraderTrade.wallet_id == TraderWallet.id,
            TraderTrade.status.in_(LIVE_STATUSES),
        )
    )
    res = await session.execute(
        select(TraderWallet)
        .where((TraderWallet.autotrade.is_(True)) | has_live)
        .order_by(TraderWallet.id)
    )
    return list(res.scalars())


async def set_autotrade(
    session,
    wallet_id: int,
    on: bool,
    *,
    reason: str,
    trader_version: str,
    ts: Optional[float] = None,
) -> None:
    """Bật/tắt + event autotrade_on/off (mốc C1) trong cùng transaction."""
    ts = time.time() if ts is None else ts
    try:
        upd = await session.execute(
            update(TraderWallet)
            .where(TraderWallet.id == wallet_id)
            .values(autotrade=on, disabled_reason=None if on else reason)
        )
        if upd.rowcount != 1:
            raise RuntimeError(f"không có ví id={wallet_id}")
        await session.execute(
            insert(TraderEvent).values(
                wallet_id=wallet_id,
                signal_id=None,
                trader_version=trader_version,
                kind=EV_AUTOTRADE_ON if on else EV_AUTOTRADE_OFF,
                ts=ts,
                data={"reason": reason},
            )
        )
        await session.commit()
    except Exception:
        await session.rollback()
        raise


async def autotrade_since(session, wallet_id: int) -> datetime:
    """Mốc C1: lần bật auto-trade gần nhất (naive UTC). Ví bật mà không có event
    bật → RuntimeError (bật bằng UPDATE tay, không qua set_autotrade): không
    lấy mặc định, vì mốc sai làm C1 đếm sai."""
    ts = (
        await session.execute(
            select(TraderEvent.ts)
            .where(
                TraderEvent.wallet_id == wallet_id, TraderEvent.kind == EV_AUTOTRADE_ON
            )
            .order_by(TraderEvent.ts.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if ts is None:
        raise RuntimeError(
            f"ví {wallet_id}: không có event {EV_AUTOTRADE_ON} (bật bằng trader.vi)"
        )
    return ts_to_naive_utc(ts)


async def record_balance(
    session,
    wallet_id: int,
    bal: Balance,
    unrealized_pnl: Decimal,
    *,
    ts: Optional[float] = None,
) -> None:
    await session.execute(
        insert(TraderBalanceSnapshot).values(
            wallet_id=wallet_id,
            ts=time.time() if ts is None else ts,
            wallet_balance=bal.wallet,
            available_balance=bal.available,
            unrealized_pnl=unrealized_pnl,
        )
    )
    await session.commit()


async def last_snapshot_ts(session, wallet_id: int) -> Optional[float]:
    return (
        await session.execute(
            select(func.max(TraderBalanceSnapshot.ts)).where(
                TraderBalanceSnapshot.wallet_id == wallet_id
            )
        )
    ).scalar_one()


async def record_heartbeat(
    session, *, started_at: datetime, now: datetime, error: Optional[str]
) -> None:
    """Nhịp vòng trader (bot_heartbeat, dòng BOT_HEARTBEAT_TRADER): error=None là
    vòng chạy hết không lỗi. CHỈ tên lớp lỗi. last_error = lỗi của vòng GẦN NHẤT:
    vòng ok xoá nó (trước 2026-12-26 không xoá → `ExchangeUnknown` từ nhiều ngày
    trước vẫn nằm đó, status.json công khai mang theo). Khác bot/db.py (bot vẫn
    giữ lỗi cũ; chưa đổi vì phải deploy bot riêng). Lỗi cũ: xem log trader."""
    row = await session.get(BotHeartbeat, BOT_HEARTBEAT_TRADER)
    if row is None:
        row = BotHeartbeat(name=BOT_HEARTBEAT_TRADER, failed_sends=0)
        session.add(row)
    row.started_at = started_at
    row.beat_at = now
    if error is None:
        row.last_ok_at = now
        row.last_error = None
    else:
        row.last_error = error[:100]
    await session.commit()


async def events_for(session, wallet_id: int, signal_id: int) -> list[TraderEvent]:
    res = await session.execute(
        select(TraderEvent)
        .where(TraderEvent.wallet_id == wallet_id, TraderEvent.signal_id == signal_id)
        .order_by(TraderEvent.ts, TraderEvent.id)
    )
    return list(res.scalars())
