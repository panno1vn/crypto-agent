"""
data_pipeline/telegram/historical_scraper.py

Ngày 4 — Historical Scraper (hoàn chỉnh)
=========================================
Bao gồm:
  - TelegramMessage schema (Pydantic v2)
  - scrape_channel_history()   — async generator, humanized throttling
  - detect_language()          — detect vi/en cho NLP downstream
  - DatabaseWriter             — async bulk upsert vào PostgreSQL
  - CheckpointManager          — resume scrape nếu bị interrupt
  - run_historical_backfill()  — orchestrator chạy multi-channel
"""

from __future__ import annotations

import asyncio
import json
import random
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncGenerator, Optional

import asyncpg
from langdetect import LangDetectException, detect
from pydantic import BaseModel, Field, field_validator
from telethon import TelegramClient
from telethon.errors import FloodWaitError

from data_pipeline.logger import get_logger

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
Path("logs").mkdir(exist_ok=True)
Path("checkpoints/telegram").mkdir(parents=True, exist_ok=True)

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
CRYPTO_ENTITIES = [
    "BTC",
    "ETH",
    "BNB",
    "SOL",
    "XRP",
    "ADA",
    "DOGE",
    "DOT",
    "AVAX",
    "MATIC",
    "LINK",
    "UNI",
    "ATOM",
    "LTC",
    "TRX",
]

SUPPORTED_LANGUAGES = {"vi", "en"}  # PhoBERT & FinBERT
CHECKPOINT_DIR = Path("checkpoints/telegram")


# ---------------------------------------------------------------------------
# Helper: coin extraction
# ---------------------------------------------------------------------------
# Nợ #16 (2026-10-24): bản cũ `coin in text.upper()` so CHUỖI CON — bỏ sót
# "Bitcoin" (2294/5744 tin không được gắn BTC) và gắn nhầm "WHETHER"/"TETHER"
# → ETH, "SOLD"/"SOLOMON" → SOL (~1/3 tag ETH, SOL). Bản này khớp theo RANH
# GIỚI TỪ + bí danh. Mỗi quyết định dưới đây đo trên 76k tin thật, xem
# docs/nhat-ky/2026-10-24_bug_extract-coins-so-chuoi-con-bo-sot-bitcoin-gan-nham-eth-sol.md.
_B = r"(?<!\w)"  # trước: không phải chữ/số ("$BTC", "#SOL", "BTC/USDT" vẫn khớp)
_E = r"(?!\w)"
_PAIR = r"(?:USDT|USDC|FDUSD|BUSD|USD)?"  # "BTCUSDT" dính liền vẫn là BTC


def _ci(body: str) -> str:
    """Không phân biệt hoa thường — cho ticker/tên không trùng từ thông dụng."""
    return rf"(?i:{_B}(?:{body}){_E})"


def _cs(body: str) -> str:
    """Phân biệt hoa thường — cho ticker trùng từ thường (Sol, link, uni...)."""
    return rf"{_B}(?:{body}){_E}"


_COIN_PATTERNS: dict[str, str] = {
    # "Bitcoin Cash"/"Bitcoin SV" là BCH/BSV, không phải BTC.
    "BTC": _ci(rf"btc{_PAIR}|xbt|bitcoins?(?!\s*(?:cash|sv)\b)"),
    "ETH": _ci(rf"eth{_PAIR}|ethereum|ether"),
    # "BNB Chain" khớp (tin về chain ảnh hưởng BNB); "Binance" (sàn) KHÔNG.
    "BNB": _ci(rf"bnb{_PAIR}|bnbchain|binance\s+coin"),
    # "Sol" viết hoa chữ đầu đa số là "GPT-5.6 Sol" (OpenAI) → chỉ SOL/sol.
    "SOL": _cs(rf"SOL{_PAIR}|sol") + "|" + _ci("solana"),
    "XRP": _ci(rf"xrp{_PAIR}|xrpl|ripple"),  # XRPL = XRP Ledger
    "ADA": _cs(rf"ADA{_PAIR}") + "|" + _ci("cardano"),  # "Ada", "CANADA"
    "DOGE": _ci(rf"doge{_PAIR}|dogecoin"),
    "DOT": _cs(rf"DOT{_PAIR}") + "|" + _ci("polkadot"),
    "AVAX": _ci(rf"avax{_PAIR}|avalanche"),
    "MATIC": _ci(rf"matic{_PAIR}|polygon"),
    # "[LINK BÀI](...)": LINK trần là chữ "link". Chỉ nhận $/# , cặp, Chainlink.
    "LINK": rf"[$#]LINK{_E}|{_B}LINK(?:USDT|USDC|FDUSD|BUSD|USD|/USDT|\s+USDT){_E}"
    + "|"
    + _ci("chainlink"),
    "UNI": _cs(rf"UNI{_PAIR}") + "|" + _ci("uniswap"),
    "ATOM": _cs(rf"ATOM{_PAIR}"),  # "Cosmos" quá mơ hồ để làm bí danh
    "LTC": _ci(rf"ltc{_PAIR}|litecoin"),
    # "tron" thường là "trong" gõ thiếu g → tên chain chỉ nhận TRON/Tron.
    "TRX": _ci(rf"trx{_PAIR}") + "|" + _cs("TRON|Tron"),
}
if list(_COIN_PATTERNS) != CRYPTO_ENTITIES:
    raise RuntimeError(
        "_COIN_PATTERNS phải có đúng các coin, đúng thứ tự CRYPTO_ENTITIES"
    )
