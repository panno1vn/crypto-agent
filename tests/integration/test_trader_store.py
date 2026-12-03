"""trader/store.py trên Postgres thật (create_all) + sàn giả cho engine.

Điều phải giữ:
  - Tín hiệu người dùng được gửi (bộ lọc push) mà ví chưa quyết → có trong
    undecided_signals, kể cả khi đã quá 2 giờ (để ghi `qua_han`, kiểm C1).
  - Quyết định ghi event + dòng trades NGUYÊN TỬ; quyết lại → lỗi, không ghi gì.
  - Bản ghi decision chạy lại rules.decide ra đúng quyết định cũ (nền của C2).
  - Chỉ chuyển trạng thái từ `opening`; bot chết giữa chừng → opening_trades
    trả ĐÚNG đầu vào/quyết định đã ghi.
"""

import time
from datetime import datetime, timedelta
from decimal import Decimal as D
from itertools import count

import pytest
from sqlalchemy import func, insert, select
from sqlalchemy.exc import IntegrityError

from data_pipeline import models as M
from trader import engine as E
from trader import exchange as X
from trader import rules as R
from trader import store as S

AS_OF = datetime(2026, 12, 3, 10, 0)
NOW = AS_OF + timedelta(minutes=5)
FILT = R.SymbolFilters(D("0.01"), D("0.01"), D("0.01"), D("5"))
T0 = 1_764_756_000  # 2025-12-03 10:00 UTC: đồng hồ giả của engine


async def _signal(
    s,
    *,
    coin="SOLUSDT",
    as_of=AS_OF,
    version="v1.0",
    should_trade=True,
    advisory=True,
) -> int:
    trade = (
        dict(
            direction="short",
            entry_price=D("100"),
            stop_loss=D("102"),
            take_profit=D("96"),
            rr_ratio=D("2"),
            risk_level="medium",
        )
        if should_trade
        else dict(direction="neutral")
    )
    sid = (
        await s.execute(
            insert(M.SignalLog)
            .values(
                as_of=as_of,
                coin=coin,
                strategy_version=version,
                strategy_hash="a" * 64,
                code_version="6b0a3c9",
                confidence=D("0.85"),
                should_trade=should_trade,
                technical_score=D("0.9"),
                sentiment_available=False,
                news_status="no_data",
                inputs={},
                created_ts=time.time(),
                **trade,
            )
            .returning(M.SignalLog.id)
        )
    ).scalar_one()
    if advisory:
        await s.execute(
            insert(M.Advisory).values(
                signal_id=sid,
                message="m",
                explanation_status="ok",
                model="x",
                prompt_sha256="b" * 64,
                news_ids=[],
                created_ts=time.time(),
            )
        )
    await s.commit()
    return sid


async def _wallet(s, name="cong-khai", is_public=True) -> int:
    wid = (
        await s.execute(
            insert(M.TraderWallet)
            .values(
                name=name,
                api_key_enc="gAAAA-token-gia",
                private_key_enc="gAAAA-token-gia",
                key_tail="ZD6J",
                is_public=is_public,
                autotrade=True,
                created_at=AS_OF,
            )
            .returning(M.TraderWallet.id)
        )
    ).scalar_one()
    await s.commit()
    return wid


def _input(sig: R.SignalIn, now=NOW, open_coins=frozenset()) -> R.DecisionInput:
    return R.DecisionInput(sig, now, D("100"), D("1000"), D("1000"), open_coins, FILT)


def _fx():
    return X.FakeExchange(
        marks={"SOLUSDT": D("100")}, filters_by_symbol={"SOLUSDT": FILT}
    )


def _open(fx, wid, inp, dec, **kw):
    ticks = count(T0, 1)  # +1 s mỗi lần gọi
    return E.open_position(
        fx, wid, inp, dec, clock=lambda: float(next(ticks)), sleep=lambda s: None, **kw
    )


