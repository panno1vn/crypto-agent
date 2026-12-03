"""trader/engine.py: trình tự mở vị thế trên sàn giả (FakeExchange)."""

from datetime import datetime
from decimal import Decimal as D
from itertools import count

import pytest

from trader import engine as E
from trader import exchange as X
from trader import rules as R

NOW = datetime(2026, 12, 3, 10, 5)
FILT = R.SymbolFilters(D("0.01"), D("0.01"), D("0.01"), D("5"))


def make_input(direction="short"):
    if direction == "short":
        s = R.SignalIn(
            7,
            "SOLUSDT",
            "short",
            D("100"),
            D("102"),
            D("96"),
            datetime(2026, 12, 3, 10),
        )
    else:
        s = R.SignalIn(
            7, "SOLUSDT", "long", D("100"), D("98"), D("104"), datetime(2026, 12, 3, 10)
        )
    return R.DecisionInput(s, NOW, D("100"), D("1000"), D("1000"), frozenset(), FILT)


@pytest.fixture
def fx():
    return X.FakeExchange(
        marks={"SOLUSDT": D("100")}, filters_by_symbol={"SOLUSDT": FILT}
    )


def run(fx, direction="short", **kw):
    inp = make_input(direction)
    dec = R.decide(inp)
    ticks = count(1000, 1)  # đồng hồ giả: mỗi lần gọi +1 s
    sleeps = []
    res = E.open_position(
        fx, 1, inp, dec, clock=lambda: float(next(ticks)), sleep=sleeps.append, **kw
    )
    return res, dec, sleeps


def kinds(res):
    return [e.kind for e in res.events]


def test_mo_short_day_du_dung_gia_tin_hieu(fx):
    res, dec, _ = run(fx)
    assert res.status == E.OPEN
    assert kinds(res) == [
        "leverage_set",
        "entry_sent",
        "entry_filled",
        "sl_placed",
        "tp_placed",
    ]
    assert fx.positions()["SOLUSDT"].amt == D("-5")  # SELL 5 (rủi ro 10 / 2)
    assert res.sl.side == "BUY" and res.sl.order_type == X.STOP_MARKET
    assert res.sl.trigger_price == dec.sl_trigger == D("102")
    assert res.tp.trigger_price == dec.tp_trigger == D("96")
    assert fx.margin_type["SOLUSDT"] == "ISOLATED" and fx.leverage["SOLUSDT"] == 5
    assert res.naked_seconds() == 1.0  # entry_filled ts → sl_placed ts


def test_mo_long_dong_bang_lenh_ban(fx):
    res, _, _ = run(fx, "long")
    assert res.entry.side == "BUY" and res.sl.side == "SELL" and res.tp.side == "SELL"


def test_sl_loi_2_lan_roi_duoc(fx):
    fx.fail("place_close_algo", -1001, times=2)
    res, _, sleeps = run(fx)
    assert res.status == E.OPEN
    assert kinds(res).count("sl_error") == 2 and sleeps == [1.0, 1.0]
    assert (
        res.events[[e.kind for e in res.events].index("sl_placed")].data["attempt"]
        == "3"
    )


def test_sl_loi_het_luot_thi_dong_khan_cap(fx):
    fx.fail("place_close_algo", -1001, times=3)
    res, _, _ = run(fx)
    assert res.status == E.EMERGENCY_CLOSED
    assert fx.positions() == {}  # không còn vị thế trần
    assert res.close.client_id == "ca-1-7-x"
    assert res.tp is None  # không đặt TP cho vị thế đã đóng
    assert kinds(res)[-1] == "emergency_closed"


def test_sl_2021_khong_thu_lai_dong_ngay(fx):
    fx.fail("place_close_algo", X.ORDER_WOULD_IMMEDIATELY_TRIGGER)
    res, _, sleeps = run(fx)
    assert res.status == E.EMERGENCY_CLOSED
    assert kinds(res).count("sl_error") == 1 and sleeps == []


