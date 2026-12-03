"""
agent/monitor.py

Giám sát độ tươi / toàn vẹn (docs/MVP_DESIGN.md §3.7). Mỗi check trả
CheckResult; run_checks lưu trạng thái vào monitor_state và CHỈ trả các check
vừa ĐỔI trạng thái (xanh → đỏ, đỏ → xanh) để cảnh báo không lặp mỗi 15 phút.

Ngưỡng là đề xuất ban đầu — chỉnh sau đợt chạy 48 giờ (đo trước khi chốt).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, func, select, text

from agent.alerting import alert_config, send_alert  # noqa: F401
from data_pipeline.logger import get_logger
from data_pipeline.models import (
    BOT_HEARTBEAT_PUSH,
    BOT_HEARTBEAT_TRADER,
    Advisory,
    BotHeartbeat,
    LedgerDay,
    MonitorState,
    SignalLog,
    SignalOutcome,
)

logger = get_logger(__name__)

TELEGRAM_MAX_AGE = timedelta(minutes=120)  # kênh có lúc im ban đêm → 2 giờ
SENTIMENT_BACKLOG_AGE = timedelta(minutes=30)
CHROMA_MAX_GAP = 200
ADVISORY_FAIL_RATE = 0.20
ADVISORY_GRACE = timedelta(minutes=30)
# Cửa sổ của cả 2 phần check advisories. "Thiếu giải thích" trước đây không có
# cận dưới: 15 tín hiệu 30/10 16:00–18:00 UTC (lượt cuối trước khi tạm dừng dự
# án) giữ check đỏ thường trực tới 20/11. Lỗ mới vẫn đỏ ~24 h (~94 lượt monitor).
ADVISORY_WINDOW = timedelta(hours=24)
# dag_advisory chạy HH:35, retry tối đa 3 × 5 phút → xong trước HH:55
ADVISORY_DEADLINE_MINUTE = 55
OHLCV_GRACE_MINUTE = 15  # sync HH:00 + vài phút
EVAL_OVERDUE = timedelta(hours=2)  # quá hạn chấm (72 h + 1 h biên) thêm 2 h
LEDGER_DEADLINE_HOUR = 1  # dag_ledger_daily 00:30 UTC
BOT_BEAT_MAX_AGE = timedelta(minutes=5)  # vòng đẩy 60 s → lỡ 5 vòng
# > chu kỳ dag_monitor 15 phút: lượt chạy trễ vẫn thấy lỗi gửi giữa hai lượt
BOT_SEND_FAIL_WINDOW = timedelta(minutes=30)
# Đối chiếu Binance (dag_monitor, lượt phút 0–14 mỗi giờ). Xem reconcile_since.
RECONCILE_WINDOW = timedelta(hours=48)


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    detail: str


def _floor_hour(t: datetime) -> datetime:
    return t.replace(minute=0, second=0, microsecond=0)


def _epoch(t: datetime) -> float:
    """naive UTC → epoch. KHÔNG dùng t.timestamp() trên naive: Python coi là giờ
    local (WSL +07 lệch 7 tiếng, container UTC thì đúng — lỗi chỉ lộ một nơi)."""
    if t.tzinfo is not None:
        raise ValueError("cần naive UTC")
    return t.replace(tzinfo=timezone.utc).timestamp()


async def check_ohlcv(session, now: datetime, coins) -> CheckResult:
    """Nến 1h vừa đóng phải có sau HH:15."""
    lag = 1 if now.minute >= OHLCV_GRACE_MINUTE else 2
    expected = _floor_hour(now) - timedelta(hours=lag)
    res = await session.execute(
        text(
            "SELECT coin, max(open_time) FROM ohlcv WHERE timeframe = '1h' "
            "AND coin = ANY(:c) GROUP BY coin"
        ),
        {"c": list(coins)},
    )
    latest = dict(res.all())
    stale = {
        c: latest.get(c) for c in coins if (latest.get(c) or datetime.min) < expected
    }
    if stale:
        # detail đi thẳng vào tin Telegram: không in repr của datetime
        last = ", ".join(
            f"{c} {t:%d/%m %H:%M}" if t else f"{c} chưa có" for c, t in stale.items()
        )
        return CheckResult(
            "ohlcv_fresh", False, f"nến 1h cuối < {expected:%Y-%m-%d %H:%M} UTC: {last}"
        )
    return CheckResult(
        "ohlcv_fresh", True, f"nến 1h cuối ≥ {expected:%Y-%m-%d %H:%M} UTC"
    )


def reconcile_since(now: datetime) -> datetime:
    """
    Mốc đầu cửa sổ đối chiếu Binance: now − 48 giờ, LÀM TRÒN XUỐNG đầu giờ.

    Vì sao làm tròn (bug 22–29/11): lượt 00:00 UTC chạy lúc 00:00:0x →
    since = 00:00:0x của 2 ngày trước, loại nến 1d mở 00:00:00 hôm đó; nến 1d
    còn lại (hôm qua) vừa đóng lúc 00:00 và binance_ohlcv_hourly_sync ghi nó
    ĐỒNG THỜI (00:00:00 → 00:00:21) → cửa sổ 1d rỗng → reconcile.scan raise
    → dag_monitor đỏ mỗi đêm. Làm tròn → cửa sổ luôn chứa ít nhất 1 nến mỗi
    khung đã ghi ở lượt sync GIỜ TRƯỚC, không phụ thuộc thứ tự 2 DAG cùng :00.
    """
    if now.tzinfo is not None:
        raise ValueError("cần naive UTC")
    return _floor_hour(now - RECONCILE_WINDOW)


def check_reconcile(summary: dict[str, int], since: datetime) -> CheckResult:
    bad = {k: v for k, v in summary.items() if v}
    if bad:
        return CheckResult("ohlcv_reconcile", False, f"lệch Binance từ {since}: {bad}")
    return CheckResult("ohlcv_reconcile", True, f"khớp Binance từ {since}")


async def check_telegram(session, now: datetime) -> CheckResult:
    last = (
        await session.execute(text("SELECT max(ingested_at) FROM telegram_messages"))
    ).scalar_one()
    if last is None or now - last > TELEGRAM_MAX_AGE:
        return CheckResult("telegram_fresh", False, f"tin nạp cuối {last}")
    return CheckResult("telegram_fresh", True, f"tin nạp cuối {last}")


async def check_sentiment_backlog(session, now: datetime) -> CheckResult:
    # Cùng điều kiện với nlp/sentiment_pipeline.py: chưa xử lý VÀ có text
    # (tin chỉ có media giữ is_processed=FALSE mãi — không tính).
    n = (
        await session.execute(
            text(
                "SELECT count(*) FROM telegram_messages WHERE is_processed = FALSE "
                "AND message_text IS NOT NULL AND ingested_at < :t"
            ),
            {"t": now - SENTIMENT_BACKLOG_AGE},
        )
    ).scalar_one()
    return CheckResult(
        "sentiment_backlog", n == 0, f"{n} tin chờ sentiment > {SENTIMENT_BACKLOG_AGE}"
    )


def check_chroma(pg_candidates: int, chroma_count: int) -> CheckResult:
    gap = pg_candidates - chroma_count
    return CheckResult(
        "chroma_sync",
        abs(gap) <= CHROMA_MAX_GAP,
        f"Postgres {pg_candidates} / Chroma {chroma_count} (chênh {gap})",
    )


async def check_signal_log(
    session, now: datetime, strategy_version: str, coins
) -> CheckResult:
    lag = 0 if now.minute >= ADVISORY_DEADLINE_MINUTE else 1
    as_of = _floor_hour(now) - timedelta(hours=lag)
    got = sorted(
        (
            await session.execute(
                select(SignalLog.coin).where(
                    SignalLog.as_of == as_of,
                    SignalLog.strategy_version == strategy_version,
                )
            )
        ).scalars()
    )
    ok = got == sorted(coins)
    return CheckResult("signal_log", ok, f"mốc {as_of} {strategy_version}: {got}")


async def check_advisories(session, now: datetime) -> CheckResult:
    missing = (
        await session.execute(
            select(func.count(SignalLog.id))
            .outerjoin(Advisory, Advisory.signal_id == SignalLog.id)
            .where(
                Advisory.id.is_(None),
                SignalLog.created_ts < _epoch(now - ADVISORY_GRACE),
                SignalLog.created_ts >= _epoch(now - ADVISORY_WINDOW),
            )
        )
    ).scalar_one()
    rows = (
        (
            await session.execute(
                select(Advisory.explanation_status).where(
                    Advisory.created_ts >= _epoch(now - ADVISORY_WINDOW)
                )
            )
        )
        .scalars()
        .all()
    )
    bad = sum(s != "ok" for s in rows)
    rate = bad / len(rows) if rows else 0.0
    ok = missing == 0 and rate <= ADVISORY_FAIL_RATE
    return CheckResult(
        "advisories",
        ok,
        f"24 h: thiếu giải thích {missing}; {bad}/{len(rows)} không ok ({rate:.0%})",
    )


async def check_evaluator(session, now: datetime) -> CheckResult:
    from agent.evaluator import EVALUATOR_VERSION, HORIZON, SYNC_MARGIN

    overdue = (
        await session.execute(
            select(func.count(SignalLog.id))
            .outerjoin(
                SignalOutcome,
                and_(
                    SignalOutcome.signal_id == SignalLog.id,
                    SignalOutcome.evaluator_version == EVALUATOR_VERSION,
                ),
            )
            .where(
                SignalOutcome.id.is_(None),
                SignalLog.as_of < now - HORIZON - SYNC_MARGIN - EVAL_OVERDUE,
            )
        )
    ).scalar_one()
    return CheckResult("evaluator", overdue == 0, f"{overdue} tín hiệu quá hạn chấm")


async def check_ledger(session, now: datetime) -> CheckResult:
    yesterday = (now - timedelta(days=1)).date()
    if now.hour < LEDGER_DEADLINE_HOUR:
        yesterday -= timedelta(days=1)
    first_ts = (
        await session.execute(select(func.min(SignalLog.created_ts)))
    ).scalar_one()
    if (
        first_ts is None
        or datetime.fromtimestamp(first_ts, timezone.utc).date() > yesterday
    ):
        return CheckResult("ledger_daily", True, "chưa có ngày nào cần xuất")
    has = (
        await session.execute(select(LedgerDay.day).where(LedgerDay.day == yesterday))
    ).scalar_one_or_none()
    return CheckResult(
        "ledger_daily",
        has is not None,
        f"hash ngày {yesterday}: {'có' if has else 'THIẾU'}",
    )


async def check_bot(session, now: datetime) -> CheckResult:
    """Nhịp bot_heartbeat (bot ghi mỗi vòng đẩy tin): bot chết / vòng lỗi liên
    tục / có tin gửi lỗi gần đây. Chưa có dòng nào cũng là đỏ (bot phải chạy)."""
    hb = (
        await session.execute(
            select(BotHeartbeat).where(BotHeartbeat.name == BOT_HEARTBEAT_PUSH)
        )
    ).scalar_one_or_none()
    if hb is None:
        return CheckResult("bot", False, "chưa có nhịp: bot chưa chạy bản có nhịp")
    problems = []
    if now - hb.beat_at > BOT_BEAT_MAX_AGE:
        problems.append(
            f"nhịp cuối {hb.beat_at:%Y-%m-%d %H:%M} UTC: bot chết hoặc không tới được DB"
        )
    elif hb.last_ok_at is None or hb.beat_at - hb.last_ok_at > BOT_BEAT_MAX_AGE:
        ok_at = "chưa có" if hb.last_ok_at is None else f"{hb.last_ok_at:%H:%M} UTC"
        problems.append(f"vòng đẩy tin lỗi liên tục ({hb.last_error}), ok cuối {ok_at}")
    if (
        hb.last_failed_at is not None
        and now - hb.last_failed_at <= BOT_SEND_FAIL_WINDOW
    ):
        problems.append(
            f"tin gửi lỗi lúc {hb.last_failed_at:%H:%M} UTC (cộng dồn "
            f"{hb.failed_sends}), người đó KHÔNG được gửi lại"
        )
    if problems:
        return CheckResult("bot", False, "; ".join(problems))
    return CheckResult(
        "bot", True, f"nhịp {hb.beat_at:%H:%M} UTC, chạy từ {hb.started_at:%d/%m %H:%M}"
    )


TRADER_BEAT_MAX_AGE = timedelta(minutes=5)  # vòng trader 60 s → lỡ 5 vòng


async def check_trader(session, now: datetime) -> CheckResult:
    """Nhịp vòng trader testnet (B9). CHƯA nối vào dags/dag_monitor.py: nối ở bước
    deploy trader (file 19 §11), vì chưa có dòng nhịp = ĐỎ (giống check_bot) và
    trader chưa chạy ở đâu cố định; nối sớm thì báo đỏ giả mỗi lượt đổi trạng thái."""
    hb = (
        await session.execute(
            select(BotHeartbeat).where(BotHeartbeat.name == BOT_HEARTBEAT_TRADER)
        )
    ).scalar_one_or_none()
    if hb is None:
        return CheckResult("trader", False, "chưa có nhịp: trader chưa chạy")
    if now - hb.beat_at > TRADER_BEAT_MAX_AGE:
        return CheckResult(
            "trader",
            False,
            f"nhịp cuối {hb.beat_at:%Y-%m-%d %H:%M} UTC: trader chết hoặc không tới được DB",
        )
    if hb.last_ok_at is None or hb.beat_at - hb.last_ok_at > TRADER_BEAT_MAX_AGE:
        ok_at = "chưa có" if hb.last_ok_at is None else f"{hb.last_ok_at:%H:%M} UTC"
        return CheckResult(
            "trader", False, f"vòng lỗi liên tục ({hb.last_error}), ok cuối {ok_at}"
        )
    return CheckResult(
        "trader",
        True,
        f"nhịp {hb.beat_at:%H:%M} UTC, chạy từ {hb.started_at:%d/%m %H:%M}",
    )


async def save_and_diff(
    session, results: list[CheckResult], now: datetime
) -> list[CheckResult]:
    """Lưu monitor_state; trả các check ĐỔI trạng thái (hoặc lần đầu mà đỏ)."""
    prev = {
        r.check_name: r for r in (await session.execute(select(MonitorState))).scalars()
    }
    changed = []
    for r in results:
        p = prev.get(r.name)
        if p is None:
            session.add(
                MonitorState(
                    check_name=r.name,
                    ok=r.ok,
                    detail=r.detail,
                    since=now,
                    checked_at=now,
                )
            )
            if not r.ok:
                changed.append(r)
        else:
            if p.ok != r.ok:
                p.since = now
                changed.append(r)
            p.ok, p.detail, p.checked_at = r.ok, r.detail, now
    await session.commit()
    return changed


def format_alert(changed: list[CheckResult]) -> str:
    lines = [("✅ " if r.ok else "🔴 ") + f"{r.name}: {r.detail}" for r in changed]
    return "[crypto-agent] giám sát\n" + "\n".join(lines)


def summarize(results: list[CheckResult]) -> dict[str, Any]:
    return {r.name: ("ok" if r.ok else "RED") for r in results}
