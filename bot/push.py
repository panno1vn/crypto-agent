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
Lỗi TẠM (mạng, timeout, 5xx, flood → TransientSendError) được thử lại tối đa
2 lần, chờ RETRY_DELAYS_S (13/12: 3/12 và 7/12 server mất 1 tin mỗi lần vì
lỗi mạng vài giây). Timeout không có nghĩa là Telegram chưa nhận → thử lại có
thể làm người dùng nhận TRÙNG 1 tin: chấp nhận, vì vòng này vốn at-least-once.

Mốc chưa có (lần chạy đầu) → đặt bằng id advisories lớn nhất hiện có, KHÔNG
gửi lịch sử (người dùng mới không nên nhận hàng trăm tín hiệu cũ). Ghi WARNING.

Cùng vòng, chuyển góp ý /gopy (bot_feedback.forwarded_at IS NULL) sang bot
cảnh báo của Pan — cũng AT-LEAST-ONCE: gửi xong mới đánh dấu; gửi lỗi thì dừng
lượt, vòng sau gửi lại (góp ý đã nằm trong DB nên không mất). Lỗi gửi cộng vào
failed của nhịp như tin gửi lỗi.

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

FEEDBACK_BATCH = 20
FEEDBACK_HEADER = "💬 GÓP Ý BETA"

# Lỗi tạm: thử lại sau 2 s rồi 5 s (tổng 3 lần gửi). RetryAfter của Telegram
# (flood) dùng đúng số giây nó đòi, nhưng quá trần thì bỏ, không treo vòng.
RETRY_DELAYS_S: tuple[float, ...] = (2.0, 5.0)
RETRY_AFTER_CAP_S = 30.0

SendFn = Callable[[int, str], Awaitable[None]]
ForwardFn = Callable[[str], Awaitable[None]]  # gửi 1 tin vào chat cảnh báo
SleepFn = Callable[[float], Awaitable[None]]


class UserBlocked(Exception):
    """Người dùng đã chặn bot / xóa chat — không gửi được nữa."""


class TransientSendError(Exception):
    """Lỗi tạm (mạng, timeout, 5xx, flood): gửi lại có thể thành công.

    `retry_after`: số giây phía Telegram đòi chờ (RetryAfter), None nếu không có.
    """

    def __init__(self, kind: str, retry_after: Optional[float] = None) -> None:
        super().__init__(kind)
        self.kind = kind
        self.retry_after = retry_after
        self.retries_used = 0  # send_with_retry điền khi bỏ cuộc


async def send_with_retry(
    send: SendFn,
    uid: int,
    text: str,
    *,
    sleep: SleepFn = asyncio.sleep,
    delays: tuple[float, ...] = RETRY_DELAYS_S,
) -> int:
    """Gửi; lỗi tạm thì thử lại theo `delays`. Trả về số lần THỬ LẠI đã dùng.

    Hết lượt (hoặc RetryAfter đòi chờ quá trần) → raise TransientSendError cuối.
    Lỗi khác (UserBlocked, BadRequest, …) raise ngay, không thử lại.
    Log chỉ ghi TÊN lớp lỗi, không ghi message (message lỗi HTTP có thể chứa URL).
    """
    for retries, delay in enumerate((*delays, None)):
        try:
            await send(uid, text)
            return retries
        except TransientSendError as e:
            e.retries_used = retries
            if delay is None:
                raise
            wait = delay if e.retry_after is None else float(e.retry_after)
            if wait > RETRY_AFTER_CAP_S:
                raise
            logger.warning(
                f"[BOT] gửi cho user {uid} lỗi tạm ({e.kind}) → thử lại sau "
                f"{wait:g} s (lần {retries + 2}/{len(delays) + 1})"
            )
            await sleep(wait)
    raise AssertionError("không tới được")  # pragma: no cover


