"""
tests/unit/test_signal_validation_lag.py

Nợ #17: căn khung sentiment với lợi nhuận khung giá SAU nó (dự báo), không
nhìn tương lai. Dòng giá mở lúc T: price_return = lợi nhuận [T, T+w).
"""

import pandas as pd
import pytest

from nlp.signal_validation import _align

T0 = pd.Timestamp("2026-10-20 00:00")
W = 4


def _sent(*hours):
    idx = pd.DatetimeIndex(
        [T0 + pd.Timedelta(hours=h) for h in hours], name="created_at"
    )
    return pd.DataFrame({"weighted_sentiment": [0.1 * (i + 1) for i in range(len(hours))],
                         "message_count": 1}, index=idx)  # fmt: skip


def _price(n=6):
    idx = pd.DatetimeIndex(
        [T0 + pd.Timedelta(hours=W * i) for i in range(n)], name="open_time"
    )
    # price_return của khung mở lúc 4i = i (dễ đọc khi so)
    return pd.DataFrame({"close": 1.0, "price_return": [float(i) for i in range(n)]}, index=idx)  # fmt: skip


def test_lag0_cung_ky():
    a = _align(_sent(0, 8), _price(), W, 0)
    assert list(a["price_return"]) == [0.0, 2.0]  # khung [0,4) ↔ lợi nhuận [0,4)


def test_lag1_lay_khung_ke_tiep():
    a = _align(_sent(0, 8), _price(), W, 1)
    # sentiment [0,4) ↔ lợi nhuận [4,8) (dòng giá mở lúc 4); [8,12) ↔ [12,16)
    assert list(a["price_return"]) == [1.0, 3.0]
    assert list(a["timestamp"]) == [T0, T0 + pd.Timedelta(hours=8)]


def test_lag_vuot_du_lieu_thi_bo_diem():
    a = _align(_sent(0, 16), _price(n=5), W, 6)  # 24 giờ sau: chỉ có tới khung 16
    assert len(a) == 0


def test_lag_am_thi_raise():
    with pytest.raises(ValueError):
        _align(_sent(0), _price(), W, -1)
