"""
agent/advisory_run.py

Một lượt advisory theo giờ — lõi của dag_advisory (docs/MVP_DESIGN.md §3.1).

    log_signals      tính 5 coin (không LLM) → ghi signal_log trong 1 transaction
    explain_signals  mọi dòng sổ của mốc chưa có giải thích → LLM → advisories

Retry an toàn: mốc đã ghi thì giữ bản đầu (sổ bất biến), không tính lại; giải
thích luôn dựng từ dòng sổ (ledger.record_from_row), chỉ làm dòng còn thiếu.

as_of = giờ tròn. Nến 1h [as_of − 1h, as_of) phải có trước khi ghi — thiếu là
OHLCV sync trễ → raise (Airflow retry), không ghi tín hiệu tính trên nến cũ.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from agent.advisory_pipeline import (
    AdvisoryDataError,
    SignalRecord,
    compute_signal,
    explain_record,
)
from agent.ledger import (
    LedgerIntegrityError,
    advisory_row,
    insert_advisory_row,
    insert_signal_rows,
    record_from_row,
    signal_log_row,
    signals_at,
    signals_without_advisory,
)
from data_pipeline.logger import get_logger
from data_pipeline.models import SignalLog

logger = get_logger(__name__)

COINS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT")
# Số dư THAM CHIẾU để minh họa khối lượng lệnh (advisory không giữ tiền ai).
ACCOUNT_BALANCE_REF = 1000.0

ComputeFn = Callable[..., Awaitable[SignalRecord]]


def hour_floor(dt: datetime) -> datetime:
    """Mốc aware (Airflow data_interval_end) → giờ tròn naive UTC. Naive → raise."""
    if dt.tzinfo is None:
        raise ValueError("cần datetime có múi giờ (Airflow trả aware UTC)")
    u = dt.astimezone(timezone.utc)
    return datetime(u.year, u.month, u.day, u.hour)


async def log_signals(
    session_factory,
    *,
    as_of: datetime,
    strategy_version: str,
    strategy_hash: str,
    code_version: str,
    coins: tuple[str, ...] = COINS,
    compute: ComputeFn = compute_signal,
) -> list[SignalLog]:
    if as_of != as_of.replace(minute=0, second=0, microsecond=0) or as_of.tzinfo:
        raise ValueError(f"as_of phải là giờ tròn naive UTC: {as_of}")
    async with session_factory() as s:
        existing = await signals_at(s, as_of, strategy_version)
    if existing:
        if sorted(r.coin for r in existing) != sorted(coins):
            raise LedgerIntegrityError(
                f"mốc {as_of} {strategy_version} ghi dở: {[r.coin for r in existing]}"
            )
        logger.info(f"[LEDGER] {as_of} {strategy_version}: đã ghi, giữ bản đầu")
        return existing

    records = []
    async with session_factory() as s:
        for coin in coins:
            records.append(
                await compute(s, coin, account_balance=ACCOUNT_BALANCE_REF, as_of=as_of)
            )
    expected = (as_of - timedelta(hours=1)).isoformat()
    stale = [r.coin for r in records if r.inputs["candle_open"]["1h"] != expected]
    if stale:
        raise AdvisoryDataError(
            f"nến 1h mở {expected} chưa có cho {stale} — OHLCV sync trễ? Không ghi sổ."
        )

    now = time.time()
    rows = [
        signal_log_row(
            r,
            strategy_version=strategy_version,
            strategy_hash=strategy_hash,
            code_version=code_version,
            created_ts=now,
        )
        for r in records
    ]
    async with session_factory() as s:
        await insert_signal_rows(s, rows)
        await s.commit()
        logged = await signals_at(s, as_of, strategy_version)
    logger.info(
        f"[LEDGER] {as_of} {strategy_version}: ghi {len(logged)} tín hiệu "
        f"({sum(r.should_trade for r in logged)} có lệnh)"
    )
    return logged


async def explain_signals(
    session_factory,
    client: Any,
    *,
    as_of: datetime,
    strategy_version: str,
    explain: Callable[..., Any] = explain_record,
) -> int:
    """Giải thích mọi dòng sổ của mốc còn thiếu advisory. Trả số dòng đã làm."""
    async with session_factory() as s:
        pending = await signals_without_advisory(s, as_of, strategy_version)
    for row in pending:
        record = record_from_row(row)
        out, news_ids, latency = explain(
            client, record, strategy_version=strategy_version
        )
        async with session_factory() as s:
            await insert_advisory_row(
                s, advisory_row(row.id, out, news_ids, latency, time.time())
            )
            await s.commit()
    return len(pending)
