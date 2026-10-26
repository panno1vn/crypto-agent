"""
tests/integration/test_advisory_pipeline.py

agent/advisory_pipeline.latest_close trên Postgres thật (crypto_agent_test,
fixture db_session ở conftest.py gốc). Phần còn lại của chuỗi chạy end-to-end
bằng scripts/manual/run_n35_e2e.py (cần OHLCV + Chroma + Ollama thật).
"""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import insert

from agent.advisory_pipeline import AdvisoryDataError, latest_close
from data_pipeline.models import OHLCV

T0 = datetime(2026, 10, 1, 0, 0)


def _candle(hour: int, close: float, tf: str = "1h") -> dict:
    return {
        "coin": "BTCUSDT",
        "timeframe": tf,
        "open_time": T0 + timedelta(hours=hour),
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "volume": 1.0,
    }


@pytest.mark.asyncio
async def test_lay_nen_1h_da_dong_gan_nhat_tai_as_of(db_session):
    await db_session.execute(
        insert(OHLCV),
        [
            _candle(0, 100.0),
            _candle(1, 101.0),
            _candle(2, 102.0),
            _candle(1, 999.0, "4h"),
        ],
    )
    await db_session.commit()
    # 01:30: nến mở 01:00 còn chạy tới 02:00 → dùng nến 00:00 (bản trước
    # 2026-10-26 trả 101.0 — giá của nến chưa đóng).
    assert (
        await latest_close(db_session, "BTCUSDT", T0 + timedelta(hours=1, minutes=30))
        == 100.0
    )
    assert await latest_close(db_session, "BTCUSDT", T0 + timedelta(hours=2)) == 101.0
    assert await latest_close(db_session, "BTCUSDT", T0 + timedelta(hours=5)) == 102.0


@pytest.mark.asyncio
async def test_khong_co_nen_thi_raise(db_session):
    await db_session.execute(insert(OHLCV), [_candle(3, 100.0)])
    await db_session.commit()
    with pytest.raises(AdvisoryDataError):
        await latest_close(db_session, "BTCUSDT", T0)  # mọi nến đều sau as_of
    with pytest.raises(AdvisoryDataError):
        await latest_close(db_session, "ETHUSDT", T0 + timedelta(hours=10))


@pytest.mark.asyncio
async def test_nen_qua_cu_thi_raise_khong_tu_van_tren_gia_cu(db_session):
    # Stack tắt nhiều ngày (2026-10-18 → 10-24) thì nến mới nhất cũ hàng ngày;
    # advisory không được lặng lẽ tính trên giá đó.
    await db_session.execute(insert(OHLCV), [_candle(0, 100.0)])
    await db_session.commit()
    assert await latest_close(db_session, "BTCUSDT", T0 + timedelta(hours=2)) == 100.0
    with pytest.raises(AdvisoryDataError, match="cũ"):
        await latest_close(db_session, "BTCUSDT", T0 + timedelta(hours=3, minutes=1))
