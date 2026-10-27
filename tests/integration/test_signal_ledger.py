"""
tests/integration/test_signal_ledger.py

Sổ tín hiệu append-only (MVP tuần 6, docs/MVP_DESIGN.md §3.2) trên Postgres
thật (crypto_agent_test, fixture db_session ở conftest.py gốc — tạo bảng bằng
Base.metadata.create_all, nên trigger phải đi theo model, không chỉ migration).
"""

import time
from datetime import datetime

import pytest
from sqlalchemy import insert, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from data_pipeline.models import (
    Advisory,
    BotUser,
    SignalCorrection,
    SignalLog,
    SignalOutcome,
)

AS_OF = datetime(2026, 10, 25, 15, 0)


def _signal(**over) -> dict:
    row = {
        "as_of": AS_OF,
        "coin": "BTCUSDT",
        "strategy_version": "v1.0",
        "strategy_hash": "a" * 64,
        "code_version": "6b0a3c9",
        "direction": "short",
        "confidence": 0.85,
        "should_trade": True,
        "technical_score": 0.96,
        "sentiment_score": None,
        "news_score": None,
        "sentiment_available": False,
        "news_status": "no_data",
        "entry_price": 80377.21,
        "stop_loss": 80747.62,
        "take_profit": 79636.39,
        "rr_ratio": 2.0,
        "risk_level": "medium",
        "inputs": {"last_1h_open": "2026-10-25T14:00:00"},
        "created_ts": time.time(),
    }
    row.update(over)
    return row


async def _insert_signal(session, **over) -> int:
    sid = (
        await session.execute(
            insert(SignalLog).values(**_signal(**over)).returning(SignalLog.id)
        )
    ).scalar_one()
    await session.commit()
    return sid


@pytest.mark.asyncio
async def test_ghi_duoc_tin_hieu_co_va_khong_lenh(db_session):
    await _insert_signal(db_session)
    await _insert_signal(
        db_session,
        coin="BNBUSDT",
        direction="long",
        confidence=0.32,
        should_trade=False,
        entry_price=None,
        stop_loss=None,
        take_profit=None,
        rr_ratio=None,
        risk_level=None,
    )
    n = (await db_session.execute(select(SignalLog.id))).all()
    assert len(n) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE signal_log SET confidence = 0.10",
        "DELETE FROM signal_log",
        "TRUNCATE signal_log CASCADE",
    ],
)
async def test_signal_log_cam_sua_xoa(db_session, sql):
    await _insert_signal(db_session)
    with pytest.raises(DBAPIError, match="append-only"):
        await db_session.execute(text(sql))
    await db_session.rollback()
    row = (await db_session.execute(select(SignalLog.confidence))).scalar_one()
    assert float(row) == 0.85


@pytest.mark.asyncio
async def test_bang_phu_cung_append_only(db_session):
    sid = await _insert_signal(db_session)
    await db_session.execute(
        insert(Advisory).values(
            signal_id=sid,
            message="Hiện có tín hiệu bán. Đây không phải lời khuyên đầu tư.",
            explanation_status="ok",
            model="qwen2.5:3b",
            prompt_sha256="b" * 64,
            news_ids=[],
            llm_latency_s=1.5,
            created_ts=time.time(),
        )
    )
    await db_session.execute(
        insert(SignalCorrection).values(
            signal_id=sid, reason="thử", created_ts=time.time()
        )
    )
    await db_session.commit()
    for sql in (
        "UPDATE advisories SET message = 'sửa'",
        "DELETE FROM signal_corrections",
    ):
        with pytest.raises(DBAPIError, match="append-only"):
            await db_session.execute(text(sql))
        await db_session.rollback()


@pytest.mark.asyncio
async def test_co_lenh_thi_phai_du_truong_lenh(db_session):
    with pytest.raises(IntegrityError, match="ck_signal_log_trade_fields"):
        await _insert_signal(db_session, stop_loss=None)
    await db_session.rollback()
    with pytest.raises(IntegrityError, match="ck_signal_log_trade_fields"):
        await _insert_signal(db_session, should_trade=False)  # còn entry/SL/TP
    await db_session.rollback()


@pytest.mark.asyncio
async def test_neutral_khong_duoc_co_lenh(db_session):
    with pytest.raises(IntegrityError, match="ck_signal_log_neutral_no_trade"):
        await _insert_signal(db_session, direction="neutral")
    await db_session.rollback()


@pytest.mark.asyncio
async def test_mot_coin_mot_moc_mot_version(db_session):
    await _insert_signal(db_session)
    with pytest.raises(IntegrityError, match="uq_signal_log_coin_asof_version"):
        await _insert_signal(db_session)
    await db_session.rollback()
    await _insert_signal(db_session, strategy_version="v1.1")  # version khác: được


@pytest.mark.asyncio
async def test_outcome_no_trade_khong_co_truong_thoat_lenh(db_session):
    sid = await _insert_signal(db_session)
    base = {
        "signal_id": sid,
        "evaluator_version": "e1",
        "fwd_return_4h": -0.5,
        "fwd_return_24h": -1.0,
        "fwd_return_72h": 2.0,
        "evaluated_ts": time.time(),
    }
    with pytest.raises(IntegrityError, match="ck_signal_outcomes_trade_fields"):
        await db_session.execute(
            insert(SignalOutcome).values(**base, outcome="no_trade", exit_price=1.0)
        )
    await db_session.rollback()
    with pytest.raises(IntegrityError, match="ck_signal_outcomes_trade_fields"):
        await db_session.execute(insert(SignalOutcome).values(**base, outcome="tp"))
    await db_session.rollback()


@pytest.mark.asyncio
async def test_outcome_bh_return_khop_co_lenh(db_session):
    sid = await _insert_signal(db_session)
    base = {
        "signal_id": sid,
        "fwd_return_4h": -0.5,
        "fwd_return_24h": -1.0,
        "fwd_return_72h": 2.0,
        "evaluated_ts": time.time(),
    }
    trade = {"outcome": "tp", "exit_time": datetime(2026, 10, 27), "exit_price": 1.0,
             "return_pct": 3.8, "bars_to_exit": 5}  # fmt: skip
    # e2: lệnh thiếu bh → chặn; không lệnh có bh → chặn
    with pytest.raises(IntegrityError, match="ck_signal_outcomes_bh"):
        await db_session.execute(
            insert(SignalOutcome).values(**base, **trade, evaluator_version="e2")
        )
    await db_session.rollback()
    with pytest.raises(IntegrityError, match="ck_signal_outcomes_bh"):
        await db_session.execute(
            insert(SignalOutcome).values(
                **base, evaluator_version="e2", outcome="no_trade", bh_return_pct=0.1
            )
        )
    await db_session.rollback()
    # e1 được miễn (cách chấm cũ không tính cột này)
    await db_session.execute(
        insert(SignalOutcome).values(**base, **trade, evaluator_version="e1")
    )
    await db_session.commit()


@pytest.mark.asyncio
async def test_bot_users_cap_nhat_duoc(db_session):
    now = datetime(2026, 10, 26, 12, 0)
    await db_session.execute(
        insert(BotUser).values(
            telegram_user_id=123,
            subscribed=False,
            created_at=now,
            updated_at=now,
        )
    )
    await db_session.commit()
    await db_session.execute(
        update(BotUser).where(BotUser.telegram_user_id == 123).values(subscribed=True)
    )
    await db_session.commit()
    assert (await db_session.execute(select(BotUser.subscribed))).scalar_one() is True
