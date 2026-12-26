"""trader/run.py: vòng chạy trên Postgres thật + sàn giả (mock được phép: sàn thật
cần mạng + key). Kiểm cả chuỗi: tín hiệu gửi người dùng → quyết định ghi TRƯỚC
khi gửi lệnh → vị thế + SL/TP trên sàn → đối soát → không trùng ở lượt sau."""

import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from data_pipeline import models as M
from trader import exchange as X
from trader import rules as R
from trader import run as RUN
from trader import store as S

AS_OF = datetime(2025, 12, 3, 9, 0)
T = AS_OF.replace(tzinfo=timezone.utc).timestamp() + 300  # 5 phút sau as_of
FILT = R.SymbolFilters(D("0.01"), D("0.01"), D("0.01"), D("5"))


class Clock:
    def __init__(self, t):
        self.t = float(t)

    def __call__(self):
        self.t += 0.01
        return self.t


@pytest.fixture
def sf(db_session):
    return async_sessionmaker(db_session.bind, expire_on_commit=False)


async def _signal(s, coin="SOLUSDT", as_of=AS_OF) -> int:
    sid = (
        await s.execute(
            insert(M.SignalLog)
            .values(
                as_of=as_of, coin=coin, strategy_version="v1.0", strategy_hash="a" * 64,
                code_version="x", direction="short", confidence=D("0.85"),
                should_trade=True, technical_score=D("0.9"), sentiment_available=False,
                news_status="no_data", entry_price=D("100"), stop_loss=D("102"),
                take_profit=D("96"), rr_ratio=D("2"), risk_level="medium", inputs={},
                created_ts=time.time(),
            )
            .returning(M.SignalLog.id)
        )
    ).scalar_one()  # fmt: skip
    await s.execute(
        insert(M.Advisory).values(
            signal_id=sid, message="m", explanation_status="ok", model="x",
            prompt_sha256="b" * 64, news_ids=[], created_ts=time.time(),
        )
    )  # fmt: skip
    await s.commit()
    return sid


async def _wallet(s, name="cong-khai", on=True, bat_luc=AS_OF - timedelta(hours=1)):
    wid = (
        await s.execute(
            insert(M.TraderWallet)
            .values(
                name=name, api_key_enc="x", private_key_enc="x", key_tail="ZD6J",
                is_public=name == "cong-khai", autotrade=False, created_at=AS_OF,
            )
            .returning(M.TraderWallet.id)
        )
    ).scalar_one()  # fmt: skip
    await s.commit()
    if on:
        ts = bat_luc.replace(tzinfo=timezone.utc).timestamp()
        await S.set_autotrade(s, wid, True, reason="test", trader_version="t1", ts=ts)
    return wid


def _fx():
    return X.FakeExchange(
        marks={"SOLUSDT": D("100"), "BTCUSDT": D("100")},
        filters_by_symbol={"SOLUSDT": FILT, "BTCUSDT": FILT},
    )


async def cycle(sf, fxs, clock, alerts, **kw):
    kw.setdefault("gate", RUN.TransientReadGate())
    return await RUN.run_once(
        sf,
        strategy_version="v1.0",
        make_exchange=lambda w: fxs[w.id],
        alert=lambda lvl, msg: alerts.append((lvl, msg)),
        clock=clock,
        sleep=lambda s: None,
        **kw,
    )


async def _trade(s, wid, sid):
    return (
        await s.execute(
            select(M.TraderTrade).where(
                M.TraderTrade.wallet_id == wid, M.TraderTrade.signal_id == sid
            )
        )
    ).scalar_one()


@pytest.mark.asyncio
async def test_tin_hieu_vao_lenh_va_luot_sau_khong_trung(db_session, sf):
    wid = await _wallet(db_session)
    sid = await _signal(db_session)
    fx, alerts, clock = _fx(), [], Clock(T)

    rep = await cycle(sf, {wid: fx}, clock, alerts)

    assert (rep.decisions, rep.entered, rep.errors) == (1, 1, [])
    t = await _trade(db_session, wid, sid)
    assert t.status == "open" and t.side == "SELL" and t.qty == D("5")
    assert fx.positions()["SOLUSDT"].amt == D("-5") and len(fx.open_algos()) == 2
    kinds = [e.kind for e in await S.events_for(db_session, wid, sid)]
    assert kinds[0] == "decision" and "sl_placed" in kinds and alerts == []

    rep2 = await cycle(sf, {wid: fx}, clock, alerts)
    assert rep2.decisions == 0 and fx.calls.count("market_order") == 1