_COIN_REGEX = {coin: re.compile(p) for coin, p in _COIN_PATTERNS.items()}


def extract_coins(text: str) -> list[str]:
    """
    Coin được nhắc trong tin, theo thứ tự CRYPTO_ENTITIES, không trùng.

    Khớp theo ranh giới từ + bí danh (Bitcoin → BTC, Ripple → XRP), xem
    `_COIN_PATTERNS`. Trả về dạng NGẮN ("BTC"), quy ước ở data_pipeline/symbols.py.
    """
    if not text:
        return []
    return [coin for coin, rx in _COIN_REGEX.items() if rx.search(text)]


# ---------------------------------------------------------------------------
# Helper: language detection
# ---------------------------------------------------------------------------
def detect_language(text: str) -> Optional[str]:
    """
    Detect language of a message.
    Returns 'vi', 'en', or None (unsupported / too short to detect).

    Used downstream to route:
      - 'vi' → PhoBERT sentiment pipeline
      - 'en' → FinBERT sentiment pipeline
      - None → skip sentiment analysis
    """
    if not text or len(text.strip()) < 20:
        return None
    try:
        lang = detect(text)
        return lang if lang in SUPPORTED_LANGUAGES else None
    except LangDetectException:
        return None


# ---------------------------------------------------------------------------
# Pydantic Schema
# ---------------------------------------------------------------------------
class TelegramMessage(BaseModel):
    """Input data standardization schema using Pydantic V2."""

    id: int
    channel_name: str
    message_text: Optional[str]
    language: Optional[str] = None  # 'vi' | 'en' | None
    views: int = Field(default=0, ge=0)
    forwards: int = Field(default=0, ge=0)
    created_at: datetime
    coins_mentioned: list[str] = []

    @field_validator("message_text")
    @classmethod
    def text_not_too_short(cls, v: Optional[str]) -> Optional[str]:
        if v and len(v.strip()) < 10:
            raise ValueError("Message too short")
        return v


# ---------------------------------------------------------------------------
# Checkpoint Manager
# ---------------------------------------------------------------------------
class CheckpointManager:
    """
    Lưu/đọc trạng thái scrape để resume nếu bị interrupt.

    File: checkpoints/telegram/<channel_safe>.json
    Format: { "last_message_id": int, "last_scraped_at": ISO8601 }
    """

    def __init__(self, channel: str):
        CHECKPOINT_DIR.mkdir(parents=True, exist_ok=True)
        safe_name = channel.lstrip("@").replace("/", "_")
        self._path = CHECKPOINT_DIR / f"{safe_name}.json"

    def load(self) -> Optional[dict]:
        if self._path.exists():
            with open(self._path) as f:
                data = json.load(f)
            logger.info(
                f"[CHECKPOINT] Loaded for {self._path.stem}: "
                f"last_id={data.get('last_message_id')}"
            )
            return data
        return None

    def save(self, last_message_id: int) -> None:
        with open(self._path, "w") as f:
            json.dump(
                {
                    "last_message_id": last_message_id,
                    "last_scraped_at": datetime.now(timezone.utc).isoformat(),
                },
                f,
                indent=2,
            )

    def clear(self) -> None:
        if self._path.exists():
            self._path.unlink()


