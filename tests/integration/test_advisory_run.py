"""
tests/integration/test_advisory_run.py

Lượt advisory theo giờ (agent/advisory_run.py) trên Postgres test thật. Biên
cần mạng (compute_signal gọi Chroma/reranker, explain gọi LLM) thay bằng hàm
giả lập; DB, trigger, ràng buộc là thật.
"""

import dataclasses
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from agent.advisory import ExplanationResult
from agent.advisory_pipeline import AdvisoryDataError, SignalRecord
from agent.advisory_run import explain_signals, hour_floor, log_signals
from agent.agent_output import build_agent_output
from agent.ledger import LedgerIntegrityError, record_from_row
from agent.risk_manager import RiskLevel, TradeSetup
from agent.signal_aggregator import FinalSignal, SignalWeights
from data_pipeline.models import Advisory, SignalLog

AS_OF = datetime(2026, 10, 26, 12, 0)
COINS = ("BTCUSDT", "BNBUSDT")
HASH = "9" * 64


def _record(coin: str, as_of: datetime, trade: bool = True) -> SignalRecord:
    final = FinalSignal(
        coin=coin,
        direction="short" if trade else "long",
        confidence=0.85 if trade else 0.31999,
        should_trade=trade,
        technical_score=0.92034,
        sentiment_score=-0.32 if trade else None,
        news_score=None,
        sentiment_available=trade,
        news_status="confirmed" if trade else "no_data",
        weights_used=SignalWeights(0.85, 0.15, 0.0)
        if trade
        else SignalWeights(1.0, 0.0, 0.0),
        reasoning="thử",
    )
    setup = (
        TradeSetup(
            direction="short",
            risk_level=RiskLevel.MEDIUM,
            entry_price=80416.01,
            stop_loss=80786.123456789,
            take_profit=79675.783086,
            atr=246.74,
            sl_distance=370.113456789,
            rr_ratio=2.0,
            quantity=0.0124,
            position_notional=997.16,
            risk_amount=4.59,
            capped_by_balance=True,
            nearest_support=79900.5,
            nearest_resistance=None,
            tp_obstructed_by=None,
        )
        if trade
        else None
    )
    inputs = {
        "candle_open": {"1h": (as_of - timedelta(hours=1)).isoformat()},
        "sentiment_message_count": 5,
    }
    return SignalRecord(coin, as_of, 80416.01, final, setup, inputs)


@pytest.fixture
def factory(db_session):
    return async_sessionmaker(db_session.bind, expire_on_commit=False)


def _compute(calls: list, stale: bool = False):
    async def compute(session, coin, *, account_balance, as_of):
        calls.append(coin)
        r = _record(coin, as_of, trade=coin == "BTCUSDT")
        if stale:
            r.inputs["candle_open"]["1h"] = (as_of - timedelta(hours=2)).isoformat()
        return r

    return compute


async def _log(factory, calls, **kw):
    return await log_signals(
        factory,
        as_of=AS_OF,
        strategy_version="v1.0-dev",
        strategy_hash=HASH,
        code_version="src-test",
        coins=COINS,
        compute=_compute(calls, **kw),
    )


def test_hour_floor():
    assert hour_floor(datetime(2026, 10, 26, 12, 35, tzinfo=timezone.utc)) == AS_OF
    plus7 = timezone(timedelta(hours=7))
    assert hour_floor(datetime(2026, 10, 26, 19, 35, tzinfo=plus7)) == AS_OF
    with pytest.raises(ValueError):
        hour_floor(datetime(2026, 10, 26, 12, 35))


@pytest.mark.asyncio
async def test_ghi_moc_mot_lan_chay_lai_giu_ban_dau(factory):
    calls = []
    first = await _log(factory, calls)
    assert [r.coin for r in first] == list(COINS) and calls == list(COINS)
    again = await _log(factory, calls)  # retry cùng mốc: KHÔNG tính lại
    assert calls == list(COINS)
    assert [r.id for r in again] == [r.id for r in first]


@pytest.mark.asyncio
async def test_nen_1h_chua_co_thi_khong_ghi(factory):
    with pytest.raises(AdvisoryDataError, match="OHLCV sync trễ"):
        await _log(factory, [], stale=True)
    async with factory() as s:
        assert (await s.execute(select(func.count(SignalLog.id)))).scalar_one() == 0


@pytest.mark.asyncio
async def test_moc_ghi_do_thi_raise(factory):
    await log_signals(
        factory,
        as_of=AS_OF,
        strategy_version="v1.0-dev",
        strategy_hash=HASH,
        code_version="src-test",
        coins=("BTCUSDT",),
        compute=_compute([]),
    )
    with pytest.raises(LedgerIntegrityError, match="ghi dở"):
        await _log(factory, [])


@pytest.mark.asyncio
async def test_dung_lai_tu_so_khop_ban_goc(factory):
    rows = await _log(factory, [])
    for row in rows:
        got = record_from_row(row)
        want = _record(row.coin, AS_OF, trade=row.coin == "BTCUSDT")
        assert got.final == want.final
        assert got.setup == want.setup  # cả nearest_support / float đầy đủ
        assert got.close == want.close


def test_cot_lech_json_thi_raise():
    r = _record("BTCUSDT", AS_OF)
    row = SimpleNamespace(
        id=1,
        coin="BTCUSDT",
        as_of=AS_OF,
        direction="short",
        should_trade=True,
        news_status="confirmed",
        sentiment_available=True,
        confidence=0.70,  # JSON nói 0.85
        technical_score=0.9203,
        sentiment_score=-0.32,
        entry_price=r.setup.entry_price,
        stop_loss=r.setup.stop_loss,
        take_profit=r.setup.take_profit,
        inputs={
            **r.inputs,
            "close": r.close,
            "final_signal": dataclasses.asdict(r.final),
            "trade_setup": {
                **dataclasses.asdict(r.setup),
                "risk_level": "medium",
            },
        },
    )
    with pytest.raises(LedgerIntegrityError, match="confidence"):
        record_from_row(row)


@pytest.mark.asyncio
async def test_giai_thich_tu_so_chi_lam_dong_con_thieu(factory):
    await _log(factory, [])
    seen = []

    def explain(client, record, *, strategy_version):
        seen.append(record.coin)
        status = "ok" if record.coin == "BTCUSDT" else "llm_error"
        expl = ExplanationResult(
            status,
            "Hiện có tín hiệu bán." if status == "ok" else None,
            "qwen2.5:3b",
            1,
        )
        out = build_agent_output(
            record.final,
            record.setup,
            record.as_of,
            expl,
            prompt_sha256="c" * 64,
            strategy_version=strategy_version,
        )
        return out, ["kenh:1"], 1.2 if status == "ok" else None

    n = await explain_signals(
        factory, None, as_of=AS_OF, strategy_version="v1.0-dev", explain=explain
    )
    assert n == 2 and sorted(seen) == sorted(COINS)
    again = await explain_signals(
        factory, None, as_of=AS_OF, strategy_version="v1.0-dev", explain=explain
    )
    assert again == 0  # không giải thích lại
    async with factory() as s:
        rows = (await s.execute(select(Advisory).order_by(Advisory.id))).scalars().all()
    assert [r.explanation_status for r in rows] == ["ok", "llm_error"]
    assert rows[1].llm_latency_s is None