@pytest.mark.asyncio
async def test_tin_hieu_cu_hon_2_gio_ghi_qua_han(db_session, sf):
    wid = await _wallet(db_session)
    sid = await _signal(db_session)
    await cycle(sf, {wid: _fx()}, Clock(T + 3 * 3600), [])
    t = await _trade(db_session, wid, sid)
    assert (t.status, t.skip_reason) == ("skipped", "qua_han")


@pytest.mark.asyncio
async def test_tin_hieu_truoc_luc_bat_khong_quyet(db_session, sf):
    wid = await _wallet(db_session, bat_luc=AS_OF + timedelta(minutes=1))
    await _signal(db_session)
    rep = await cycle(sf, {wid: _fx()}, Clock(T), [])
    assert rep.decisions == 0


@pytest.mark.asyncio
async def test_vi_tat_van_doi_soat_khong_quyet_moi(db_session, sf):
    wid = await _wallet(db_session)
    sid = await _signal(db_session)
    fx, clock = _fx(), Clock(T)
    await cycle(sf, {wid: fx}, clock, [])
    await S.set_autotrade(db_session, wid, False, reason="tay", trader_version="t1")
    await _signal(db_session, coin="BTCUSDT")

    fx.set_mark("SOLUSDT", D("102.5"))  # SL khớp khi ví đã tắt
    rep = await cycle(sf, {wid: fx}, clock, [])

    assert rep.decisions == 0
    t = await _trade(db_session, wid, sid)
    assert (t.status, t.exit_reason) == ("closed", "sl")  # vẫn được đối soát


@pytest.mark.asyncio
async def test_bat_ma_khong_co_event_bat_thi_bao_do(db_session, sf):
    wid = await _wallet(db_session, on=False)
    await db_session.execute(
        M.TraderWallet.__table__.update().values(autotrade=True)
    )  # bật bằng UPDATE tay
    await db_session.commit()
    await _signal(db_session)
    alerts = []
    rep = await cycle(sf, {wid: _fx()}, Clock(T), alerts)
    assert rep.decisions == 0 and rep.errors == ["cong-khai: RuntimeError"]
    assert alerts[0][0] == RUN.RED


@pytest.mark.asyncio
async def test_mo_dung_giua_chung_thu_lai_trong_cua_so(db_session, sf):
    wid = await _wallet(db_session)
    sid = await _signal(db_session)
    fx, alerts, clock = _fx(), [], Clock(T)
    fx.fail_unknown("market_order", times=2, applied=False)  # entry không tới sàn

    rep = await cycle(sf, {wid: fx}, clock, alerts, open_kw={"fill_polls": 1})
    assert rep.entered == 1 and (await _trade(db_session, wid, sid)).status == "opening"
    assert alerts and alerts[0][0] == RUN.YELLOW
    kinds = [e.kind for e in await S.events_for(db_session, wid, sid)]
    assert "entry_unknown" in kinds and "open_aborted" in kinds  # không mất bằng chứng

    clock.t += 60  # lần thử lại cũng dừng giữa chừng: KHÔNG báo thêm (chỉ log)
    await cycle(sf, {wid: fx}, clock, alerts, open_kw={"fill_polls": 1})
    assert (await _trade(db_session, wid, sid)).status == "opening"
    assert len(alerts) == 1
    clock.t += 60
    await cycle(sf, {wid: fx}, clock, alerts, open_kw={"fill_polls": 1})
    assert (await _trade(db_session, wid, sid)).status == "open"
    assert len(alerts) == 1
    assert fx.positions()["SOLUSDT"].amt == D("-5")


@pytest.mark.asyncio
async def test_qua_cua_so_ma_san_khong_co_lenh_thi_aborted(db_session, sf):
    wid = await _wallet(db_session)
    sid = await _signal(db_session)
    fx, alerts, clock = _fx(), [], Clock(T)
    fx.fail_unknown("market_order", applied=False)
    await cycle(sf, {wid: fx}, clock, alerts, open_kw={"fill_polls": 1})

    clock.t += RUN.OPEN_RETRY_WINDOW_S + 1
    rep = await cycle(sf, {wid: fx}, clock, alerts)

    assert rep.abandoned == 1
    t = await _trade(db_session, wid, sid)
    assert t.status == "aborted" and fx.positions() == {}
    assert "open_abandoned" in [
        e.kind for e in await S.events_for(db_session, wid, sid)
    ]


