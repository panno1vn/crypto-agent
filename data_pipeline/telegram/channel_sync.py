# data_pipeline/telegram/channel_sync.py
"""
Catch-up Telegram theo danh sách kênh trong channels.py (2026-11-21,
D-2026-11-20d). DAG telegram_realtime_sync chỉ tạo client rồi gọi run_sync.

Mỗi kênh, mỗi lượt:
- Chưa có watermark (kênh mới): lấy 1 tin MỚI NHẤT làm mốc — không kéo lịch
  sử. Mốc lưu ở telegram_channel_state; tin đó có text thì lưu luôn.
- Có watermark: lấy tin sau watermark, cũ nhất trước (nợ #14), 500 tin/lượt.
  watermark = max(MAX(id) trong telegram_messages, baseline_msg_id).

Lỗi (2026-10-08 → 2026-11-21):
- 1 kênh lỗi: ghi trạng thái, cảnh báo KHI ĐỔI trạng thái (lỗi lần đầu, chạy
  lại), kênh khác vẫn chạy, DAG xanh. Trước đây 1 kênh lỗi = DAG đỏ + tin
  cảnh báo mỗi 15 phút cho tới khi sửa tay.
- MỌI kênh lỗi (session/mạng/DB hỏng, không phải lỗi kênh): DAG đỏ. Raise
  AlreadyAlerted vì tin cảnh báo đã gửi lúc đổi trạng thái — không lặp mỗi lượt.
- Lưu trạng thái TRƯỚC, gửi cảnh báo SAU (cùng thứ tự agent/monitor.py). Gửi
  lỗi → exception lên DAG → task đỏ, on_task_failure thử báo đường riêng.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Mapping, Optional

import asyncpg

from agent.alerting import MAX_ERROR_CHARS, AlreadyAlerted, redact
from data_pipeline.logger import get_logger
from data_pipeline.telegram.historical_scraper import (
    DatabaseWriter,
    TelegramMessage,
    parse_message,
    scrape_channel_history,
)

logger = get_logger(__name__)

# Chạy mỗi 15 phút, không cần quét sâu như backfill 1 lần.
CATCHUP_LIMIT = 500


@dataclass(frozen=True)
class ChannelResult:
    channel: str
    ok: bool
    detail: str
    baseline_msg_id: Optional[int] = None  # chỉ có ở lượt lấy mốc


def _now() -> datetime:
    # naive UTC cho cột TIMESTAMP WITHOUT TIME ZONE (quy ước repo)
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _error_detail(e: BaseException) -> str:
    text = redact(f"{type(e).__name__}: {e}")
    return text if len(text) <= MAX_ERROR_CHARS else text[:MAX_ERROR_CHARS] + "…"


async def load_watermarks(
    conn: asyncpg.Connection, channels: list[str]
) -> dict[str, Optional[int]]:
    """None = kênh chưa có tin nào trong DB và chưa có mốc → phải lấy mốc."""
    rows = await conn.fetch(
        "SELECT c.name, GREATEST(m.max_id, s.baseline_msg_id) AS wm "
        "FROM unnest($1::text[]) AS c(name) "
        "LEFT JOIN (SELECT channel_name, MAX(id) AS max_id FROM telegram_messages "
        "           WHERE channel_name = ANY($1::text[]) GROUP BY channel_name) m "
        "  ON m.channel_name = c.name "
        "LEFT JOIN telegram_channel_state s ON s.channel_name = c.name",
        channels,
    )
    # GREATEST của Postgres bỏ qua NULL; chỉ NULL khi cả hai NULL.
    return {r["name"]: r["wm"] for r in rows}


async def take_baseline(client, channel: str) -> tuple[int, Optional[TelegramMessage]]:
    """
    (id tin mới nhất, tin đã parse hoặc None). Kênh chưa có tin → (0, None):
    mốc 0 + oldest_first = lấy từ tin đầu tiên khi kênh bắt đầu đăng.
    """
    async for message in client.iter_messages(channel, limit=1):
        return message.id, parse_message(message, channel)
    return 0, None


async def sync_channel(
    client, writer: DatabaseWriter, channel: str, watermark: Optional[int]
) -> ChannelResult:
    if watermark is None:
        msg_id, msg = await take_baseline(client, channel)
        if msg is not None:
            await writer.write(msg)
            await writer.flush_remaining()
        return ChannelResult(
            channel, True, f"kênh mới, mốc id={msg_id}", baseline_msg_id=msg_id
        )
    count = 0
    async for msg in scrape_channel_history(
        client=client,
        channel=channel,
        limit=CATCHUP_LIMIT,
        offset_date=None,
        min_message_id=watermark,
        oldest_first=True,
    ):
        await writer.write(msg)
        count += 1
    await writer.flush_remaining()
    return ChannelResult(channel, True, f"{count} tin mới")


def changed_results(
    prev: Mapping[str, bool], results: list[ChannelResult]
) -> list[ChannelResult]:
    """Kênh ĐỔI trạng thái so với lượt trước, hoặc lần đầu thấy mà đã lỗi."""
    return [
        r
        for r in results
        if (r.channel in prev and prev[r.channel] != r.ok)
        or (r.channel not in prev and not r.ok)
    ]


_UPSERT = """
INSERT INTO telegram_channel_state
    (channel_name, baseline_msg_id, baseline_at, ok, detail, since, checked_at)