async def _count(s, model) -> int:
    return (await s.execute(select(func.count()).select_from(model))).scalar_one()


async def _trade(s, wid, sid) -> M.TraderTrade:
    return (
        await s.execute(
            select(M.TraderTrade).where(
                M.TraderTrade.wallet_id == wid, M.TraderTrade.signal_id == sid
            )
        )
    ).scalar_one()


@pytest.mark.asyncio
async def test_undecided_dung_bo_loc_push(db_session):
    wid = await _wallet(db_session)
    ok = await _signal(db_session)
    cu = await _signal(db_session, coin="BTCUSDT", as_of=AS_OF - timedelta(hours=5))
    await _signal(db_session, coin="ETHUSDT", advisory=False)  # chưa gửi người dùng
    await _signal(db_session, coin="BNBUSDT", version="v0.9")
    await _signal(db_session, coin="XRPUSDT", should_trade=False)
    truoc_moc = await _signal(
        db_session, coin="ADAUSDT", as_of=AS_OF - timedelta(days=2)
    )

    got = await S.undecided_signals(
        db_session, wid, "v1.0", since_as_of=AS_OF - timedelta(days=1)
    )
    ids = [p.signal.signal_id for p in got]
    # Tín hiệu cũ 5 giờ VẪN trả về: rules.decide sẽ ghi qua_han (C1 không sót)
    assert ids == [ok, cu]
    assert truoc_moc not in ids
    p = got[0].signal
    assert (p.direction, p.stop_loss, p.take_profit) == ("short", D("102"), D("96"))
    assert isinstance(p.entry_price, D)


@pytest.mark.asyncio
async def test_undecided_bo_tin_hieu_da_quyet_chi_tren_vi_do(db_session):
    w1 = await _wallet(db_session)
    w2 = await _wallet(db_session, "thu", is_public=False)
    sid = await _signal(db_session)
    sig = (await S.undecided_signals(db_session, w1, "v1.0", AS_OF))[0].signal
    inp = _input(sig)
    await S.record_decision(db_session, w1, inp, R.decide(inp))

    assert await S.undecided_signals(db_session, w1, "v1.0", AS_OF) == []
    assert [
        p.signal.signal_id
        for p in await S.undecided_signals(db_session, w2, "v1.0", AS_OF)
    ] == [sid]


@pytest.mark.asyncio
async def test_undecided_tu_choi_moc_co_tz(db_session):
    from datetime import timezone

    with pytest.raises(ValueError, match="naive"):
        await S.undecided_signals(
            db_session, 1, "v1.0", AS_OF.replace(tzinfo=timezone.utc)
        )


@pytest.mark.asyncio
async def test_skip_ghi_ly_do_va_ban_ghi_chay_lai_ra_cung_quyet_dinh(db_session):
    wid = await _wallet(db_session)
    await _signal(db_session)
    sig = (await S.undecided_signals(db_session, wid, "v1.0", AS_OF))[0].signal
    inp = _input(sig, now=AS_OF + timedelta(hours=3))  # quá 2 giờ
    dec = R.decide(inp)
    assert dec.reason == R.QUA_HAN

    await S.record_decision(db_session, wid, inp, dec)

    t = await _trade(db_session, wid, sig.signal_id)
    assert (t.decision, t.status, t.skip_reason) == ("skip", "skipped", "qua_han")
    assert t.side is None and t.qty is None
    (ev,) = await S.events_for(db_session, wid, sig.signal_id)
    assert ev.kind == S.EV_DECISION
    # Đọc lại từ JSONB → chạy lại luật → cùng quyết định (nền của C2)
    replay = R.decide(R.DecisionInput.from_json_dict(ev.data["input"]))
    assert replay == dec == S.decision_from_json_dict(ev.data["decision"])