@dataclass
class PushReport:
    cursor_initialized: bool = False
    advisories_seen: int = 0
    pushed_advisories: list[int] = field(default_factory=list)
    skipped_stale: list[int] = field(default_factory=list)
    sent: int = 0
    failed: int = 0
    retried: int = 0  # số lần thử lại vì lỗi tạm (kể cả lần sau đó vẫn lỗi)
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
    sleep: SleepFn = asyncio.sleep,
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
                    session_factory, send, sig, adv, consent_sha256, now, report, sleep
                )
                report.pushed_advisories.append(adv.id)
        async with session_factory() as s:
            await db.set_cursor(s, CURSOR_NAME, adv.id, now)
            await s.commit()
    return report


async def _send_to_all(
    session_factory, send, sig, adv, consent_sha256, now, report, sleep
):
    # Dựng văn bản TRƯỚC khi gửi: dòng sổ lỗi định dạng → raise, mốc không
    # tiến, lỗi lặp lại mỗi phút trong log (không lặng lẽ bỏ tín hiệu).
    text = format_signal(sig, adv, now, header=PUSH_HEADER)
    async with session_factory() as s:
        recipients = await db.push_recipients(s, consent_sha256)
    for uid in recipients:
        try:
            report.retried += await send_with_retry(send, uid, text, sleep=sleep)
            report.sent += 1
        except UserBlocked as e:
            logger.warning(f"[BOT] user {uid} chặn bot ({e}) → tắt theo dõi")
            async with session_factory() as s:
                await db.set_subscribed(s, uid, False, now)
                await s.commit()
            report.blocked.append(uid)
        except TransientSendError as e:
            # hết lượt thử lại: KHÔNG gửi lại nữa (mốc vẫn tiến) → nhịp báo đỏ
            logger.error(
                f"[BOT] gửi advisory {adv.id} cho user {uid} lỗi tạm ({e.kind}) "
                f"sau {e.retries_used} lần thử lại — bỏ tin này"
            )
            report.retried += e.retries_used
            report.failed += 1
        except Exception:
            logger.exception(f"[BOT] gửi advisory {adv.id} cho user {uid} lỗi")
            report.failed += 1


def format_feedback(fb) -> str:
    """Không có telegram_user_id (điều 7): Pan cần thì tra bot_feedback theo id."""
    return (
        f"{FEEDBACK_HEADER} #{fb.id} — {fb.created_at:%H:%M %d/%m/%Y} UTC\n\n{fb.text}"
    )


async def forward_feedback_once(
    session_factory, forward: ForwardFn, now: datetime
) -> tuple[int, int]:
    """(số góp ý đã chuyển, số lần gửi lỗi). Lỗi → dừng lượt, giữ thứ tự."""
    async with session_factory() as s:
        items = await db.pending_feedback(s, FEEDBACK_BATCH)
    sent = 0
    for fb in items:
        try:
            await forward(format_feedback(fb))
        except Exception:
            logger.exception(
                f"[BOT] chuyển góp ý {fb.id} sang bot cảnh báo lỗi — vòng sau thử lại"
            )
            return sent, 1
        async with session_factory() as s:
            await db.mark_forwarded(s, fb.id, now)
            await s.commit()
        sent += 1
    return sent, 0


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
    forward: ForwardFn,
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
        # Bước riêng: đẩy tín hiệu lỗi không được chặn chuyển góp ý, và ngược lại.
        try:
            n_fwd, fwd_failed = await forward_feedback_once(
                session_factory, forward, now
            )
            failed += fwd_failed
            if n_fwd:
                logger.info(f"[BOT] đã chuyển {n_fwd} góp ý sang bot cảnh báo")
        except Exception as e:
            logger.exception("[BOT] vòng chuyển góp ý lỗi — thử lại ở vòng sau")
            error = error or type(e).__name__
        await _beat(session_factory, started_at, now, error, failed)
        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            return
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_s)
        except asyncio.TimeoutError:
            pass