def test_dong_khan_cap_cung_loi_thi_naked(fx):
    fx.fail("place_close_algo", -1001, times=3)
    inp = make_input()
    dec = R.decide(inp)
    real = fx.market_order

    def market_order(*a, **k):  # entry thành công, lệnh đóng khẩn cấp lỗi
        if k.get("reduce_only"):
            raise X.ExchangeError(-1001, "mất kết nối")
        return real(*a, **k)

    fx.market_order = market_order
    res = E.open_position(fx, 1, inp, dec, clock=lambda: 0.0, sleep=lambda s: None)
    assert res.status == E.NAKED
    assert fx.positions()["SOLUSDT"].amt == D("-5")  # vẫn trần → bên gọi báo ĐỎ
    assert kinds(res)[-1] == "emergency_error"


def test_tp_loi_giu_sl(fx):
    real = fx.place_close_algo

    def place(sym, side, order_type, trigger, cid):
        if order_type == X.TAKE_PROFIT_MARKET:
            raise X.ExchangeError(-1001, "x")
        return real(sym, side, order_type, trigger, cid)

    fx.place_close_algo = place
    res, _, _ = run(fx)
    assert res.status == E.OPEN_NO_TP and res.sl is not None
    assert fx.positions()["SOLUSDT"].amt == D("-5")


def test_chay_lai_giua_chung_khong_vao_lenh_trung(fx):
    # bot chết ngay sau khi entry khớp, trước khi đặt SL:
    inp = make_input()
    dec = R.decide(inp)
    fx.market_order("SOLUSDT", "SELL", dec.qty, "ca-1-7-in")  # entry đã nằm trên sàn
    n_before = fx.calls.count("market_order")
    res = E.open_position(fx, 1, inp, dec, clock=lambda: 0.0, sleep=lambda s: None)
    assert fx.calls.count("market_order") == n_before  # không đặt entry lần 2
    assert "entry_found" in kinds(res) and res.status == E.OPEN
    assert fx.positions()["SOLUSDT"].amt == D("-5")  # không gấp đôi


def test_chay_lai_dung_sl_da_co(fx):
    run(fx)
    n = fx.calls.count("place_close_algo")
    res, _, _ = run(fx)
    assert fx.calls.count("place_close_algo") == n
    assert "sl_found" in kinds(res) and "tp_found" in kinds(res)


def test_entry_khong_filled_thi_raise(fx):
    inp = make_input()
    dec = R.decide(inp)
    fx.get_order = lambda sym, cid: X.OrderState(
        sym, 1, cid, "SELL", "NEW", D("0"), D("0")
    )
    fx.market_order = lambda *a, **k: None
    with pytest.raises(RuntimeError, match="chưa FILLED"):
        E.open_position(fx, 1, inp, dec, sleep=lambda s: None, fill_polls=3)


def test_lenh_tren_san_khac_huong_raise(fx):
    inp = make_input()
    dec = R.decide(inp)
    fx.market_order("SOLUSDT", "BUY", D("1"), "ca-1-7-in")  # id trùng nhưng sai hướng
    with pytest.raises(RuntimeError, match="BUY"):
        E.open_position(fx, 1, inp, dec, sleep=lambda s: None)


def test_san_dat_don_bay_khac_raise(fx):
    fx.set_leverage = lambda sym, lev: 20
    inp = make_input()
    with pytest.raises(RuntimeError, match="đòn bẩy 20"):
        E.open_position(fx, 1, inp, R.decide(inp))


def test_quyet_dinh_skip_raise(fx):
    inp = make_input()
    with pytest.raises(ValueError, match="ENTER"):
        E.open_position(fx, 1, inp, R.Decision(action=R.SKIP, reason=R.QUA_HAN))


def test_client_ids_hop_le_va_du_ngan():
    ids = E.client_ids(999, 99_999_999)
    assert ids["sl"] == "ca-999-99999999-sl" and all(len(v) <= 36 for v in ids.values())


def test_sl_cung_id_da_huy_thi_dat_lai(fx):
    res1, _, _ = run(fx)
    fx.cancel_algo(res1.sl.algo_id)  # vd đối soát đã huỷ
    res2, _, _ = run(fx)
    assert "sl_found" not in kinds(res2) and "sl_placed" in kinds(res2)
    assert res2.sl.status == "NEW" and res2.sl.algo_id != res1.sl.algo_id


