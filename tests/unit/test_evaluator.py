"""
tests/unit/test_evaluator.py

Quy tắc chấm e2 (agent/evaluator.py, MVP_DESIGN §3.4) trên ca dựng tay có đáp
án tính trước.
"""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from agent.evaluator import (
    N_15M,
    STEP_15M,
    Candle,
    EvaluationDataError,
    evaluate_trade,
    forward_returns,
    net_return_pct,
    outcome_row,
)

AS_OF = datetime(2026, 10, 26, 12, 0)


def _flat(price=100.0, n=N_15M, override=None) -> list[Candle]:
    """n nến 15m đi ngang ở `price`; override={i: (high, low, close)}."""
    override = override or {}
    out = []
    for i in range(n):
        h, lo, c = override.get(i, (price, price, price))
        out.append(Candle(AS_OF + i * STEP_15M, h, lo, c))
    return out


def test_long_cham_tp_truoc():
    c = _flat(override={10: (104.5, 99.5, 104.0), 20: (100, 97, 98)})
    r = evaluate_trade("long", 100.0, 98.0, 104.0, AS_OF, c)
    assert (r.outcome, r.exit_price, r.bars_to_exit) == ("tp", 104.0, 11)
    assert r.exit_time == AS_OF + 10 * STEP_15M
    assert r.return_pct == pytest.approx(4.0 - 0.2)


def test_long_cham_sl_truoc():
    c = _flat(override={5: (100.5, 97.9, 98.5), 30: (105, 100, 104)})
    r = evaluate_trade("long", 100.0, 98.0, 104.0, AS_OF, c)
    assert (r.outcome, r.exit_price, r.bars_to_exit) == ("sl", 98.0, 6)
    assert r.return_pct == pytest.approx(-2.0 - 0.2)
    # mua & giữ tới CLOSE nến kết thúc (98.5), không phải giá thoát lệnh (98)
    assert r.bh_return_pct == pytest.approx(-1.5 - 0.2)


def test_cung_nen_cham_ca_hai_tinh_sl():
    c = _flat(override={7: (104.2, 97.5, 101.0)})
    r = evaluate_trade("long", 100.0, 98.0, 104.0, AS_OF, c)
    assert (r.outcome, r.exit_price) == ("ambiguous_sl", 98.0)
    assert r.return_pct < 0


def test_short_doi_xung():
    c = _flat(override={3: (100.2, 95.9, 96.0)})
    r = evaluate_trade("short", 100.0, 102.0, 96.0, AS_OF, c)
    assert (r.outcome, r.exit_price) == ("tp", 96.0)
    assert r.return_pct == pytest.approx(4.0 - 0.2)
    # mốc so sánh luôn là MUA & giữ, kể cả khi lệnh bán khống: giá giảm → âm
    assert r.bh_return_pct == pytest.approx(-4.0 - 0.2)
    c = _flat(override={3: (102.0, 99.0, 101.0)})
    assert evaluate_trade("short", 100.0, 102.0, 96.0, AS_OF, c).outcome == "sl"


def test_het_han_dong_o_close_cuoi():
    c = _flat(override={N_15M - 1: (101.5, 100.5, 101.0)})
    r = evaluate_trade("long", 100.0, 98.0, 104.0, AS_OF, c)
    assert (r.outcome, r.exit_price, r.bars_to_exit) == ("expired", 101.0, N_15M)
    assert r.exit_time == AS_OF + (N_15M - 1) * STEP_15M
    assert r.return_pct == pytest.approx(1.0 - 0.2)
    assert r.bh_return_pct == pytest.approx(1.0 - 0.2)


def test_thieu_nen_thi_raise():
    c = _flat()
    del c[100]
    with pytest.raises(EvaluationDataError, match="thiếu 1"):
        evaluate_trade("long", 100.0, 98.0, 104.0, AS_OF, c)


def test_nen_khong_bat_dau_tu_as_of_thi_raise():
    c = [Candle(x.open_time + STEP_15M, x.high, x.low, x.close) for x in _flat()]
    with pytest.raises(EvaluationDataError):
        evaluate_trade("long", 100.0, 98.0, 104.0, AS_OF, c)


def test_sl_tp_sai_phia_thi_raise():
    with pytest.raises(ValueError):
        evaluate_trade("long", 100.0, 104.0, 98.0, AS_OF, _flat())


def test_net_return_neutral_raise():
    with pytest.raises(ValueError):
        net_return_pct("neutral", 100.0, 101.0)


def _closes(**by_hour):
    return {AS_OF + timedelta(hours=h - 1): v for h, v in by_hour.items()}


def test_forward_returns_lay_close_dung_moc():
    closes = {AS_OF + timedelta(hours=k): 100.0 for k in range(72)}
    closes.update({AS_OF + timedelta(hours=3): 102.0, AS_OF + timedelta(hours=23): 95.0,
                   AS_OF + timedelta(hours=71): 110.0})  # fmt: skip
    f = forward_returns(100.0, closes, AS_OF)
    assert f == pytest.approx({4: 2.0, 24: -5.0, 72: 10.0})


def test_forward_returns_thieu_nen_raise():
    with pytest.raises(EvaluationDataError, match="24 h"):
        forward_returns(100.0, {AS_OF + timedelta(hours=3): 101.0}, AS_OF)


def test_outcome_row_khong_lenh():
    row = SimpleNamespace(
        id=7, as_of=AS_OF, should_trade=False, inputs={"close": 100.0}
    )
    closes = {AS_OF + timedelta(hours=k): 101.0 for k in range(72)}
    out = outcome_row(row, [], closes, 1.0)
    assert out["outcome"] == "no_trade" and out["exit_price"] is None
    assert out["bh_return_pct"] is None
    assert out["fwd_return_72h"] == pytest.approx(1.0)


def test_outcome_row_co_lenh_co_bh():
    row = SimpleNamespace(
        id=8, as_of=AS_OF, should_trade=True, direction="long", entry_price=100.0,
        stop_loss=98.0, take_profit=104.0, inputs={"close": 100.0},
    )  # fmt: skip
    c = _flat(override={10: (104.5, 99.5, 103.0)})
    closes = {AS_OF + timedelta(hours=k): 101.0 for k in range(72)}
    out = outcome_row(row, c, closes, 1.0)
    assert out["outcome"] == "tp" and out["return_pct"] == pytest.approx(3.8)
    assert out["bh_return_pct"] == pytest.approx(2.8)  # close 103 − phí
