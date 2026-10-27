"""
bot/push.py

Vòng đẩy tin (MVP_DESIGN §3.6): mỗi 60 giây đọc advisories có id > mốc
(bot_push_cursor), với tín hiệu should_trade còn mới thì gửi cho người đã
/dongy (đúng điều khoản hiện hành) + /theodoi. Không gắn vào Airflow: Airflow
chết thì bot vẫn trả lời được, và ngược lại.

Ngữ nghĩa giao tin: AT-LEAST-ONCE. Mốc tiến lên SAU khi gửi xong 1 advisory;
bot chết giữa chừng thì lần sau gửi lại advisory đó (có thể trùng 1 tin), chứ
không lặng lẽ mất tin.

Gửi lỗi cho MỘT người không dừng vòng: ghi log, sang người kế. Người chặn bot
(Telegram trả Forbidden → UserBlocked) được tắt /theodoi để không lỗi mãi.

Mốc chưa có (lần chạy đầu) → đặt bằng id advisories lớn nhất hiện có, KHÔNG
gửi lịch sử (người dùng mới không nên nhận hàng trăm tín hiệu cũ). Ghi WARNING.

Mỗi vòng ghi nhịp (bot_heartbeat): dag_monitor báo khi bot chết, vòng lỗi liên
tục, hoặc có tin gửi lỗi — lỗi gửi cho một người KHÔNG được gửi lại (mốc vẫn
tiến), nên ít nhất phải có người biết.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, Optional

from bot import db
from bot.format import format_signal
from data_pipeline.logger import get_logger
from data_pipeline.models import BOT_HEARTBEAT_PUSH

logger = get_logger(__name__)

CURSOR_NAME = "advisories"
PUSH_INTERVAL_S = 60
BATCH_LIMIT = 50
# Tín hiệu vào lệnh cũ hơn mức này (vd bot vừa sống lại sau nhiều giờ) thì
# KHÔNG đẩy: giá đã đi xa entry_price. Vẫn xem được bằng /tinhieu.
PUSH_MAX_AGE = timedelta(hours=2)
PUSH_HEADER = "🔔 TÍN HIỆU VÀO LỆNH MỚI"

SendFn = Callable[[int, str], Awaitable[None]]


class UserBlocked(Exception):
    """Người dùng đã chặn bot / xóa chat — không gửi được nữa."""


@dataclass
class PushReport:
    cursor_initialized: bool = False
    advisories_seen: int = 0
    pushed_advisories: list[int] = field(default_factory=list)
    skipped_stale: list[int] = field(default_factory=list)
    sent: int = 0
    failed: int = 0
    blocked: list[int] = field(default_factory=list)


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def push_once(
    session_factory,
    send: SendFn,
    *,
    strategy_version: str,
    consent_sha256: str,
    now: datetime,
) -> PushReport:
    report = PushReport()
    async with session_factory() as s:
        cursor = await db.get_cursor(s, CURSOR_NAME)
        if cursor is None:
            start = await db.max_advisory_id(s)
            await db.init_cursor(s, CURSOR_NAME, start, now)
            await s.commit()
            logger.warning(
                f"[BOT] chưa có mốc đẩy tin → đặt = {start} (không gửi lịch sử)"
            )
            report.cursor_initialized = True
            return report
        items = await db.advisories_after(
            s, cursor, strategy_version, limit=BATCH_LIMIT
        )
    report.advisories_seen = len(items)
    for adv, sig in items:
        if sig.should_trade:
            if now - sig.as_of > PUSH_MAX_AGE:
                logger.warning(
                    f"[BOT] bỏ qua đẩy advisory {adv.id} ({sig.coin} @ {sig.as_of}): "
                    f"cũ hơn {PUSH_MAX_AGE}"
                )
                report.skipped_stale.append(adv.id)
            else:
                await _send_to_all(
                    session_factory, send, sig, adv, consent_sha256, now, report
                )
                report.pushed_advisories.append(adv.id)
        async with session_factory() as s:
            await db.set_cursor(s, CURSOR_NAME, adv.id, now)
            await s.commit()
    return report


async def _send_to_all(session_factory, send, sig, adv, consent_sha256, now, report):
    # Dựng văn bản TRƯỚC khi gửi: dòng sổ lỗi định dạng → raise, mốc không
    # tiến, lỗi lặp lại mỗi phút trong log (không lặng lẽ bỏ tín hiệu).
    text = format_signal(sig, adv, now, header=PUSH_HEADER)
    async with session_factory() as s:
        recipients = await db.push_recipients(s, consent_sha256)
    for uid in recipients:
        try:
            await send(uid, text)
            report.sent += 1
        except UserBlocked as e:
            logger.warning(f"[BOT] user {uid} chặn bot ({e}) → tắt theo dõi")
            async with session_factory() as s:
                await db.set_subscribed(s, uid, False, now)
                await s.commit()
            report.blocked.append(uid)
        except Exception:
            logger.exception(f"[BOT] gửi advisory {adv.id} cho user {uid} lỗi")
            report.failed += 1


async def _beat(session_factory, started_at, now, error, failed) -> None:
    # Ghi nhịp lỗi (vd DB chết) KHÔNG dừng bot — vẫn trả lời lệnh được nếu DB
    # sống lại; nhịp trong DB cũ dần → dag_monitor báo đỏ.
    try:
        async with session_factory() as s:
            await db.record_heartbeat(
                s,
                BOT_HEARTBEAT_PUSH,
                started_at=started_at,
                now=now,
                error=error,
                failed=failed,
            )
            await s.commit()
    except Exception:
        logger.exception("[BOT] không ghi được nhịp — dag_monitor sẽ thấy nhịp cũ")


async def push_loop(
    session_factory,
    send: SendFn,
    *,
    strategy_version: str,
    consent_sha256: str,
    stop: asyncio.Event,
    interval_s: float = PUSH_INTERVAL_S,
    clock: Callable[[], datetime] = utc_now,
    max_cycles: Optional[int] = None,
) -> None:
    """Chạy tới khi `stop` được set. Lỗi một vòng → log đầy đủ, vòng sau thử lại."""
    started_at = clock()
    cycles = 0
    while not stop.is_set():
        now = clock()
        error, failed = None, 0
        try:
            r = await push_once(
                session_factory,
                send,
                strategy_version=strategy_version,
                consent_sha256=consent_sha256,
                now=now,
            )
            failed = r.failed
            if r.advisories_seen or r.cursor_initialized:
                logger.info(f"[BOT] đẩy tin: {r}")
        except Exception as e:
            logger.exception("[BOT] vòng đẩy tin lỗi — thử lại ở vòng sau")
            error = type(e).__name__
        await _beat(session_factory, started_at, now, error, failed)
        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            return
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_s)
        except asyncio.TimeoutError:
            pass