@pytest.mark.asyncio
async def test_enter_ghi_opening_dung_gia_tri(db_session):
    wid = await _wallet(db_session)
    await _signal(db_session)
    sig = (await S.undecided_signals(db_session, wid, "v1.0", AS_OF))[0].signal
    inp = _input(sig)
    dec = R.decide(inp)
    assert dec.action == R.ENTER

    await S.record_decision(db_session, wid, inp, dec, ts=1000.0)

    t = await _trade(db_session, wid, sig.signal_id)
    assert (t.decision, t.status, t.side) == ("enter", "opening", "SELL")
    assert (t.qty, t.sl_trigger, t.tp_trigger) == (dec.qty, D("102"), D("96"))
    assert t.skip_reason is None and t.opened_at is None
    assert (t.created_ts, t.updated_ts) == (1000.0, 1000.0)


@pytest.mark.asyncio
async def test_quyet_lai_bi_chan_va_khong_ghi_event_thua(db_session):
    wid = await _wallet(db_session)
    await _signal(db_session)
    sig = (await S.undecided_signals(db_session, wid, "v1.0", AS_OF))[0].signal
    inp = _input(sig)
    await S.record_decision(db_session, wid, inp, R.decide(inp))

    with pytest.raises(IntegrityError, match="uq_testnet_trades_wallet_signal"):
        await S.record_decision(db_session, wid, inp, R.decide(inp))
    # event decision thứ 2 phải bị rollback cùng dòng trades
    assert await _count(db_session, M.TraderEvent) == 1
    assert await _count(db_session, M.TraderTrade) == 1


@pytest.mark.asyncio
async def test_mo_thanh_cong_chuyen_open_va_ghi_du_event(db_session):
    wid = await _wallet(db_session)
    await _signal(db_session)
    sig = (await S.undecided_signals(db_session, wid, "v1.0", AS_OF))[0].signal
    inp = _input(sig)
    dec = R.decide(inp)
    # quyết định xảy ra TRƯỚC đồng hồ giả của engine (events_for sắp theo ts)
    await S.record_decision(db_session, wid, inp, dec, ts=T0 - 1)

    res = _open(_fx(), wid, inp, dec)
    st = await S.record_open_result(db_session, wid, sig.signal_id, "t1", res)

    assert st == E.OPEN
    t = await _trade(db_session, wid, sig.signal_id)
    assert t.status == "open" and t.entry_avg_price == D("100")
    filled_ts = next(e.ts for e in res.events if e.kind == "entry_filled")
    assert t.opened_at == S.ts_to_naive_utc(filled_ts)
    assert t.opened_at.tzinfo is None
    kinds = [e.kind for e in await S.events_for(db_session, wid, sig.signal_id)]
    assert kinds[0] == S.EV_DECISION
    assert kinds[1:] == [e.kind for e in res.events]
    assert (await S.live_trades(db_session, wid))[0].signal_id == sig.signal_id


@pytest.mark.asyncio
async def test_chi_chuyen_tu_opening(db_session):
    wid = await _wallet(db_session)
    await _signal(db_session)
    sig = (await S.undecided_signals(db_session, wid, "v1.0", AS_OF))[0].signal
    inp = _input(sig)
    dec = R.decide(inp)
    await S.record_decision(db_session, wid, inp, dec)
    res = _open(_fx(), wid, inp, dec)
    await S.record_open_result(db_session, wid, sig.signal_id, "t1", res)
    n = await _count(db_session, M.TraderEvent)

    with pytest.raises(RuntimeError, match="opening"):
        await S.record_open_result(db_session, wid, sig.signal_id, "t1", res)
    assert await _count(db_session, M.TraderEvent) == n  # không ghi event thừa


