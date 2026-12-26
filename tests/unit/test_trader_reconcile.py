"""trader/reconcile.py trên sàn giả: sàn là nguồn sự thật, DB là nhật ký.

Vị thế mở bằng engine.open_position thật (ví 1, tín hiệu 7, SOLUSDT short 5 @100,
SL 102, TP 96), rồi làm thị trường/người can thiệp thay đổi sàn và xem đối soát
quyết gì. Không có lối ra "không rõ" nào được ghi (C8); lệnh mồ côi bị huỷ (C9).
"""

from datetime import datetime
from decimal import Decimal as D
from itertools import count

import pytest

from agent.evaluator import HORIZON as EVAL_HORIZON
from trader import engine as E
from trader import exchange as X
from trader import reconcile as C
from trader import rules as R
from trader.store import LiveTrade

T0 = 1_764_756_000  # 2025-12-03 10:00 UTC
AS_OF = datetime(2025, 12, 3, 9, 0)
FILT = R.SymbolFilters(D("0.01"), D("0.01"), D("0.01"), D("5"))


@pytest.fixture
def fx():
    fx = X.FakeExchange(
        marks={"SOLUSDT": D("100")}, filters_by_symbol={"SOLUSDT": FILT}
    )
    s = R.SignalIn(7, "SOLUSDT", "short", D("100"), D("102"), D("96"), AS_OF)
    inp = R.DecisionInput(
        s,
        datetime(2025, 12, 3, 9, 5),
        D("100"),
        D("1000"),
        D("1000"),
        frozenset(),
        FILT,
    )
    res = E.open_position(fx, 1, inp, R.decide(inp), clock=lambda: float(T0))
    assert res.status == E.OPEN
    return fx


def trade(status="open", **over) -> LiveTrade:
    d = dict(
        wallet_id=1,
        signal_id=7,
        trader_version="t1",
        symbol="SOLUSDT",
        status=status,
        side="SELL",
        qty=D("5"),
        sl_trigger=D("102"),
        tp_trigger=D("96"),
        as_of=AS_OF,
        opened_at=AS_OF,
        closed_at=None,
    )
    d.update(over)
    return LiveTrade(**d)


def run(fx, trades, start=T0 + 60, **kw):
    ticks = count(start, 1)
    return C.reconcile_wallet(
        fx, 1, trades, clock=lambda: float(next(ticks)), sleep=lambda s: None, **kw
    )


def kinds(upd):
    return [e.kind for e in upd.events]


def test_horizon_bang_evaluator():
    assert C.HORIZON == EVAL_HORIZON


def test_khong_co_gi_sai_thi_khong_doi_gi(fx):
    rep = run(fx, [trade()])
    assert rep.updates == [] and rep.alerts == []
    assert rep.wallet_events == []  # không ghi rác mỗi phút vào bảng bằng chứng
    assert (rep.checked_ts, rep.n_positions, rep.n_algos) == (T0 + 60, 1, 2)


def test_sl_khop_thi_closed_sl_va_huy_tp_mo_coi(fx):
    fx.set_mark("SOLUSDT", D("102.5"))
    assert fx.positions() == {}
    (u,) = run(fx, [trade()]).updates
    assert u.values["status"] == "closed" and u.values["exit_reason"] == "sl"
    assert u.values["closed_at"] == datetime(2025, 12, 3, 10, 1)
    assert "orphan_canceled" in kinds(u)
    assert fx.open_algos() == []  # C9


@pytest.mark.parametrize(
    "method, expected_calls",
    [("positions", ["positions"]), ("open_algos", ["positions", "open_algos"])],
)
def test_doc_anh_chup_dau_vong_loi_la_snapshot_unknown_chua_lam_gi(
    fx, method, expected_calls
):
    """Lỗi thật 17–26/12: ConnectionError ở positions(). Phải là SnapshotUnknown
    (con của ExchangeUnknown) và KHÔNG có lời gọi sàn nào sau đó."""
    n = len(fx.calls)
    fx.fail_unknown(method)
    with pytest.raises(C.SnapshotUnknown) as ei:
        run(fx, [trade()])
    assert isinstance(ei.value, X.ExchangeUnknown)
    assert isinstance(ei.value.__cause__, X.ExchangeUnknown)
    assert fx.calls[n:] == expected_calls


