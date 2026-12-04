"""trader/stats.day_stats (hàm thuần cho /laiLo, file 19 §9).

Events lấy từ engine + reconcile THẬT trên sàn giả (helper của
test_trader_compliance / test_trader_publish). Điều phải giữ:
  - Gom theo NGÀY RA TÍN HIỆU [00:00, 24:00) UTC; số dư theo ảnh chụp trong ngày.
  - Tuân thủ của ngày = đúng build_status (cùng hàm với trang công khai).
  - C1 của ngày theo các khoảng bật auto-trade.
  - Ngày chưa tới → raise, không trả về ngày rỗng.
"""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from tests.unit import test_trader_compliance as tc
from tests.unit.test_trader_publish import _closed_sl_events, _row
from trader import publish as P
from trader import stats as T

AS_OF = tc.AS_OF  # 2025-12-03 09:00 UTC
DAY = AS_OF.date()
D0 = datetime(DAY.year, DAY.month, DAY.day, tzinfo=timezone.utc).timestamp()
NOW = D0 + 86400 * 3


def _skip_events():
    inp = tc.replace(tc._inp(), now=tc._inp().now + timedelta(hours=3))
    return [tc._decision_event(inp, tc.R.decide(inp))]


def _data(trades, by_sig, signals, snaps=(), toggles=((D0 - 60, "autotrade_on"),)):
    return P.WalletData(
        toggles=list(toggles),
        signals=list(signals),
        trades=list(trades),
        events_by_signal=by_sig,
        snapshots=list(snaps),
    )


def _snap(ts, w):
    return P.Snapshot(ts, D(w), D(w), D("0"))


def _stats(data, day=DAY, now=NOW):
    return T.day_stats(
        data, wallet_name="cong-khai", wallet_autotrade=True,
        strategy_version="v1.0", day=day, now_ts=now,
    )  # fmt: skip


def test_gom_theo_ngay_ra_tin_hieu_va_so_du_trong_ngay():
    _, _, opened_ev = tc.opened()
    trades = [
        _row(1, "closed", exit_reason="sl"),
        _row(2, "open", as_of=AS_OF + timedelta(hours=1)),
        _row(
            3,
            "skipped",
            decision="skip",
            skip_reason="da_co_vi_the",
            as_of=AS_OF + timedelta(hours=2),
        ),  # fmt: skip
        _row(4, "aborted", as_of=AS_OF + timedelta(hours=3)),
        _row(9, "closed", exit_reason="tp", as_of=AS_OF - timedelta(days=1)),
    ]
    inp = tc._inp()
    by_sig = {
        1: _closed_sl_events(),
        2: opened_ev,
        3: _skip_events(),
        4: [tc._decision_event(inp, tc.R.decide(inp))],
        9: _closed_sl_events(),
    }
    sigs = [(t.signal_id, t.as_of) for t in trades]
    snaps = [
        _snap(D0 - 1, "1"),  # hôm trước
        _snap(D0, "5000"),  # biên đầu: vào
        _snap(D0 + 3600, "4990"),
        _snap(D0 + 86400, "9"),  # biên cuối: không vào
    ]
    ds = _stats(_data(trades, by_sig, sigs, snaps))
    assert (ds.entered, ds.skipped, ds.still_open) == (3, {"da_co_vi_the": 1}, 1)
    assert (ds.closed, ds.aborted) == ({"sl": 1}, 1)  # lệnh 9 (hôm trước) không vào
    assert (ds.checked, ds.fully_passed, ds.failed_signal_ids) == (2, 1, [4])
    assert (ds.c1["pushed"], ds.c1["decided"], ds.c1["ok"]) == (4, 4, True)
    assert ds.balance_first.ts == D0 and ds.balance_last.wallet_balance == D("4990")
    assert ds.partial is False


def test_tuan_thu_cua_ngay_trung_build_status():
    trades = [_row(1, "closed", exit_reason="sl"), _row(2, "aborted")]
    inp = tc._inp()
    by_sig = {1: _closed_sl_events(), 2: [tc._decision_event(inp, tc.R.decide(inp))]}
    sigs = [(1, AS_OF), (2, AS_OF), (3, AS_OF)]  # 3: gửi nhưng không quyết định
    ds = _stats(_data(trades, by_sig, sigs))
    st = P.build_status(
        now_ts=NOW, strategy_version="v1.0", wallet_name="w", wallet_autotrade=True,
        trades=trades, events_by_signal=by_sig, pushed_ids=[1, 2, 3],
        heartbeat=None, snapshots=[], history_days=1,
    )  # fmt: skip
    c = st["compliance"]
    assert (
        ds.c1 == c["c1"] and c["c1"]["ok"] is False and "THIẾU [3]" in ds.c1["detail"]
    )
    assert (ds.checked, ds.fully_passed, ds.naked_total_s) == (
        c["checked"], c["fully_passed"], c["naked_total_s"],
    )  # fmt: skip


def test_c1_cua_ngay_theo_khoang_bat():
    # ví tắt từ 09:30 tới 12:00: tín hiệu 10:00 không bị tính là sót
    toggles = [(D0, "autotrade_on"), (D0 + 9.5 * 3600, "autotrade_off"),
               (D0 + 12 * 3600, "autotrade_on")]  # fmt: skip
    sigs = [
        (1, AS_OF),
        (2, AS_OF + timedelta(hours=1)),
        (3, AS_OF + timedelta(hours=4)),
    ]
    trades = [_row(1, "closed", exit_reason="sl")]
    ds = _stats(_data(trades, {1: _closed_sl_events()}, sigs, toggles=toggles))
    assert (ds.c1["pushed"], ds.c1["decided"]) == (2, 1)
    assert "THIẾU [3]" in ds.c1["detail"]


def test_ngay_dang_chay_va_ngay_chua_toi():
    data = _data([], {}, [])
    assert _stats(data, now=D0 + 60).partial is True
    with pytest.raises(ValueError, match="chưa tới"):
        _stats(data, day=DAY + timedelta(days=1), now=D0 + 60)
    ds = _stats(data, day=date(2025, 12, 1))
    assert (ds.entered, ds.balance_first, ds.c1["ok"]) == (0, None, True)
