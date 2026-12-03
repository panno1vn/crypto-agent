"""Luật vào lệnh t1 (trader/rules.py). Số kỳ vọng tính tay trong comment."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from trader import rules as R

NOW = datetime(2026, 12, 3, 10, 5)
FILT = R.SymbolFilters(
    step_size=D("0.001"), tick_size=D("0.10"), min_qty=D("0.001"), min_notional=D("5")
)


def sig(direction="short", entry="100", sl="102", tp="96", as_of=None, coin="SOLUSDT"):
    return R.SignalIn(
        signal_id=7,
        coin=coin,
        direction=direction,
        entry_price=D(entry),
        stop_loss=D(sl),
        take_profit=D(tp),
        as_of=as_of or datetime(2026, 12, 3, 10, 0),
    )


def inp(s=None, mark="100", equity="1000", available="1000", open_coins=(), **kw):
    return R.DecisionInput(
        signal=s or sig(),
        now=kw.pop("now", NOW),
        mark_price=D(mark),
        equity=D(equity),
        available=D(available),
        open_coins=frozenset(open_coins),
        filters=kw.pop("filters", FILT),
        **kw,
    )


# ---------- vào lệnh ----------


def test_short_vao_lenh_khoi_luong_1_phan_tram():
    # rủi ro 1 % × 1000 = 10 USDT; mark 100 → SL 102: 2/đơn vị → qty 5
    d = R.decide(inp())
    assert d.action == R.ENTER and d.reason is None
    assert d.side == "SELL"
    assert d.qty == D("5")
    assert d.sl_trigger == D("102") and d.tp_trigger == D("96")
    assert d.leverage == 5 and not d.capped_by_margin
    assert d.risk_amount == D("10")


def test_long_vao_lenh_ben_mua():
    d = R.decide(inp(sig("long", "100", "98", "104")))
    assert d.action == R.ENTER and d.side == "BUY" and d.qty == D("5")


def test_khoi_luong_tinh_tu_mark_khong_tu_entry_tin_hieu():
    # mark 100.5 → SL 102: 1.5/đơn vị → 10/1.5 = 6.666… → làm tròn XUỐNG 6.666
    d = R.decide(inp(mark="100.5"))
    assert d.qty == D("6.666")
    assert d.risk_amount <= D("10")


def test_bi_chan_boi_ky_quy():
    # available 10 × 5x × 0.95 / 100 = 0.475 < qty theo rủi ro 5
    d = R.decide(inp(available="10"))
    assert d.action == R.ENTER and d.capped_by_margin
    assert d.qty == D("0.475")
    assert d.risk_amount < D("10")


def test_trigger_lam_tron_theo_tick_gan_nhat():
    # tick 0.10: 102.04 → 102.0 ; 95.96 → 96.0
    d = R.decide(inp(sig(sl="102.04", tp="95.96")))
    assert d.sl_trigger == D("102.0") and d.tp_trigger == D("96.0")


# ---------- bỏ qua, đúng thứ tự luật ----------


def test_da_co_vi_the_thang_moi_luat_khac():
    # vừa có vị thế vừa quá hạn → lý do là luật 1
    old = sig(as_of=NOW - timedelta(hours=5))
    assert R.decide(inp(old, open_coins={"SOLUSDT"})).reason == R.DA_CO_VI_THE


def test_vi_the_coin_khac_khong_chan():
    assert R.decide(inp(open_coins={"BTCUSDT"})).action == R.ENTER


@pytest.mark.parametrize(
    "age,action",
    [(timedelta(hours=2), R.ENTER), (timedelta(hours=2, seconds=1), R.SKIP)],
)
def test_bien_qua_han_giong_push(age, action):
    # bot/push.py: now - as_of > PUSH_MAX_AGE → không đẩy; đúng 2h vẫn đẩy
    d = R.decide(inp(sig(as_of=NOW - age)))
    assert d.action == action
    if action == R.SKIP:
        assert d.reason == R.QUA_HAN


def test_max_signal_age_bang_push_max_age():
    from bot.push import PUSH_MAX_AGE

    assert R.MAX_SIGNAL_AGE == PUSH_MAX_AGE


@pytest.mark.parametrize(
    "direction,sl,tp,mark",
    [
        ("short", "102", "96", "102"),  # chạm SL
        ("short", "102", "96", "103"),  # vượt SL
        ("short", "102", "96", "96"),  # chạm TP
        ("long", "98", "104", "98"),
        ("long", "98", "104", "104.5"),
    ],
)
def test_gia_da_chay(direction, sl, tp, mark):
    d = R.decide(inp(sig(direction, "100", sl, tp), mark=mark))
    assert d.action == R.SKIP and d.reason == R.GIA_DA_CHAY


def test_gia_da_chay_xet_theo_trigger_sau_lam_tron():
    # SL 102.04 → trigger 102.0; mark 102.01 chưa chạm SL gốc nhưng đã vượt trigger
    d = R.decide(inp(sig(sl="102.04"), mark="102.01"))
    assert d.reason == R.GIA_DA_CHAY


def test_qua_nho_theo_min_notional():
    # equity 10 → rủi ro 0.1 / 2 = 0.05 SOL × 100 = 5 USDT: đúng ngưỡng → vào
    assert R.decide(inp(equity="10")).action == R.ENTER
    # equity 9 → 0.045 × 100 = 4.5 < 5 → bỏ
    d = R.decide(inp(equity="9"))
    assert d.reason == R.QUA_NHO


def test_qua_nho_theo_min_qty():
    f = replace(FILT, min_qty=D("10"))
    assert R.decide(inp(filters=f)).reason == R.QUA_NHO


def test_khong_co_ky_quy_kha_dung_thi_bo_qua():
    assert R.decide(inp(available="0")).reason == R.QUA_NHO


# ---------- dữ liệu hỏng → raise, không phải "bỏ qua" ----------


@pytest.mark.parametrize(
    "kw",
    [
        dict(direction="neutral"),
        dict(direction="short", sl="98", tp="96"),  # SL short dưới entry
        dict(direction="long", sl="102", tp="104"),  # SL long trên entry
        dict(entry="0"),
    ],
)
def test_tin_hieu_hong_raise(kw):
    with pytest.raises(ValueError):
        sig(**kw)


def test_float_bi_tu_choi():
    with pytest.raises(TypeError, match="float"):
        R.SignalIn(7, "SOLUSDT", "short", 100.0, D("102"), D("96"), NOW)


def test_datetime_co_tz_bi_tu_choi():
    with pytest.raises(ValueError, match="naive"):
        inp(now=NOW.replace(tzinfo=timezone.utc))


def test_tin_hieu_o_tuong_lai_raise():
    with pytest.raises(ValueError, match="tương lai"):
        inp(sig(as_of=NOW + timedelta(minutes=1)))


def test_thieu_filters_raise():
    with pytest.raises(ValueError, match="filters"):
        inp(filters=None)


def test_version_khac_raise():
    with pytest.raises(ValueError, match="t0"):
        inp(trader_version="t0")


# ---------- chạy lại từ bản ghi (nền của kiểm C2) ----------


@pytest.mark.parametrize(
    "case",
    [
        dict(),
        dict(available="10"),
        dict(open_coins={"SOLUSDT"}),
        dict(mark="103"),
        dict(equity="9"),
    ],
)
def test_ban_ghi_json_chay_lai_ra_cung_quyet_dinh(case):
    import json

    x = inp(**case)
    rec = json.loads(json.dumps(x.to_json_dict()))  # đi qua JSON thật
    again = R.DecisionInput.from_json_dict(rec)
    assert again == x
    assert R.decide(again) == R.decide(x)


def test_ban_ghi_bi_sua_thi_quyet_dinh_khac():
    rec = inp().to_json_dict()
    rec["equity"] = "2000"  # ai đó sửa số dư trong bản ghi
    assert R.decide(R.DecisionInput.from_json_dict(rec)) != R.decide(inp())


def test_ban_ghi_thieu_truong_raise():
    rec = inp().to_json_dict()
    del rec["mark_price"]
    with pytest.raises(KeyError):
        R.DecisionInput.from_json_dict(rec)


def test_decision_json_giu_chuoi_decimal():
    j = R.decide(inp(mark="100.5")).to_json_dict()
    assert j["qty"] == "6.666" and j["action"] == "enter"