@pytest.mark.asyncio
async def test_sl_loi_dong_khan_cap_thanh_closed(db_session):
    wid = await _wallet(db_session)
    await _signal(db_session)
    sig = (await S.undecided_signals(db_session, wid, "v1.0", AS_OF))[0].signal
    inp = _input(sig)
    dec = R.decide(inp)
    await S.record_decision(db_session, wid, inp, dec)
    fx = _fx()
    fx.fail("place_close_algo", -1001, times=3)

    res = _open(fx, wid, inp, dec)
    assert res.status == E.EMERGENCY_CLOSED
    st = await S.record_open_result(db_session, wid, sig.signal_id, "t1", res)

    assert st == "closed"
    t = await _trade(db_session, wid, sig.signal_id)
    assert (t.exit_reason, t.exit_avg_price) == ("khan_cap_sl_loi", D("100"))
    closed_ts = next(e.ts for e in res.events if e.kind == "emergency_closed")
    assert t.closed_at == S.ts_to_naive_utc(closed_ts)
    assert await S.live_trades(db_session, wid) == []


@pytest.mark.asyncio
async def test_naked_van_la_vi_the_song(db_session):
    wid = await _wallet(db_session)
    await _signal(db_session)
    sig = (await S.undecided_signals(db_session, wid, "v1.0", AS_OF))[0].signal
    inp = _input(sig)
    dec = R.decide(inp)
    await S.record_decision(db_session, wid, inp, dec)
    fx = _fx()
    fx.fail("place_close_algo", -1001, times=3)
    orig = fx.market_order  # entry khớp; chỉ lệnh đóng khẩn cấp (reduceOnly) lỗi

    def mo(symbol, side, qty, client_id, reduce_only=False):
        if reduce_only:
            raise X.ExchangeError(-1001, "giả lập mất kết nối")
        return orig(symbol, side, qty, client_id, reduce_only)

    fx.market_order = mo
    res = _open(fx, wid, inp, dec)
    assert res.status == E.NAKED

    assert await S.record_open_result(db_session, wid, sig.signal_id, "t1", res) == (
        "naked"
    )
    (live,) = await S.live_trades(db_session, wid)
    assert live.status == "naked" and live.closed_at is None


@pytest.mark.asyncio
async def test_opening_trades_tra_dung_dau_vao_da_ghi(db_session):
    wid = await _wallet(db_session)
    await _signal(db_session)
    await _signal(db_session, coin="BTCUSDT")
    pend = await S.undecided_signals(db_session, wid, "v1.0", AS_OF)
    inp0 = _input(pend[0].signal)
    dec0 = R.decide(inp0)
    await S.record_decision(db_session, wid, inp0, dec0, ts=1234.5)  # chết sau bước này
    inp1 = _input(pend[1].signal, now=AS_OF + timedelta(hours=3))
    await S.record_decision(db_session, wid, inp1, R.decide(inp1))  # skip

    got = await S.opening_trades(db_session, wid)

    assert got == [S.OpeningTrade(inp0, dec0, 1234.5)]
    # chạy lại bằng đúng bản ghi → mở được, chuyển trạng thái
    res = _open(_fx(), wid, got[0].inp, got[0].decision)
    await S.record_open_result(db_session, wid, inp0.signal.signal_id, "t1", res)
    assert await S.opening_trades(db_session, wid) == []


@pytest.mark.asyncio
async def test_record_events_va_balance_chi_insert(db_session):
    wid = await _wallet(db_session)
    n = await S.record_events(
        db_session, wid, None, "t1", [E.Event(1.0, "reconcile_ok", {"n": "0"})]
    )
    assert n == 1
    assert await S.record_events(db_session, wid, None, "t1", []) == 0
    await S.record_balance(
        db_session, wid, X.Balance(D("5000.5"), D("4900")), D("-1.25"), ts=2.0
    )
    snap = (await db_session.execute(select(M.TraderBalanceSnapshot))).scalar_one()
    assert (snap.wallet_balance, snap.available_balance, snap.unrealized_pnl) == (
        D("5000.5"),
        D("4900"),
        D("-1.25"),
    )