# ---------------------------------------------------------------------------
# Async Generator — scrape_channel_history
# ---------------------------------------------------------------------------
def parse_message(message, channel: str) -> Optional[TelegramMessage]:
    """
    Telethon Message -> TelegramMessage. None nếu không có text hoặc không
    qua validator (vd text < 10 ký tự) — log DEBUG, không phải lỗi.
    """
    if not message.text:
        return None
    try:
        return TelegramMessage(
            id=message.id,
            channel_name=channel,
            message_text=message.text,
            language=detect_language(message.text),
            views=getattr(message, "views", 0) or 0,
            forwards=getattr(message, "forwards", 0) or 0,
            created_at=message.date,
            coins_mentioned=extract_coins(message.text),
        )
    except ValueError as e:
        logger.debug(f"[SKIP] id={message.id} reason={e}")
        return None


async def scrape_message_ids(
    client: TelegramClient,
    channel: str,
    ids: list[int],
) -> AsyncGenerator[TelegramMessage, None]:
    """
    Lấy đúng các msg_id cho trước của 1 kênh (2026-10-08, nợ #15: id lẻ bị
    bỏ vì trùng id kênh khác, không nằm thành khoảng liền nên không dùng
    min_id/max_id được).

    Telethon `iter_messages(ids=...)` gửi 100 id mỗi request, tự chờ 10s
    giữa các request khi > 300 id, trả None cho id không tồn tại/đã xóa.
    FloodWaitError và lỗi khác RAISE (cùng nguyên tắc scrape_channel_history).
    """
    found = 0
    async for message in client.iter_messages(channel, ids=ids):
        if message is None:
            continue
        parsed = parse_message(message, channel)
        if parsed is not None:
            found += 1
            yield parsed
    logger.info(f"[SCRAPER] Done channel={channel} ids={len(ids)} valid={found}")


async def scrape_channel_history(
    client: TelegramClient,
    channel: str,
    limit: Optional[int] = 5000,  # None = không giới hạn (Telethon)
    offset_date: Optional[datetime] = None,
    min_message_id: Optional[int] = None,  # resume từ checkpoint
    oldest_first: bool = False,
    max_message_id: Optional[int] = None,
) -> AsyncGenerator[TelegramMessage, None]:
    """
    Async generator — yield từng TelegramMessage validated.

    Features:
      - Humanized proactive throttling (ngủ ngẫu nhiên mỗi 35–65 msg)
      - FloodWaitError và lỗi khác: log rồi RAISE (2026-10-08), nơi gọi bắt theo kênh
      - Language detection tích hợp
      - min_message_id: dừng khi gặp message cũ hơn checkpoint
      - oldest_first (2026-10-08, nợ #14): lấy từ tin NGAY SAU
        min_message_id đi lên (Telethon `min_id` + `reverse=True`). Bắt buộc
        cho catch-up định kỳ có `limit`: mặc định Telethon trả tin MỚI NHẤT
        trước, nên khi có hơn `limit` tin mới, chỉ `limit` tin mới nhất được
        lưu, watermark MAX(id) nhảy lên đỉnh và phần ở giữa mất vĩnh viễn
        (coin369channel mất 2026-08-19 → 10-06). Backfill sâu (lùi về quá
        khứ theo offset_date) vẫn dùng mặc định newest-first.
      - max_message_id (2026-10-08, backfill lỗ): chỉ lấy tin có id
        < max_message_id (Telethon `max_id`, KHÔNG gồm biên — xem
        telethon/client/messages.py `message.id >= self.max_id`). Chỉ dùng
        cùng oldest_first: lấy đúng khoảng (min_message_id, max_message_id).
    """
    if oldest_first and min_message_id is None:
        raise ValueError("oldest_first=True cần min_message_id (watermark)")
    if max_message_id is not None and not oldest_first:
        raise ValueError("max_message_id chỉ dùng với oldest_first=True")
    message_count = 0

    next_rest_target = random.randint(35, 65)

    logger.info(
        f"[SCRAPER] Start channel={channel} limit={limit} "
        f"offset_date={offset_date} resume_from_id={min_message_id}"
    )

    try:
        if oldest_first:
            range_kw = {"min_id": min_message_id, "reverse": True}
            if max_message_id is not None:
                range_kw["max_id"] = max_message_id
            iterator = client.iter_messages(channel, limit=limit, **range_kw)
        else:
            iterator = client.iter_messages(
                channel,
                limit=limit,
                offset_date=offset_date,
            )
        async for message in iterator:
            # --- Resume: bỏ qua message đã scrape trước đó ---
            if min_message_id and message.id <= min_message_id:
                logger.info(
                    f"[SCRAPER] Reached checkpoint (id={message.id}). "
                    f"Total new messages: {message_count}"
                )
                return

            parsed_msg = parse_message(message, channel)
            if parsed_msg is not None:
                yield parsed_msg
                message_count += 1

            # --- Humanized throttling ---
            if message_count >= next_rest_target:
                sleep_time = round(random.uniform(3.5, 8.2), 2)
                logger.info(
                    f"[THROTTLE] {message_count} msgs scraped. "
                    f"Sleeping {sleep_time}s..."
                )
                await asyncio.sleep(sleep_time)
                next_rest_target = message_count + random.randint(35, 65)

    except FloodWaitError as e:
        # (2026-10-08) RAISE thay vì nuốt. Bản cũ ngủ e.seconds rồi THOÁT
        # generator (không lấy tiếp) → kết quả bị cắt cụt mà nơi gọi tưởng
        # là đã hết tin. Mọi nơi gọi đều có try/except theo kênh; lần chạy
        # sau resume từ watermark.
        logger.warning(f"[FLOOD] channel={channel} Wait={e.seconds}s — dừng kênh này")
        raise

    except Exception as e:
        # (2026-10-08) RAISE sau khi log. Bản cũ chỉ log → DAG catch-up báo
        # success kể cả khi kênh không tồn tại (UsernameInvalidError).
        logger.error(f"[ERROR] channel={channel}: {e}", exc_info=True)
        raise

    finally:
        logger.info(
            f"[SCRAPER] Done channel={channel}. "
            f"Total valid messages: {message_count}"
        )