# ---- kết cục "không biết" (timeout / 5xx): lệnh có thể đã tới sàn ----


def _algos(fx, order_type):
    return [a for a in fx.open_algos("SOLUSDT") if a.order_type == order_type]


def test_sl_timeout_chua_toi_san_thi_dat_lai_duoc(fx):
    fx.fail_unknown("place_close_algo", times=1, applied=False)
    res, _, sleeps = run(fx)
    assert res.status == E.OPEN
    assert kinds(res).count("sl_unknown") == 1 and sleeps == [1.0]
    assert len(_algos(fx, X.STOP_MARKET)) == 1


def test_sl_timeout_san_da_nhan_thi_dung_lai_khong_dat_trung(fx):
    fx.fail_unknown("place_close_algo", times=1, applied=True)
    res, _, _ = run(fx)
    assert res.status == E.OPEN
    ks = kinds(res)
    assert ks.index("sl_unknown") < ks.index("sl_found") and "sl_placed" not in ks
    assert len(_algos(fx, X.STOP_MARKET)) == 1  # KHÔNG có SL thứ hai


def test_sl_khong_ro_het_luot_thi_dong_khan_cap(fx):
    fx.fail_unknown("place_close_algo", times=3, applied=False)
    res, _, _ = run(fx)
    assert res.status == E.EMERGENCY_CLOSED and fx.positions() == {}
    assert kinds(res).count("sl_unknown") == 3


def test_tra_sl_cung_timeout_van_khong_thoat_ra_ngoai(fx):
    fx.fail_unknown("get_algo", times=3, applied=False)
    res, _, _ = run(fx)  # không raise: entry đã khớp thì luôn ra một status
    assert res.status == E.EMERGENCY_CLOSED and fx.positions() == {}


def test_dong_khan_cap_khong_ro_thi_naked(fx):
    fx.fail("place_close_algo", -1001, times=3)
    inp = make_input()
    dec = R.decide(inp)
    real = fx.market_order

    def market_order(*a, **k):
        if k.get("reduce_only"):
            raise X.ExchangeUnknown("ReadTimeout")
        return real(*a, **k)

    fx.market_order = market_order
    res = E.open_position(fx, 1, inp, dec, clock=lambda: 0.0, sleep=lambda s: None)
    assert res.status == E.NAKED and kinds(res)[-1] == "emergency_unknown"


def test_entry_timeout_san_da_nhan_thi_khong_gui_lai(fx):
    fx.fail_unknown("market_order", times=1, applied=True)
    res, _, _ = run(fx)
    assert res.status == E.OPEN and "entry_unknown" in kinds(res)
    assert fx.calls.count("market_order") == 1
    assert fx.positions()["SOLUSDT"].amt == D("-5")  # không gấp đôi


def test_entry_timeout_chua_toi_san_thi_aborted_mang_events(fx):
    fx.fail_unknown("market_order", times=1, applied=False)
    inp = make_input()
    with pytest.raises(E.OpenAborted, match="chưa FILLED") as ei:
        E.open_position(fx, 1, inp, R.decide(inp), sleep=lambda s: None, fill_polls=2)
    ks = [e.kind for e in ei.value.events]
    assert ks == ["leverage_set", "entry_sent", "entry_unknown", "open_aborted"]
    assert fx.positions() == {}
    # chạy lại (lượt sau của vòng chạy) → đặt entry bằng cùng id, mở bình thường
    res, _, _ = run(fx)
    assert res.status == E.OPEN and fx.positions()["SOLUSDT"].amt == D("-5")


def test_loi_truoc_entry_cung_mang_events_va_loi_goc(fx):
    fx.fail_unknown("get_order", times=1, applied=False)
    inp = make_input()
    with pytest.raises(E.OpenAborted) as ei:
        E.open_position(fx, 1, inp, R.decide(inp), sleep=lambda s: None)
    assert isinstance(ei.value.__cause__, X.ExchangeUnknown)
    assert [e.kind for e in ei.value.events] == ["leverage_set", "open_aborted"]