@pytest.mark.asyncio
async def test_gia_dong_khan_cap_chua_biet_thi_null_khong_ghi_0(db_session):
    """Response New Order của Binance không có avgPrice → OrderState.avg_price=0.
    Ghi 0 vào exit_avg_price là bịa giá; phải NULL (đối soát tra sau)."""
    from dataclasses import replace

    wid = await _wallet(db_session)
    await _signal(db_session)
    sig = (await S.undecided_signals(db_session, wid, "v1.0", AS_OF))[0].signal
    inp = _input(sig)
    dec = R.decide(inp)
    await S.record_decision(db_session, wid, inp, dec)
    fx = _fx()
    fx.fail("place_close_algo", -1001, times=3)
    res = _open(fx, wid, inp, dec)
    res.close = replace(res.close, avg_price=D("0"))

    await S.record_open_result(db_session, wid, sig.signal_id, "t1", res)

    t = await _trade(db_session, wid, sig.signal_id)
    assert t.status == "closed" and t.exit_avg_price is None


async def _opened(db_session):
    """Ví + tín hiệu + quyết định + mở trên sàn giả + ghi kết quả. Trả (wid, sig, fx)."""
    wid = await _wallet(db_session)
    await _signal(db_session)
    sig = (await S.undecided_signals(db_session, wid, "v1.0", AS_OF))[0].signal
    inp = _input(sig)
    dec = R.decide(inp)
    await S.record_decision(db_session, wid, inp, dec, ts=T0 - 1)
    fx = _fx()
    res = _open(fx, wid, inp, dec)
    await S.record_open_result(db_session, wid, sig.signal_id, "t1", res)
    return wid, sig, fx


@pytest.mark.asyncio
async def test_live_trades_kem_as_of_cua_tin_hieu(db_session):
    wid, sig, _ = await _opened(db_session)
    (lt,) = await S.live_trades(db_session, wid)
    assert (lt.as_of, lt.side, lt.qty, lt.status) == (AS_OF, "SELL", D("5"), "open")


@pytest.mark.asyncio
async def test_doi_soat_sl_khop_ghi_duoc_vao_db(db_session):
    from trader import reconcile as C

    wid, sig, fx = await _opened(db_session)
    fx.set_mark("SOLUSDT", D("102.5"))  # SL khớp trên sàn
    ticks = count(T0 + 3600, 1)
    rep = C.reconcile_wallet(
        fx, wid, await S.live_trades(db_session, wid), clock=lambda: float(next(ticks))
    )
    for u in rep.updates:
        await S.apply_trade_update(
            db_session,
            wid,
            u.signal_id,
            u.trader_version,
            u.from_status,
            u.values,
            u.events,
        )
    await S.record_events(db_session, wid, None, "t1", rep.wallet_events)

    t = await _trade(db_session, wid, sig.signal_id)
    assert (t.status, t.exit_reason) == ("closed", "sl")  # qua CHECK closed
    assert t.closed_at == datetime(2025, 12, 3, 11, 0)
    assert await S.live_trades(db_session, wid) == []
    ks = [e.kind for e in await S.events_for(db_session, wid, sig.signal_id)]
    assert ks[-2:] == ["reconcile_closed", "orphan_canceled"]


@pytest.mark.asyncio
async def test_apply_chi_tu_dung_trang_thai_cu(db_session):
    wid, sig, _ = await _opened(db_session)
    n = await _count(db_session, M.TraderEvent)
    ev = [E.Event(1.0, "x", {})]
    with pytest.raises(RuntimeError, match="không còn ở 'naked'"):
        await S.apply_trade_update(
            db_session, wid, sig.signal_id, "t1", "naked", {"status": "open"}, ev
        )
    assert await _count(db_session, M.TraderEvent) == n
    with pytest.raises(ValueError, match="opening"):
        await S.apply_trade_update(
            db_session, wid, sig.signal_id, "t1", "opening", {}, ev
        )
