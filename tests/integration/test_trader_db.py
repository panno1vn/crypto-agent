"""Bảng trader testnet (B9) trên Postgres thật (fixture db_session, create_all).

Bằng chứng (testnet_events, testnet_balance_snapshots) phải append-only; bảng
trạng thái (testnet_trades) chặn quyết định trùng và trạng thái vô nghĩa.
"""

import time
from datetime import datetime

import pytest
from sqlalchemy import insert, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from data_pipeline import models as M

NOW = datetime(2026, 12, 3, 10, 0)


async def _insert_signal(s) -> int:
    sid = (
        await s.execute(
            insert(M.SignalLog)
            .values(
                as_of=NOW,
                coin="BTCUSDT",
                strategy_version="v1.0",
                strategy_hash="a" * 64,
                code_version="6b0a3c9",
                direction="short",
                confidence=0.85,
                should_trade=True,
                technical_score=0.96,
                sentiment_available=False,
                news_status="no_data",
                entry_price=80377.21,
                stop_loss=80747.62,
                take_profit=79636.39,
                rr_ratio=2.0,
                risk_level="medium",
                inputs={},
                created_ts=time.time(),
            )
            .returning(M.SignalLog.id)
        )
    ).scalar_one()
    await s.commit()
    return sid


async def _wallet(s, name="cong-khai", is_public=True) -> int:
    wid = (
        await s.execute(
            insert(M.TraderWallet)
            .values(
                name=name,
                api_key_enc="gAAAA-token-gia",
                private_key_enc="gAAAA-token-gia",
                key_tail="ZD6J",
                is_public=is_public,
                autotrade=False,
                created_at=NOW,
            )
            .returning(M.TraderWallet.id)
        )
    ).scalar_one()
    await s.commit()
    return wid


def _trade(wid, sid, **over) -> dict:
    row = dict(
        wallet_id=wid,
        signal_id=sid,
        trader_version="t1",
        symbol="BTCUSDT",
        decision="enter",
        skip_reason=None,
        status="open",
        side="SELL",
        qty="0.012",
        sl_trigger="80747.6",
        tp_trigger="79636.4",
        entry_avg_price="80370.1",
        opened_at=NOW,
        created_ts=time.time(),
        updated_ts=time.time(),
    )
    row.update(over)
    return row


async def _event(s, wid, sid=None, kind="decision") -> None:
    await s.execute(
        insert(M.TraderEvent).values(
            wallet_id=wid,
            signal_id=sid,
            trader_version="t1",
            kind=kind,
            ts=time.time(),
            data={"qty": "0.012"},
        )
    )
    await s.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE testnet_events SET kind = 'sua'",
        "DELETE FROM testnet_events",
        "TRUNCATE testnet_events",
    ],
)
async def test_events_append_only(db_session, sql):
    wid = await _wallet(db_session)
    await _event(db_session, wid)
    with pytest.raises(DBAPIError, match="append-only"):
        await db_session.execute(text(sql))
    await db_session.rollback()
    assert (await db_session.execute(select(M.TraderEvent.kind))).scalar_one() == (
        "decision"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE testnet_balance_snapshots SET wallet_balance = 1",
        "DELETE FROM testnet_balance_snapshots",
    ],
)
async def test_snapshot_append_only(db_session, sql):
    wid = await _wallet(db_session)
    await db_session.execute(
        insert(M.TraderBalanceSnapshot).values(
            wallet_id=wid,
            ts=time.time(),
            wallet_balance="5000",
            available_balance="5000",
            unrealized_pnl="0",
        )
    )
    await db_session.commit()
    with pytest.raises(DBAPIError, match="append-only"):
        await db_session.execute(text(sql))
    await db_session.rollback()


@pytest.mark.asyncio
async def test_trades_sua_duoc_trang_thai(db_session):
    wid = await _wallet(db_session)
    sid = await _insert_signal(db_session)
    await db_session.execute(insert(M.TraderTrade).values(**_trade(wid, sid)))
    await db_session.commit()
    await db_session.execute(
        text(
            "UPDATE testnet_trades SET status='closed', exit_reason='sl', "
            "closed_at=:t, exit_avg_price='80747.6'"
        ),
        {"t": NOW},
    )
    await db_session.commit()
    st = (await db_session.execute(select(M.TraderTrade.status))).scalar_one()
    assert st == "closed"


@pytest.mark.asyncio
async def test_mot_tin_hieu_mot_quyet_dinh_moi_vi(db_session):
    wid = await _wallet(db_session)
    sid = await _insert_signal(db_session)
    await db_session.execute(insert(M.TraderTrade).values(**_trade(wid, sid)))
    await db_session.commit()
    with pytest.raises(IntegrityError, match="uq_testnet_trades_wallet_signal"):
        await db_session.execute(insert(M.TraderTrade).values(**_trade(wid, sid)))
    await db_session.rollback()
    # ví khác thì được
    w2 = await _wallet(db_session, name="thu", is_public=False)
    await db_session.execute(insert(M.TraderTrade).values(**_trade(w2, sid)))
    await db_session.commit()


@pytest.mark.asyncio
async def test_chi_mot_vi_cong_khai(db_session):
    await _wallet(db_session, "a", True)
    await _wallet(db_session, "b", False)
    await _wallet(db_session, "c", False)  # nhiều ví riêng: được
    with pytest.raises(IntegrityError, match="uq_testnet_wallets_one_public"):
        await _wallet(db_session, "d", True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "over,ck",
    [
        (dict(decision="skip", status="open", skip_reason="qua_han"), "skip"),
        (dict(decision="skip", status="skipped", skip_reason=None), "skip"),
        (dict(decision="enter", status="skipped", skip_reason=None), "skip"),
        (dict(status="closed"), "closed"),  # đóng mà không có lý do/giờ đóng
        (dict(exit_reason="sl", closed_at=NOW), "closed"),  # có lý do mà chưa closed
        (dict(status="dang_mo"), "status"),
        (dict(status="closed", exit_reason="lo", closed_at=NOW), "exit_reason"),
    ],
)
async def test_trang_thai_vo_nghia_bi_chan(db_session, over, ck):
    wid = await _wallet(db_session)
    sid = await _insert_signal(db_session)
    with pytest.raises(IntegrityError, match=f"ck_testnet_trades_{ck}"):
        await db_session.execute(
            insert(M.TraderTrade).values(**_trade(wid, sid, **over))
        )
    await db_session.rollback()


@pytest.mark.asyncio
async def test_skip_hop_le(db_session):
    wid = await _wallet(db_session)
    sid = await _insert_signal(db_session)
    await db_session.execute(
        insert(M.TraderTrade).values(
            **_trade(
                wid,
                sid,
                decision="skip",
                status="skipped",
                skip_reason="gia_da_chay",
                side=None,
                qty=None,
                entry_avg_price=None,
                opened_at=None,
            )
        )
    )
    await db_session.commit()
