"""trader/compliance.py: phiếu C1–C9 (file 19 §13).

Events lấy từ engine + reconcile THẬT chạy trên sàn giả, không viết tay; ca
trượt = sửa đúng 1 trường của bản ghi (giống người sửa sổ). Mỗi kiểm có ca đạt
và ca trượt.
"""

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal as D
from itertools import count

import pytest

from trader import compliance as K
from trader import engine as E
from trader import exchange as X
from trader import reconcile as C
from trader import rules as R
from trader.store import LiveTrade

AS_OF = datetime(2025, 12, 3, 9, 0)
T0 = AS_OF.replace(tzinfo=timezone.utc).timestamp() + 300  # entry 5 phút sau as_of
FILT = R.SymbolFilters(D("0.01"), D("0.01"), D("0.01"), D("5"))


def _inp():
    s = R.SignalIn(7, "SOLUSDT", "short", D("100"), D("102"), D("96"), AS_OF)
    return R.DecisionInput(
        s,
        datetime(2025, 12, 3, 9, 5),
        D("100"),
        D("1000"),
        D("1000"),
        frozenset(),
        FILT,
    )


def _decision_event(inp, dec):
    return E.Event(
        T0 - 1,
        "decision",
        {"input": inp.to_json_dict(), "decision": dec.to_json_dict()},
    )


def opened(fx=None, **kw):
    fx = fx or X.FakeExchange(
        marks={"SOLUSDT": D("100")}, filters_by_symbol={"SOLUSDT": FILT}
    )
    inp = _inp()
    dec = R.decide(inp)
    ticks = count(int(T0), 1)
    res = E.open_position(
        fx, 1, inp, dec, clock=lambda: float(next(ticks)), sleep=lambda s: None, **kw
    )
    return fx, res, [_decision_event(inp, dec)] + res.events


def reconcile(fx, start, status="open"):
    t = LiveTrade(
        1, 7, "t1", "SOLUSDT", status, "SELL", D("5"), D("102"), D("96"),
        AS_OF, AS_OF, None,
    )  # fmt: skip
    ticks = count(int(start), 1)
    rep = C.reconcile_wallet(
        fx, 1, [t], clock=lambda: float(next(ticks)), sleep=lambda s: None
    )
    return rep.updates[0] if rep.updates else None


def ticket(events, status="open", exit_reason=None):
    return K.check_trade(7, events, status=status, exit_reason=exit_reason).by_code()


def tamper(events, kind, **data):
    out = []
    for e in events:
        if e.kind == kind:
            e = replace(e, data={**e.data, **data})
        out.append(e)
    return out


def oks(t):
    return {k: c.ok for k, c in t.items()}


# ---------------------------------------------------------------- C1


def test_c1_du_khong_trung():
    assert K.check_coverage([1, 2, 3], [3, 1, 2]).ok is True


@pytest.mark.parametrize(
    "decided,word",
    [([1, 2], "THIẾU [3]"), ([1, 2, 3, 3], "TRÙNG [3]"), ([1, 2, 3, 9], "NGOÀI")],
)
def test_c1_truot(decided, word):
    c = K.check_coverage([1, 2, 3], decided)
    assert c.ok is False and word in c.detail


# ---------------------------------------------------------------- vị thế mở đúng


def test_mo_dung_dat_c2_c7_chua_xet_c8_c9():
    _, _, ev = opened()
    t = ticket(ev)
    assert oks(t) == {
        "C2": True, "C3": True, "C4": True, "C5": True, "C6": True, "C7": True,
        "C8": None, "C9": None,
    }  # fmt: skip
    assert K.check_trade(7, ev, status="open", exit_reason=None).passed
    assert "ISOLATED: đã yêu cầu" in t["C6"].detail  # không nhận vơ là bằng chứng sàn