VALUES ($1, $2, $3, $4, $5, $6, $6)
ON CONFLICT (channel_name) DO UPDATE SET
    baseline_msg_id = COALESCE(telegram_channel_state.baseline_msg_id,
                               EXCLUDED.baseline_msg_id),
    baseline_at = COALESCE(telegram_channel_state.baseline_at, EXCLUDED.baseline_at),
    since = CASE WHEN telegram_channel_state.ok = EXCLUDED.ok
                 THEN telegram_channel_state.since ELSE EXCLUDED.since END,
    ok = EXCLUDED.ok,
    detail = EXCLUDED.detail,
    checked_at = EXCLUDED.checked_at
"""


async def save_states(
    conn: asyncpg.Connection, results: list[ChannelResult], now: datetime
) -> list[ChannelResult]:
    """Lưu trạng thái + mốc; trả các kênh đổi trạng thái (để cảnh báo)."""
    rows = await conn.fetch(
        "SELECT channel_name, ok FROM telegram_channel_state "
        "WHERE channel_name = ANY($1::text[])",
        [r.channel for r in results],
    )
    prev = {r["channel_name"]: r["ok"] for r in rows}
    async with conn.transaction():
        await conn.executemany(
            _UPSERT,
            [
                (
                    r.channel,
                    r.baseline_msg_id,
                    now if r.baseline_msg_id is not None else None,
                    r.ok,
                    r.detail,
                    now,
                )
                for r in results
            ],
        )
    return changed_results(prev, results)


def format_alert(changed: list[ChannelResult]) -> str:
    lines = [
        f"🔴 {r.channel}: {r.detail}"
        if not r.ok
        else f"✅ {r.channel} chạy lại: {r.detail}"
        for r in changed
    ]
    return "[crypto-agent] kênh Telegram\n" + "\n".join(lines)


async def run_sync(
    client,
    dsn: str,
    channels: list[str],
    alert: Callable[[str], None],
) -> list[ChannelResult]:
    """
    `client` đã kết nối (DAG giữ `async with client`). `alert` = send_alert ở
    DAG; test truyền hàm ghi lại tin.
    """
    if not channels:
        raise ValueError("run_sync cần ít nhất 1 kênh")
    conn = await asyncpg.connect(dsn)
    try:
        watermarks = await load_watermarks(conn, channels)
    finally:
        await conn.close()

    results: list[ChannelResult] = []
    writer = DatabaseWriter(dsn=dsn, batch_size=100)
    await writer.connect()
    try:
        for channel in channels:
            try:
                result = await sync_channel(
                    client, writer, channel, watermarks[channel]
                )
            except Exception as e:
                # Không nuốt: traceback vào log, lỗi vào telegram_channel_state,
                # cảnh báo khi đổi trạng thái, mọi kênh lỗi → raise bên dưới.
                logger.error(f"[TELEGRAM_SYNC] Lỗi ở {channel}", exc_info=True)
                result = ChannelResult(channel, False, _error_detail(e))
            logger.info(f"[TELEGRAM_SYNC] {channel}: {result.detail}")
            results.append(result)
    finally:
        await writer.close()

    conn = await asyncpg.connect(dsn)
    try:
        changed = await save_states(conn, results, _now())
    finally:
        await conn.close()
    if changed:
        alert(format_alert(changed))

    failed = [r.channel for r in results if not r.ok]
    if failed and len(failed) == len(results):
        raise AlreadyAlerted(
            f"[TELEGRAM_SYNC] cả {len(failed)} kênh lỗi — nghi session/mạng/DB, "
            "không phải lỗi từng kênh"
        )
    if failed:
        logger.warning(
            f"[TELEGRAM_SYNC] {len(failed)}/{len(results)} kênh lỗi: {failed}"
        )
    return results