# ---------------------------------------------------------------------------
# Database Writer
# ---------------------------------------------------------------------------
class DatabaseWriter:
    """
    Async bulk upsert TelegramMessage vào PostgreSQL.

    Dùng asyncpg trực tiếp để tận dụng executemany() hiệu quả hơn ORM.
    ON CONFLICT (channel_name, id) DO NOTHING — safe để chạy lại nhiều lần.
    msg_id chỉ duy nhất trong 1 kênh nên conflict target PHẢI gồm channel_name
    (nợ #15: target cũ (id) bỏ im lặng tin kênh khác trùng id).
    """

    def __init__(self, dsn: str, batch_size: int = 100):
        """
        Args:
            dsn:        PostgreSQL DSN, e.g. "postgresql://user:pass@localhost/crypto_agent"
            batch_size: Flush to DB sau mỗi N messages.
        """
        self._dsn = dsn
        self._batch_size = batch_size
        self._pool: Optional[asyncpg.Pool] = None
        self._buffer: list[TelegramMessage] = []

    async def connect(self) -> None:
        self._pool = await asyncpg.create_pool(self._dsn, min_size=2, max_size=5)
        logger.info("[DB] Connection pool created.")

    async def close(self) -> None:
        if self._pool:
            await self._pool.close()
            logger.info("[DB] Connection pool closed.")

    async def write(self, msg: TelegramMessage) -> None:
        """Buffer message. Flush khi đủ batch_size."""
        self._buffer.append(msg)
        if len(self._buffer) >= self._batch_size:
            await self._flush()

    async def flush_remaining(self) -> None:
        """Gọi cuối pipeline để flush phần dư."""
        if self._buffer:
            await self._flush()

    async def _flush(self) -> None:
        if not self._buffer or not self._pool:
            return

        records = [
            (
                msg.id,
                msg.channel_name,
                msg.message_text,
                msg.language,
                False,  # has_media — schema scraper hiện chưa capture message.media
                msg.views,
                msg.forwards,
                0,  # reply_count — cùng lý do: chưa capture trong schema hiện tại
                msg.coins_mentioned,
                (
                    msg.created_at.replace(tzinfo=None)
                    if msg.created_at.tzinfo is not None
                    else msg.created_at
                ),
                datetime.now(timezone.utc).replace(
                    tzinfo=None
                ),  # ingested_at — naive UTC,
                False,  # is_processed — chưa chạy sentiment, đúng giá trị khởi tạo
            )
            for msg in self._buffer
        ]

        async with self._pool.acquire() as conn:
            await conn.executemany(
                """
                INSERT INTO telegram_messages (
                    id, channel_name, message_text, language,
                    has_media, views, forwards, reply_count,
                    coins_mentioned, created_at, ingested_at, is_processed
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
                ON CONFLICT (channel_name, id) DO NOTHING
                """,
                records,
            )

        logger.info(f"[DB] Flushed {len(self._buffer)} messages to PostgreSQL.")
        self._buffer.clear()