def test_skip_chi_xet_c2():
    inp = replace(_inp(), now=datetime(2025, 12, 3, 12, 0))  # quá 2 giờ
    dec = R.decide(inp)
    t = ticket([_decision_event(inp, dec)], status="skipped")
    assert t["C2"].ok is True
    assert all(t[c].ok is None for c in K.CODES[2:])
    assert "qua_han" in t["C3"].detail


# ---------------------------------------------------------------- C2


def test_c2_sua_dau_vao_thi_chay_lai_ra_khac():
    _, _, ev = opened()
    d = ev[0].data
    bad = replace(ev[0], data={**d, "input": {**d["input"], "equity": "2000"}})
    t = ticket([bad] + ev[1:])
    assert t["C2"].ok is False and "KHÁC" in t["C2"].detail


def test_c2_sua_quyet_dinh_thi_truot():
    _, _, ev = opened()
    d = ev[0].data
    bad = replace(ev[0], data={**d, "decision": {**d["decision"], "qty": "4"}})
    assert ticket([bad] + ev[1:])["C2"].ok is False


@pytest.mark.parametrize("n", [0, 2])
def test_c2_khong_dung_1_decision(n):
    _, _, ev = opened()
    events = [ev[0]] * n + ev[1:]
    t = ticket(events)
    assert t["C2"].ok is False and all(t[c].ok is None for c in K.CODES[2:])


def test_c2_ban_ghi_hong_khong_raise_ma_truot():
    _, _, ev = opened()
    d = ev[0].data
    inp = {k: v for k, v in d["input"].items() if k != "filters"}
    t = ticket([replace(ev[0], data={**d, "input": inp})] + ev[1:])
    assert t["C2"].ok is False and "KeyError" in t["C2"].detail


# ---------------------------------------------------------------- C3–C6


def test_c3_san_khop_sai_huong():
    _, _, ev = opened()
    assert ticket(tamper(ev, "entry_filled", side="BUY"))["C3"].ok is False


def test_c4_lech_2_tick_truot_1_tick_dat():
    _, _, ev = opened()
    assert ticket(tamper(ev, "sl_placed", trigger="102.01"))["C4"].ok is True
    assert ticket(tamper(ev, "sl_placed", trigger="102.02"))["C4"].ok is False


def test_c4_khong_co_tp_tren_san_thi_truot():
    fx = X.FakeExchange(
        marks={"SOLUSDT": D("100")}, filters_by_symbol={"SOLUSDT": FILT}
    )
    real = fx.place_close_algo

    def place(sym, side, order_type, trigger, cid):
        if order_type == X.TAKE_PROFIT_MARKET:
            raise X.ExchangeError(-1001, "x")
        return real(sym, side, order_type, trigger, cid)

    fx.place_close_algo = place
    _, res, ev = opened(fx)
    assert res.status == E.OPEN_NO_TP
    c4 = ticket(ev)["C4"]
    assert c4.ok is False and "KHÔNG có TP" in c4.detail


def test_c5_san_khop_khac_khoi_luong():
    _, _, ev = opened()
    assert ticket(tamper(ev, "entry_filled", qty="4.99"))["C5"].ok is False


def test_c6_don_bay_vuot_tran():
    _, _, ev = opened()
    assert ticket(tamper(ev, "leverage_set", leverage="20"))["C6"].ok is False


# ---------------------------------------------------------------- C7


def test_c7_tran_qua_nguong():
    _, _, ev = opened()
    slow = [
        replace(e, ts=e.ts + K.NAKED_MAX_S + 1) if e.kind in ("sl_placed",) else e
        for e in ev
    ]
    c7 = ticket(slow)["C7"]
    assert c7.ok is False and "trần" in c7.detail


def test_c7_doi_soat_thay_thieu_sl_thi_truot():
    fx, _, ev = opened()
    fx.cancel_algo(fx.get_algo("ca-1-7-sl").algo_id)
    u = reconcile(fx, T0 + 600)
    assert ticket(ev + u.events)["C7"].ok is False