def test_exchange_unknown_sau_anh_chup_khong_phai_snapshot_unknown(fx):
    """ExchangeUnknown GIỮA đối soát (ở đây get_order khi vị thế đã đóng) có thể
    xảy ra sau lệnh ghi → không được thành lỗi 'tạm thời' bị hoãn báo."""
    fx.set_mark("SOLUSDT", D("102.5"))  # SL khớp → nhánh _closed_on_exchange
    fx.fail_unknown("get_order")
    with pytest.raises(X.ExchangeUnknown) as ei:
        run(fx, [trade()])
    assert not isinstance(ei.value, C.SnapshotUnknown)


def test_tp_khop_thi_closed_tp(fx):
    fx.set_mark("SOLUSDT", D("95"))
    (u,) = run(fx, [trade()]).updates
    assert u.values["exit_reason"] == "tp"


def test_vi_the_mat_ma_khong_ro_vi_sao_thi_khong_doan(fx):
    # ai đó đóng tay bằng lệnh khác id; SL/TP vẫn NEW
    fx.market_order("SOLUSDT", "BUY", D("5"), "tay-1", reduce_only=True)
    rep = run(fx, [trade()])
    (u,) = rep.updates
    assert u.values == {} and kinds(u) == ["reconcile_exit_unknown"]
    assert rep.alerts[0][0] == C.RED
    assert len(fx.open_algos()) == 2  # không huỷ khi chưa rõ chuyện gì


def test_qua_72_gio_dong_het_han(fx):
    start = T0 + int((AS_OF + C.HORIZON - datetime(2025, 12, 3, 10)).total_seconds())
    (u,) = run(fx, [trade()], start=start).updates
    assert u.values["exit_reason"] == "het_han" and u.values["exit_avg_price"] == D(
        "100"
    )
    assert fx.positions() == {} and fx.open_algos() == []
    assert fx.get_order("SOLUSDT", "ca-1-7-x").status == X.FILLED


def test_chua_toi_72_gio_mot_giay_thi_khong_dong(fx):
    start = T0 + int((AS_OF + C.HORIZON - datetime(2025, 12, 3, 10)).total_seconds())
    rep = run(fx, [trade()], start=start - 2)  # clock gọi lần đầu = start-2
    assert rep.updates == [] and "SOLUSDT" in fx.positions()


def test_thieu_sl_thi_dat_lai(fx):
    sl = fx.get_algo("ca-1-7-sl")
    fx.cancel_algo(sl.algo_id)
    rep = run(fx, [trade()])
    (u,) = rep.updates
    assert "sl_placed" in kinds(u) and u.values == {}  # vẫn open
    assert rep.alerts == [(C.YELLOW, "SOLUSDT: thiếu SL, đã đặt lại")]
    assert fx.get_algo("ca-1-7-sl").status == "NEW"


def test_thieu_sl_dat_lai_loi_thi_dong_khan_cap(fx):
    fx.cancel_algo(fx.get_algo("ca-1-7-sl").algo_id)
    fx.fail("place_close_algo", -1001, times=3)
    (u,) = run(fx, [trade()]).updates
    assert u.values["exit_reason"] == "khan_cap_sl_loi"
    assert fx.positions() == {} and fx.open_algos() == []


def test_thieu_sl_dong_cung_loi_thi_naked(fx):
    fx.cancel_algo(fx.get_algo("ca-1-7-sl").algo_id)
    fx.fail("place_close_algo", -1001, times=3)
    fx.fail_unknown("market_order", applied=False)
    rep = run(fx, [trade()])
    (u,) = rep.updates
    assert u.values == {"status": "naked"} and "close_unknown" in kinds(u)
    assert rep.alerts[-1][0] == C.RED