# ---------------------------------------------------------------------------
# Orchestrator — run_historical_backfill
# ---------------------------------------------------------------------------
async def run_historical_backfill(
    client: TelegramClient,
    db_writer: DatabaseWriter,
    channels: list[str],
    limit_per_channel: int = 5000,
    offset_date: Optional[datetime] = None,
    use_checkpoint: bool = True,
) -> None:
    """
    Orchestrator: chạy historical scrape cho nhiều channel tuần tự.

    Tuần tự (không parallel) để tránh Telegram rate limit.
    Mỗi channel dùng CheckpointManager để resume nếu bị interrupt.

    Args:
        client:               Telethon TelegramClient đã authenticated.
        db_writer:            DatabaseWriter đã connected.
        channels:             Danh sách channel username (vd: ['@whale_alert', ...]).
        limit_per_channel:    Số message tối đa mỗi channel.
        offset_date:          Chỉ lấy message trước thời điểm này.
        use_checkpoint:       True = resume từ checkpoint nếu có.
    """
    total_channels = len(channels)

    for idx, channel in enumerate(channels, start=1):
        logger.info(f"[BACKFILL] Processing channel {idx}/{total_channels}: {channel}")

        checkpoint = CheckpointManager(channel)
        min_message_id = None

        if use_checkpoint:
            ckpt_data = checkpoint.load()
            if ckpt_data:
                min_message_id = ckpt_data.get("last_message_id")

        last_id: Optional[int] = None

        try:
            async for msg in scrape_channel_history(
                client=client,
                channel=channel,
                limit=limit_per_channel,
                offset_date=offset_date,
                min_message_id=min_message_id,
            ):
                await db_writer.write(msg)
                last_id = msg.id  # track ID mới nhất (iter_messages đi từ mới → cũ)

            await db_writer.flush_remaining()

        except Exception as e:
            logger.error(f"[BACKFILL] Failed channel={channel}: {e}", exc_info=True)
            # Không raise — tiếp tục channel kế tiếp

        finally:
            # Lưu checkpoint với ID mới nhất đã scrape
            if last_id:
                checkpoint.save(last_id)
                logger.info(
                    f"[BACKFILL] Checkpoint saved for {channel}: last_id={last_id}"
                )

        # Delay giữa các channel để tránh rate limit
        if idx < total_channels:
            inter_channel_delay = round(random.uniform(5.0, 12.0), 2)
            logger.info(f"[BACKFILL] Inter-channel delay: {inter_channel_delay}s...")
            await asyncio.sleep(inter_channel_delay)

    logger.info("[BACKFILL] All channels completed.")


# ---------------------------------------------------------------------------
# Entry point (manual run / test)
# ---------------------------------------------------------------------------
async def main():
    """
    Chạy thử backfill 30 ngày cho các channel trong config.
    Trong production sẽ được gọi bởi Airflow DAG (ngày 7).
    """
    import os
    from datetime import timedelta

    from dotenv import load_dotenv

    load_dotenv()

    API_ID = int(os.environ["TELEGRAM_API_ID"])
    API_HASH = os.environ["TELEGRAM_API_HASH"]

    # Build DSN từ các biến riêng lẻ trong .env
    DB_DSN = (
        f"postgresql://{os.environ['POSTGRES_USER']}:{os.environ['POSTGRES_PASSWORD']}"
        f"@{os.environ.get('POSTGRES_HOST', 'localhost')}"
        f":{os.environ.get('POSTGRES_PORT', '5432')}"
        f"/{os.environ.get('POSTGRES_DB', 'crypto_agent')}"
    )

    # Kênh thử tay (KHÔNG phải danh sách server: data_pipeline/telegram/channels.py)
    TEST_CHANNELS = [
        "@whale_alert",
        "@coingape",
        "@CryptoComNews",
    ]

    # Chỉ lấy 30 ngày gần nhất
    offset = datetime.now(timezone.utc) - timedelta(days=30)

    client = TelegramClient("crypto_session", API_ID, API_HASH)
    db_writer = DatabaseWriter(dsn=DB_DSN, batch_size=100)

    async with client:
        await db_writer.connect()
        try:
            await run_historical_backfill(
                client=client,
                db_writer=db_writer,
                channels=TEST_CHANNELS,
                limit_per_channel=2000,
                offset_date=offset,
                use_checkpoint=True,
            )
        finally:
            await db_writer.close()

    logger.info("Backfill complete. Run verification query:")
    logger.info("  SELECT channel_name, COUNT(*) FROM telegram_messages GROUP BY 1;")


if __name__ == "__main__":
    asyncio.run(main())