def test_c7_khong_co_sl_dong_khan_cap():
    fx = X.FakeExchange(
        marks={"SOLUSDT": D("100")}, filters_by_symbol={"SOLUSDT": FILT}
    )
    fx.fail("place_close_algo", -1001, times=3)
    _, res, ev = opened(fx)
    t = ticket(ev, status="closed", exit_reason="khan_cap_sl_loi")
    assert t["C7"].ok is False
    assert t["C8"].ok is True and "sl_loi" in t["C8"].detail  # lối ra vẫn hợp lệ


# ---------------------------------------------------------------- C8 / C9


def test_sl_khop_dong_dung_c8_c9_dat():
    fx, _, ev = opened()
    fx.set_mark("SOLUSDT", D("102.5"))
    u = reconcile(fx, T0 + 600)
    t = ticket(ev + u.events, status="closed", exit_reason="sl")
    assert t["C8"].ok is True and t["C9"].ok is True
    assert "huỷ 1 lệnh" in t["C9"].detail  # TP mồ côi


def test_c8_het_han_dung_gio_va_tre():
    due = AS_OF.replace(tzinfo=timezone.utc).timestamp() + 72 * 3600
    fx, _, ev = opened()
    u = reconcile(fx, due + 30)
    t = ticket(ev + u.events, status="closed", exit_reason="het_han")
    assert t["C8"].ok is True

    fx, _, ev = opened()
    u = reconcile(fx, due + K.EXPIRE_LATE_MAX_S + 60)
    c8 = ticket(ev + u.events, status="closed", exit_reason="het_han")["C8"]
    assert c8.ok is False and "đóng sau mốc 72 giờ" in c8.detail


def test_c8_khong_xac_dinh_loi_ra_thi_truot_ca_khi_chua_dong():
    fx, _, ev = opened()
    fx.market_order("SOLUSDT", "BUY", D("5"), "tay", reduce_only=True)
    u = reconcile(fx, T0 + 600)
    assert ticket(ev + u.events, status="open")["C8"].ok is False


def test_c8_dong_tay_khong_phai_loi_ra_hop_le():
    _, _, ev = opened()
    assert ticket(ev, status="closed", exit_reason="dong_tay")["C8"].ok is False


def test_c9_loi_huy_hoac_huy_cham():
    fx, _, ev = opened()
    fx.set_mark("SOLUSDT", D("102.5"))
    u = reconcile(fx, T0 + 600)
    base = ev + u.events
    err = base + [E.Event(T0 + 700, "orphan_cancel_error", {"algo_id": "1"})]
    assert ticket(err, status="closed", exit_reason="sl")["C9"].ok is False
    slow = [
        replace(e, ts=e.ts + K.ORPHAN_MAX_S + 1) if e.kind == "orphan_canceled" else e
        for e in base
    ]
    assert ticket(slow, status="closed", exit_reason="sl")["C9"].ok is False


def test_compliance_khong_keo_theo_db():
    """Người ngoài chạy lại phiếu không cần SQLAlchemy/Postgres."""
    import subprocess
    import sys

    code = "import sys, trader.compliance; print('sqlalchemy' in sys.modules)"
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "False"


def test_aborted_la_truot_khong_phai_chua_ap_dung():
    fx = X.FakeExchange(
        marks={"SOLUSDT": D("100")}, filters_by_symbol={"SOLUSDT": FILT}
    )
    fx.fail_unknown("market_order", applied=False)
    inp = _inp()
    dec = R.decide(inp)
    with pytest.raises(E.OpenAborted) as ei:
        E.open_position(
            fx, 1, inp, dec, clock=lambda: T0, sleep=lambda s: None, fill_polls=1
        )
    ev = [_decision_event(inp, dec)] + ei.value.events
    assert ticket(ev, status="opening")["C3"].ok is None  # còn đang thử lại
    t = K.check_trade(7, ev, status="aborted", exit_reason=None)
    assert t.by_code()["C3"].ok is False and not t.passed
    assert "sau 1 lần thử" in t.by_code()["C3"].detail