def test_naked_ma_sl_da_co_lai_thi_open(fx):
    (u,) = run(fx, [trade("naked")]).updates
    assert u.values == {"status": "open"}


def test_naked_dong_khan_cap_tuong_loi_ma_da_khop(fx):
    # engine thấy ExchangeUnknown khi đóng khẩn cấp, thật ra sàn đã khớp
    fx.market_order("SOLUSDT", "BUY", D("5"), "ca-1-7-x", reduce_only=True)
    (u,) = run(fx, [trade("naked")]).updates
    assert u.values["exit_reason"] == "khan_cap_sl_loi"


def test_vi_the_db_khong_biet_thi_bao_do_khong_dung(fx):
    rep = run(fx, [])  # DB không có dòng sống nào
    assert ("SOLUSDT" in rep.alerts[0][1]) and rep.alerts[0][0] == C.RED
    assert "SOLUSDT" in fx.positions()  # không tự đóng
    assert [e.kind for e in rep.wallet_events].count("reconcile_unknown_position") == 1


def test_lenh_mo_coi_cua_dong_da_dong_bi_huy(fx):
    fx.market_order("SOLUSDT", "BUY", D("5"), "tay-2", reduce_only=True)
    rep = run(fx, [])  # dòng đã closed trong DB, SL/TP vẫn NEW
    assert fx.open_algos() == []
    assert [e.kind for e in rep.wallet_events].count("orphan_canceled") == 2


def test_dong_opening_khong_bi_coi_la_la_hay_mo_coi(fx):
    rep = run(fx, [], opening_symbols=frozenset({"SOLUSDT"}))
    assert rep.alerts == [] and len(fx.open_algos()) == 2


def test_lenh_cua_vi_khac_khong_dung(fx):
    fx.place_close_algo("SOLUSDT", "BUY", X.STOP_MARKET, D("110"), "ca-2-9-sl")
    run(fx, [trade()])
    assert fx.get_algo("ca-2-9-sl").status == "NEW"


def test_nguoc_huong_bao_do(fx):
    rep = run(fx, [trade(side="BUY")])
    assert rep.alerts[0][0] == C.RED and rep.updates[0].values == {}


def test_tu_choi_dong_opening_hoac_vi_khac(fx):
    with pytest.raises(ValueError):
        run(fx, [trade("opening")])
    with pytest.raises(ValueError):
        run(fx, [trade(wallet_id=2)])


# ---- "đã kích hoạt" theo actualOrderId (docs), không theo tên algoStatus ----


def test_gia_thoat_lay_tu_actual_price(fx):
    fx.set_mark("SOLUSDT", D("102.5"))
    (u,) = run(fx, [trade()]).updates
    assert u.values["exit_avg_price"] == D("102.5")


def test_algo_thieu_field_thi_khong_doan(fx):
    from dataclasses import replace

    fx.set_mark("SOLUSDT", D("102.5"))
    k = "ca-1-7-sl"
    fx._algos[k] = replace(fx._algos[k], actual_order_id=None)  # response thiếu key
    rep = run(fx, [trade()])
    assert rep.updates[0].values == {} and rep.alerts[0][0] == C.RED


def test_chi_co_sl_ma_sl_khop_thi_ghi_sl(fx):
    fx.cancel_algo(fx.get_algo("ca-1-7-tp").algo_id)
    del fx._algos["ca-1-7-tp"]  # TP chưa từng tồn tại (open_no_tp)
    fx.set_mark("SOLUSDT", D("102.5"))
    (u,) = run(fx, [trade("open_no_tp")]).updates
    assert u.values["exit_reason"] == "sl"


def test_ca_hai_cung_kich_hoat_thi_khong_doan(fx):
    from dataclasses import replace

    fx.set_mark("SOLUSDT", D("102.5"))
    k = "ca-1-7-tp"
    fx._algos[k] = replace(fx._algos[k], actual_order_id="999")
    rep = run(fx, [trade()])
    assert rep.updates[0].values == {} and rep.alerts[0][0] == C.RED
