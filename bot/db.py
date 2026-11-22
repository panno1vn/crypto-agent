"""
bot/db.py

Truy vấn của bot (SQLAlchemy 2.0 async — bot chạy container riêng, không bị
pin 1.4 như Airflow). Bot chỉ ĐỌC signal_log / advisories / signal_outcomes;
chỉ GHI bot_users, bot_push_cursor, bot_heartbeat, bot_feedback, bot_command_log
(MVP_DESIGN §3.6: role bot_rw).

Hàm ở đây KHÔNG commit — người gọi commit (1 lệnh = 1 transaction).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from data_pipeline.models import (
    Advisory,
    BotCommandLog,
    BotFeedback,
    BotHeartbeat,
    BotPushCursor,
    BotUser,
    SignalLog,
    SignalOutcome,
)


async def get_user(session, user_id: int) -> Optional[BotUser]:
    return await session.get(BotUser, user_id)


async def ensure_user(session, user_id: int, now: datetime) -> None:
    """Tạo dòng bot_users lúc /start (chưa đồng ý, chưa theo dõi); có rồi thì giữ."""
    await session.execute(
        pg_insert(BotUser)
        .values(
            telegram_user_id=user_id,
            consent_at=None,
            consent_text_sha256=None,
            subscribed=False,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_nothing(index_elements=["telegram_user_id"])
    )


async def record_consent(
    session, user_id: int, consent_sha256: str, now: datetime
) -> bool:
    """False khi chưa có dòng (chưa /start → chưa được hiển thị điều khoản)."""
    user = await get_user(session, user_id)
    if user is None:
        return False
    user.consent_at = now
    user.consent_text_sha256 = consent_sha256
    user.updated_at = now
    return True


# Khóa của pg_advisory_xact_lock cho /dongy (số bất kỳ, cố định, chỉ bot dùng).
CONSENT_LOCK_KEY = 2026112101


async def lock_consent(session) -> None:
    """
    Giữ tới hết transaction: đếm số người + ghi đồng ý thành MỘT bước nguyên
    tử. Không có khóa, hai /dongy cùng lúc ở 49/50 đều thấy 49 → 51 người.
    (PTB mặc định xử lý update tuần tự, nhưng giới hạn không được dựa vào
    một mặc định của thư viện.)
    """
    await session.execute(select(func.pg_advisory_xact_lock(CONSENT_LOCK_KEY)))


async def count_consented(session) -> int:
    """Số người TỪNG /dongy (mọi bản điều khoản) — chỗ đã dùng của giới hạn A."""
    return (
        await session.execute(
            select(func.count()).where(BotUser.consent_at.is_not(None))
        )
    ).scalar_one()


async def set_subscribed(session, user_id: int, value: bool, now: datetime) -> None:
    user = await get_user(session, user_id)
    if user is None:
        raise LookupError(f"bot_users không có {user_id}")
    user.subscribed = value
    user.updated_at = now


async def count_feedback_since(session, user_id: int, since: datetime) -> int:
    return (
        await session.execute(
            select(func.count()).where(
                BotFeedback.telegram_user_id == user_id,
                BotFeedback.created_at >= since,
            )
        )
    ).scalar_one()


async def add_feedback(session, user_id: int, text_: str, now: datetime) -> int:
    row = BotFeedback(telegram_user_id=user_id, text=text_, created_at=now)
    session.add(row)
    await session.flush()
    return row.id


async def pending_feedback(session, limit: int) -> list[BotFeedback]:
    """Góp ý chưa chuyển cho Pan, cũ trước."""
    res = await session.execute(
        select(BotFeedback)
        .where(BotFeedback.forwarded_at.is_(None))
        .order_by(BotFeedback.id)
        .limit(limit)
    )
    return list(res.scalars())


async def mark_forwarded(session, feedback_id: int, now: datetime) -> None:
    row = await session.get(BotFeedback, feedback_id)
    if row is None:
        raise LookupError(f"bot_feedback không có {feedback_id}")
    row.forwarded_at = now


async def log_command(session, command: str, user_hash: str, now: datetime) -> None:
    session.add(BotCommandLog(command=command, user_hash=user_hash, created_at=now))


async def latest_signal(
    session, coin: str, strategy_version: str
) -> Optional[tuple[SignalLog, Optional[Advisory]]]:
    row = (
        await session.execute(
            select(SignalLog, Advisory)
            .outerjoin(Advisory, Advisory.signal_id == SignalLog.id)
            .where(
                SignalLog.coin == coin,
                SignalLog.strategy_version == strategy_version,
            )
            .order_by(SignalLog.as_of.desc())
            .limit(1)
        )
    ).first()
    return None if row is None else (row[0], row[1])


async def latest_signals(
    session, coins: tuple[str, ...], strategy_version: str
) -> list[SignalLog]:
    """Dòng mới nhất của từng coin (theo as_of), sắp theo thứ tự `coins`."""
    rows = (
        (
            await session.execute(
                select(SignalLog)
                .where(
                    SignalLog.coin.in_(coins),
                    SignalLog.strategy_version == strategy_version,
                )
                .order_by(SignalLog.coin, SignalLog.as_of.desc())
                .distinct(SignalLog.coin)  # DISTINCT ON (coin) của Postgres
            )
        )
        .scalars()
        .all()
    )
    order = {c: i for i, c in enumerate(coins)}
    return sorted(rows, key=lambda r: order[r.coin])


async def outcome_rows(session, strategy_version: str) -> list[Any]:
    """1 dòng / tín hiệu đã chấm của chiến lược này (đầu vào bot.format.compute_stats)."""
    res = await session.execute(
        select(
            SignalOutcome.evaluator_version,
            SignalOutcome.outcome,
            SignalOutcome.return_pct,
            SignalOutcome.fwd_return_24h,
            SignalOutcome.bh_return_pct,
            SignalLog.direction,
        )
        .join(SignalLog, SignalLog.id == SignalOutcome.signal_id)
        .where(SignalLog.strategy_version == strategy_version)
        .order_by(SignalOutcome.id)
    )
    return list(res.all())


# --------------------------------------------------------------------------
# Đẩy tin
# --------------------------------------------------------------------------


async def get_cursor(session, name: str) -> Optional[int]:
    row = await session.get(BotPushCursor, name)
    return None if row is None else row.last_advisory_id


async def max_advisory_id(session) -> int:
    return (await session.execute(select(func.max(Advisory.id)))).scalar_one() or 0


async def init_cursor(session, name: str, value: int, now: datetime) -> None:
    session.add(BotPushCursor(name=name, last_advisory_id=value, updated_at=now))


async def set_cursor(session, name: str, value: int, now: datetime) -> None:
    row = await session.get(BotPushCursor, name)
    if row is None:
        raise LookupError(f"bot_push_cursor không có {name!r}")
    if value < row.last_advisory_id:
        raise ValueError(f"mốc đẩy tin lùi: {row.last_advisory_id} → {value}")
    row.last_advisory_id = value
    row.updated_at = now


async def advisories_after(
    session, after_id: int, strategy_version: str, limit: int
) -> list[tuple[Advisory, SignalLog]]:
    res = await session.execute(
        select(Advisory, SignalLog)
        .join(SignalLog, SignalLog.id == Advisory.signal_id)
        .where(Advisory.id > after_id, SignalLog.strategy_version == strategy_version)
        .order_by(Advisory.id)
        .limit(limit)
    )
    return [(a, s) for a, s in res.all()]


async def push_recipients(session, consent_sha256: str) -> list[int]:
    """Người đã đồng ý ĐÚNG điều khoản hiện hành và đang bật /theodoi."""
    res = await session.execute(
        select(BotUser.telegram_user_id)
        .where(
            BotUser.consent_at.is_not(None),
            BotUser.consent_text_sha256 == consent_sha256,
            BotUser.subscribed.is_(True),
        )
        .order_by(BotUser.telegram_user_id)
    )
    return list(res.scalars())


async def record_heartbeat(
    session,
    name: str,
    *,
    started_at: datetime,
    now: datetime,
    error: Optional[str],
    failed: int,
) -> None:
    """Một vòng đẩy tin: error=None là vòng chạy hết không lỗi; failed = số tin
    gửi lỗi trong vòng (không tính người chặn bot)."""
    row = await session.get(BotHeartbeat, name)
    if row is None:
        row = BotHeartbeat(name=name, failed_sends=0)
        session.add(row)
    row.started_at = started_at
    row.beat_at = now
    if error is None:
        row.last_ok_at = now
    else:
        row.last_error = error
    if failed:
        row.failed_sends += failed
        row.last_failed_at = now


async def check_schema(session) -> None:
    """Khởi động: bảng bot cần phải có (thiếu migration → raise ngay, không đợi lệnh đầu)."""
    for table in (
        "bot_users",
        "bot_push_cursor",
        "bot_heartbeat",
        "bot_feedback",
        "bot_command_log",
        "signal_log",
        "advisories",
        "signal_outcomes",
    ):
        await session.execute(text(f"SELECT 1 FROM {table} LIMIT 0"))