@pytest.mark.asyncio
async def test_naked_tu_tat_vi_va_dung_tin_hieu_con_lai(db_session, sf):
    wid = await _wallet(db_session)
    s1 = await _signal(db_session)
    s2 = await _signal(db_session, coin="BTCUSDT")
    fx, alerts = _fx(), []
    fx.fail("place_close_algo", -1001, times=3)
    real = fx.market_order

    def mo(symbol, side, qty, client_id, reduce_only=False):
        if reduce_only:
            raise X.ExchangeError(-1001, "giả lập")
        return real(symbol, side, qty, client_id, reduce_only)

    fx.market_order = mo
    rep = await cycle(sf, {wid: fx}, Clock(T), alerts)

    assert (await _trade(db_session, wid, s1)).status == "naked"
    w = (await db_session.execute(select(M.TraderWallet))).scalar_one()
    await db_session.refresh(w)
    assert w.autotrade is False and "naked" in w.disabled_reason
    assert rep.decisions == 1  # BTC KHÔNG được quyết sau khi ví tự tắt
    assert await S.undecided_signals(db_session, wid, "v1.0", AS_OF) != []
    assert s2 and any(lvl == RUN.RED and "TẮT ví" in m for lvl, m in alerts)


@pytest.mark.asyncio
async def test_mot_vi_loi_khong_chan_vi_khac(db_session, sf):
    w1 = await _wallet(db_session, "cong-khai")
    w2 = await _wallet(db_session, "thu")
    await _signal(db_session)

    def make(w):
        if w.id == w1:
            raise RuntimeError("giải mã lỗi")
        return fx2

    fx2, alerts = _fx(), []
    rep = await RUN.run_once(
        sf, strategy_version="v1.0", make_exchange=make,
        alert=lambda lvl, m: alerts.append((lvl, m)), clock=Clock(T),
        sleep=lambda s: None, gate=RUN.TransientReadGate(),
    )  # fmt: skip
    assert rep.errors == ["cong-khai: RuntimeError"] and rep.entered == 1
    assert (await S.live_trades(db_session, w2))[0].status == "open"


@pytest.mark.asyncio
async def test_hai_tin_hieu_cung_coin_mot_vong_thi_cai_sau_da_co_vi_the(db_session, sf):
    wid = await _wallet(db_session)
    s1 = await _signal(db_session)
    s2 = await _signal(db_session, as_of=AS_OF + timedelta(minutes=1))
    fx = _fx()
    await cycle(sf, {wid: fx}, Clock(T + 120), [])
    assert (await _trade(db_session, wid, s1)).status == "open"
    t2 = await _trade(db_session, wid, s2)
    assert (t2.status, t2.skip_reason) == ("skipped", "da_co_vi_the")
    assert fx.positions()["SOLUSDT"].amt == D("-5")  # không gấp đôi


@pytest.mark.asyncio
async def test_vi_tat_khong_con_vi_the_thi_khong_chay(db_session, sf):
    await _wallet(db_session, on=False)
    rep = await cycle(sf, {}, Clock(T), [])  # make_exchange không được gọi
    assert rep.wallets == 0


@pytest.mark.asyncio
async def test_chup_so_du_moi_gio_va_ghi_nhip(db_session, sf):
    wid = await _wallet(db_session)
    await _signal(db_session)
    fx, clock = _fx(), Clock(T)
    started = datetime(2025, 12, 3, 9, 0)

    r1 = await cycle(sf, {wid: fx}, clock, [], started_at=started)
    clock.t += 50 * 60  # 09:55, cùng giờ với lần chụp 09:05
    r2 = await cycle(sf, {wid: fx}, clock, [], started_at=started)
    assert (r1.snapshots, r2.snapshots) == (1, 0)
    clock.t += 5 * 60 + 30  # 10:00:30: mới cách 5 phút nhưng đã sang giờ mới
    fx.set_mark("SOLUSDT", D("99"))  # short 5 @100 → lãi chưa chốt +5
    r3 = await cycle(sf, {wid: fx}, clock, [], started_at=started)
    assert r3.snapshots == 1
    snaps = (
        (await db_session.execute(select(M.TraderBalanceSnapshot).order_by(M.TraderBalanceSnapshot.ts)))
        .scalars()
        .all()
    )  # fmt: skip
    assert [x.unrealized_pnl for x in snaps] == [D("0"), D("5")]

    hb = (
        await db_session.execute(
            select(M.BotHeartbeat).where(M.BotHeartbeat.name == M.BOT_HEARTBEAT_TRADER)
        )
    ).scalar_one()
    assert hb.started_at == started and hb.last_ok_at == hb.beat_at


