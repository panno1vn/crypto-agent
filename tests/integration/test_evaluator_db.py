"""
tests/integration/test_evaluator_db.py

agent/evaluator.evaluate_due trên Postgres test thật: chọn đúng tín hiệu đến
hạn, ghi signal_outcomes 1 lần, thiếu nến thì raise mà không chặn tín hiệu khác.
"""

import time
from datetime import datetime, timedelta

import pytest
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from agent.evaluator import (
    EVALUATOR_VERSION,
    HORIZON,
    STEP_15M,
    EvaluationDataError,
    evaluate_due,
)
from data_pipeline.models import OHLCV, SignalLog, SignalOutcome

AS_OF = datetime(2026, 10, 20, 12, 0)
DUE = AS_OF + HORIZON + timedelta(hours=1)


@pytest.fixture
def factory(db_session):
    return async_sessionmaker(db_session.bind, expire_on_commit=False)


def _ohlcv(coin: str, skip_15m: int | None = None) -> list[dict]:
    rows = []
    for i in range(int(HORIZON / STEP_15M)):
        if i == skip_15m:
            continue
        hi = 104.5 if i == 40 else 100.0  # nến 15m thứ 41 chạm TP 104
        rows.append({"coin": coin, "timeframe": "15m", "open_time": AS_OF + i * STEP_15M,
                     "open": 100, "high": hi, "low": 100, "close": 100, "volume": 1})  # fmt: skip
    for h in range(72):
        rows.append({"coin": coin, "timeframe": "1h", "open_time": AS_OF + timedelta(hours=h),
                     "open": 100, "high": 100, "low": 100, "close": 101.0, "volume": 1})  # fmt: skip
    return rows


def _signal(coin: str, trade: bool) -> dict:
    return {
        "as_of": AS_OF, "coin": coin, "strategy_version": "v1.0-dev",
        "strategy_hash": "a" * 64, "code_version": "src-test",
        "direction": "long", "confidence": 0.85 if trade else 0.3,
        "should_trade": trade, "technical_score": 0.9, "sentiment_score": None,
        "news_score": None, "sentiment_available": False, "news_status": "no_data",
        "entry_price": 100.0 if trade else None, "stop_loss": 98.0 if trade else None,
        "take_profit": 104.0 if trade else None, "rr_ratio": 2.0 if trade else None,
        "risk_level": "medium" if trade else None,
        "inputs": {"close": 100.0}, "created_ts": time.time(),
    }  # fmt: skip


async def _seed(factory, skip_15m_btc: int | None = None):
    async with factory() as s:
        await s.execute(
            insert(OHLCV), _ohlcv("BTCUSDT", skip_15m_btc) + _ohlcv("ETHUSDT")
        )
        await s.execute(
            insert(SignalLog), [_signal("BTCUSDT", True), _signal("ETHUSDT", False)]
        )
        await s.commit()


async def _outcomes(factory):
    async with factory() as s:
        res = await s.execute(select(SignalOutcome).order_by(SignalOutcome.signal_id))
        return res.scalars().all()


@pytest.mark.asyncio
async def test_cham_tin_hieu_den_han_mot_lan(factory):
    await _seed(factory)
    assert await evaluate_due(factory, DUE - timedelta(minutes=1)) == 0  # chưa đến hạn
    assert await evaluate_due(factory, DUE) == 2
    rows = await _outcomes(factory)
    assert [r.outcome for r in rows] == ["tp", "no_trade"]
    assert float(rows[0].exit_price) == 104.0 and rows[0].bars_to_exit == 41
    assert float(rows[0].return_pct) == pytest.approx(3.8)
    # nến 15m kết thúc đóng ở 100 = entry → mua & giữ chỉ còn phí
    assert float(rows[0].bh_return_pct) == pytest.approx(-0.2)
    assert rows[1].bh_return_pct is None
    assert float(rows[1].fwd_return_72h) == pytest.approx(1.0)
    assert all(r.evaluator_version == EVALUATOR_VERSION for r in rows)
    assert await evaluate_due(factory, DUE + timedelta(days=1)) == 0  # không chấm lại


@pytest.mark.asyncio
async def test_thieu_nen_raise_nhung_van_cham_coin_khac(factory):
    await _seed(factory, skip_15m_btc=100)  # BTC (có lệnh) thiếu 1 nến 15m
    with pytest.raises(EvaluationDataError, match="1 tín hiệu thiếu dữ liệu"):
        await evaluate_due(factory, DUE)
    rows = await _outcomes(factory)
    assert [r.outcome for r in rows] == ["no_trade"]  # ETH vẫn được chấm
