"""
tests/integration/test_reconcile.py

data_pipeline/binance/reconcile.py: so sánh theo float (như pipeline) và cửa
sổ 1 nến. Biên mạng (Binance) giả lập ĐÚNG hành vi đã đo 2026-10-26:
get_historical_klines trả 0 nến khi start == end.
"""

from datetime import datetime, timezone

import pytest
from sqlalchemy import insert

from data_pipeline.binance.reconcile import compare, scan, summarize
from data_pipeline.models import OHLCV

D = datetime(2026, 10, 25)
MS = int(D.replace(tzinfo=timezone.utc).timestamp() * 1000)
DAY_MS = 86_400_000


def _kline(open_ms, close="111.5", volume="100195741.90000000"):
    return [open_ms, "100", "120", "90", close, volume, open_ms + DAY_MS - 1]


class FakeBinance:
    """Như Binance thật: chỉ trả nến có start <= open_time <= end, và start < end."""

    def __init__(self, klines):
        self.klines = klines

    async def get_historical_klines(self, symbol, interval, start_str, end_str):
        if start_str >= end_str:
            return []
        return [k for k in self.klines if start_str <= k[0] <= end_str]


def test_compare_float_va_chua_dong():
    rows = [(D, 100, 120, 90, 111.5, 100195741.90000001)]  # float lưu NUMERIC
    assert compare(rows, [_kline(MS)], now_ms=MS + 2 * DAY_MS)["mismatch"] == []
    r = compare(rows, [_kline(MS, close="112")], now_ms=MS + 2 * DAY_MS)
    assert len(r["mismatch"]) == 1
    r = compare(rows, [_kline(MS)], now_ms=MS + 3600_000)  # nến chưa đóng
    assert len(r["unclosed"]) == 1


@pytest.mark.asyncio
async def test_cua_so_mot_nen_khong_bao_nham(db_session):
    await db_session.execute(
        insert(OHLCV),
        [{"coin": "BTCUSDT", "timeframe": "1d", "open_time": D, "open": 100,
          "high": 120, "low": 90, "close": 111.5, "volume": 100195741.9}],
    )  # fmt: skip
    await db_session.commit()
    res = await scan(
        db_session.bind, FakeBinance([_kline(MS)]), ["BTCUSDT"], ["1d"], since=D
    )
    assert summarize(res) == {"mismatch": 0, "unclosed": 0, "not_on_binance": 0}