@pytest.mark.asyncio
async def test_tat_het_autotrade_van_ghi_nhip_va_monitor_xanh(db_session, sf):
    """Pan tắt hết ví (/autotrade) ≠ trader chết: vòng rỗng vẫn ghi nhịp, nên
    check_trader (đã nối vào dag_monitor) không báo đỏ giả."""
    from agent import monitor as MON

    await _wallet(db_session, on=False)
    started = datetime(2025, 12, 3, 9, 0)
    rep = await cycle(sf, {}, Clock(T), [], started_at=started)
    assert rep.wallets == 0
    async with sf() as s:
        hb = await s.get(M.BotHeartbeat, M.BOT_HEARTBEAT_TRADER)
        r = await MON.check_trader(s, hb.beat_at + timedelta(minutes=1))
    assert r.ok, r.detail


@pytest.mark.asyncio
async def test_vong_co_vi_loi_thi_nhip_ghi_loi(db_session, sf):
    wid = await _wallet(db_session)

    def make(w):
        raise RuntimeError("x")

    await RUN.run_once(
        sf, strategy_version="v1.0", make_exchange=make, alert=lambda *a: None,
        gate=RUN.TransientReadGate(), clock=Clock(T), sleep=lambda s: None,
        started_at=datetime(2025, 12, 3, 9),
    )  # fmt: skip
    hb = (await db_session.execute(select(M.BotHeartbeat))).scalar_one()
    assert hb.last_ok_at is None and hb.last_error == "cong-khai: RuntimeError"
    assert wid


@pytest.mark.asyncio
async def test_doc_san_loi_le_te_khong_bao_lap_3_vong_moi_do(db_session, sf):
    """Bug 2026-12-26: ConnectionError ở positions() 1 vòng → trước đây 1 tin đỏ.
    Nay: 2 vòng lỗi chỉ log, vòng ok đặt lại, 3 vòng liên tiếp → đỏ."""
    wid = await _wallet(db_session)
    fx, alerts, gate = _fx(), [], RUN.TransientReadGate()
    fx.fail_unknown("positions", times=2)
    for _ in range(2):
        rep = await cycle(sf, {wid: fx}, Clock(T), alerts, gate=gate)
        assert rep.errors == ["cong-khai: SnapshotUnknown"]
    rep = await cycle(sf, {wid: fx}, Clock(T), alerts, gate=gate)
    assert rep.errors == [] and alerts == []
    fx.fail_unknown("positions", times=3)
    for _ in range(3):
        await cycle(sf, {wid: fx}, Clock(T), alerts, gate=gate)
    assert len(alerts) == 1 and alerts[0][0] == "red"
    assert "không đọc được sàn" in alerts[0][1]


@pytest.mark.asyncio
async def test_vong_ok_xoa_last_error(db_session, sf):
    """Trước 2026-12-26 last_error dính mãi sau vòng ok (server: ExchangeUnknown
    từ 26/12 11:00 vẫn nằm đó lúc 14:38)."""
    wid = await _wallet(db_session)
    fx, gate = _fx(), RUN.TransientReadGate()
    started = datetime(2025, 12, 3, 9)
    fx.fail_unknown("positions")
    await cycle(sf, {wid: fx}, Clock(T), [], gate=gate, started_at=started)
    hb = (await db_session.execute(select(M.BotHeartbeat))).scalar_one()
    assert hb.last_error == "cong-khai: SnapshotUnknown"
    await cycle(sf, {wid: fx}, Clock(T + 60), [], gate=gate, started_at=started)
    async with sf() as s:
        hb = await s.get(M.BotHeartbeat, M.BOT_HEARTBEAT_TRADER)
    assert hb.last_error is None and hb.last_ok_at == hb.beat_at
