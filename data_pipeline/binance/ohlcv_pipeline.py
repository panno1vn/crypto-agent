import asyncio
import math
import os
import time
from datetime import datetime, timezone
from typing import Awaitable, Callable, List, Optional

from binance import AsyncClient
from dotenv import load_dotenv
from pydantic import BaseModel, ValidationInfo, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from data_pipeline.logger import get_logger  # FIX 4: dùng logger tập trung
from data_pipeline.models import TIMEFRAME_DURATION
from rag.config import get_db_dsn

# ---------------------------------------------------------------------------
# Setup môi trường
# ---------------------------------------------------------------------------
load_dotenv()

# FIX 4: get_logger thay vì basicConfig
logger = get_logger(__name__)

BINANCE_API_KEY = os.getenv("BINANCE_API_KEY")
BINANCE_SECRET = os.getenv("BINANCE_SECRET")

# Nợ #18 (2026-10-26): engine tạo LƯỜI, DSN từ rag.config.get_db_dsn (thiếu
# POSTGRES_* → raise). Trước đây engine tạo ở module level với default
# postgres/postgres@localhost — import module (kể cả unit test, reconcile,
# dag_monitor chỉ cần TIMEFRAMES) cũng dựng engine; thiếu env thì âm thầm trỏ
# localhost. Giờ import không cần env; lần đầu chạm DB mới đọc env.
_engine_cache: Optional[AsyncEngine] = None


def _engine() -> AsyncEngine:
    global _engine_cache
    if _engine_cache is None:
        _engine_cache = create_async_engine(
            get_db_dsn().replace("postgresql://", "postgresql+asyncpg://", 1),
            echo=False,
        )
    return _engine_cache


TIMEFRAMES = ["15m", "1h", "4h", "1d"]
COINS = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT"]

# Số ngày backfill mặc định (2026-11-21, diễn tập khởi động sạch D-2026-11-20d).
# analyze_confluence lấy 200 nến MỖI khung (technical_analysis/confluence.py,
# fetch_ohlcv_from_db(..., limit=200)) → khung 1d cần >= 200 ngày. Backfill 90
# ngày (mặc định cũ) chỉ có 89 nến 1d: hướng/độ mạnh/SL/TP KHÔNG đổi nhưng danh
# sách S/R mất các đáy cũ → nearest_support/nearest_resistance/tp_obstructed_by
# trong sổ khác 26-28/60 ca so với DB đủ lịch sử (đo 2026-11-21). 250 ngày: khớp
# 60/60. tests/unit/test_ohlcv_pipeline.py giữ hằng số này >= limit của confluence.
BACKFILL_DAYS_DEFAULT = 250

# Số dòng INSERT trong 1 transaction — tránh transaction quá lớn (FIX 5)
INSERT_CHUNK_SIZE = 2000


# ---------------------------------------------------------------------------
# Pydantic Schema
# ---------------------------------------------------------------------------
class OHLCV(BaseModel):
    coin: str
    timeframe: str
    # FIX (Ngày 20): trước đây comment ghi "luôn timezone-aware UTC (FIX 1)".
    # Sai — cột DB thật (models.py: Column(DateTime), KHÔNG có
    # timezone=True) là TIMESTAMP WITHOUT TIME ZONE, tức PHẢI naive.
    # Naive ở đây LUÔN mang nghĩa UTC (quy ước dùng xuyên suốt project,
    # xem nlp/engagement_weighting.py _utc_naive_now()). Đây là nguyên
    # nhân gốc của lỗi asyncpg "can't subtract offset-naive and
    # offset-aware datetimes" khi backfill Ngày 20 — không phải 20 lỗi
    # rời rạc, chỉ 1 nguyên nhân duy nhất lặp lại ở mọi coin/timeframe.
    open_time: datetime  # naive, UTC theo quy ước — KHÔNG mang tzinfo
    open: float
    high: float
    low: float
    close: float
    volume: float

    @field_validator("open", "high", "low", "close")
    @classmethod
    def price_must_be_positive(cls, v: float, info: ValidationInfo) -> float:
        """Giá không được âm — nếu âm là dữ liệu lỗi thật sự."""
        if v < 0:
            raise ValueError(f"Giá {info.field_name} bị âm ({v})")
        return v

    @field_validator("volume")
    @classmethod
    def volume_must_be_non_negative(cls, v: float) -> float:
        """
        FIX 3: volume == 0 KHÔNG phải lỗi.

        Lý do: coin thanh khoản thấp (XRPUSDT khung 15m lúc thị trường
        đứng yên) có thể không có giao dịch → volume = 0 là dữ liệu thật.

        Nếu reject, ta mất nến thật → tạo "gap giả" → RSI/MACD tính sai.
        Chỉ reject volume âm (không thể có trong thực tế).
        """
        if v < 0:
            raise ValueError(f"Volume âm ({v}) — dữ liệu lỗi")
        return v


# ---------------------------------------------------------------------------
# parse_kline
# ---------------------------------------------------------------------------
def parse_kline(kline: list, coin: str, timeframe: str) -> OHLCV:
    """
    Chuyển raw kline list từ Binance thành OHLCV schema.

    TIMEZONE (sửa Ngày 20 — comment "FIX 1" cũ SAI, xem docstring OHLCV
    ở trên):
        Binance trả về timestamp ms (UTC). Convert sang aware-UTC để
        parse đúng, rồi STRIP tzinfo trước khi trả về — cột DB thật là
        TIMESTAMP WITHOUT TIME ZONE, asyncpg sẽ raise DataError nếu
        nhận datetime có tzinfo cho cột này. Giá trị GIỜ không đổi,
        chỉ bỏ tzinfo — không phải dịch giờ.

    Kline format (Binance):
        [0]  open_time (ms)
        [1]  open
        [2]  high
        [3]  low
        [4]  close
        [5]  volume
        ...  (các field khác không dùng)
    """
    return OHLCV(
        coin=coin,
        timeframe=timeframe,
        # Parse đúng UTC rồi strip tzinfo — khớp cột DB naive (xem note ở trên).
        open_time=datetime.fromtimestamp(kline[0] / 1000, tz=timezone.utc).replace(
            tzinfo=None
        ),
        open=float(kline[1]),
        high=float(kline[2]),
        low=float(kline[3]),
        close=float(kline[4]),
        volume=float(kline[5]),
    )


# ---------------------------------------------------------------------------
# validate_gaps
# ---------------------------------------------------------------------------
def validate_gaps(data: List[OHLCV], timeframe: str) -> List[OHLCV]:
    """
    Scan chuỗi nến và cảnh báo nếu có khoảng trống bất thường.

    Không xóa nến nào — chỉ LOG WARNING để biết data có vấn đề.
    Ngưỡng: gap > 2.5x chu kỳ timeframe được coi là bất thường.

    Returns:
        Danh sách OHLCV gốc (không thay đổi) — function này chỉ kiểm tra.
    """
    if len(data) < 2:
        return data

    # Dùng chung TIMEFRAME_DURATION (data_pipeline/models.py) — bỏ bảng
    # TIMEFRAME_SECONDS trùng lặp (nợ #18): 2 bảng độ dài khung có thể lệch.
    max_allowed_gap = TIMEFRAME_DURATION[timeframe] * 2.5

    for i in range(1, len(data)):
        time_diff = data[i].open_time - data[i - 1].open_time
        if time_diff > max_allowed_gap:
            logger.warning(
                f"[GAP DETECTED] {data[i].coin} {timeframe}: "
                f"{data[i - 1].open_time} → {data[i].open_time} "
                f"(gap = {time_diff})"
            )

    return data


# ---------------------------------------------------------------------------
# drop_unclosed_klines (2026-10-26)
# ---------------------------------------------------------------------------
def drop_unclosed_klines(raw_klines: List[list], now_ms: int) -> List[list]:
    """
    Bỏ nến CHƯA ĐÓNG (close_time >= now) khỏi kết quả Binance.

    get_historical_klines trả tới hiện tại, phần tử cuối là nến đang chạy.
    Trước 2026-10-26 nến đó được ghi rồi ON CONFLICT DO NOTHING đóng băng
    nó: đối chiếu Binance ngày 2026-10-26, mỗi coin 90/4646 nến 1h, 22/194
    nến 1d lệch, volume trung vị 0,5% volume thật (ghi vài giây sau khi
    mở). Chỉ ghi nến đã đóng thì mọi dòng trong bảng là giá trị cuối cùng,
    và nến chưa đóng sẽ được ghi ở lần sync sau.

    Kline format: [6] close_time (ms) — Binance tính sẵn, không tự cộng
    TIMEFRAME_DURATION.

    Raises:
        ValueError: kline thiếu trường close_time.
    """
    closed = []
    for k in raw_klines:
        if len(k) < 7:
            raise ValueError(f"kline thiếu close_time (cần ≥ 7 trường): {k}")
        if int(k[6]) < now_ms:
            closed.append(k)
    return closed


# ---------------------------------------------------------------------------
# fetch_ohlcv
# ---------------------------------------------------------------------------
async def fetch_ohlcv(
    client: AsyncClient,
    coin: str,
    timeframe: str,
    days_back: int = 90,
) -> List[OHLCV]:
    """
    Fetch và validate OHLCV data từ Binance cho 1 cặp coin/timeframe.

    Returns:
        List OHLCV đã pass validation và gap-check.
        Trả về list rỗng nếu Binance không có data.
    """
    start_str = f"{days_back} days ago UTC"
    raw_klines = await client.get_historical_klines(
        symbol=coin, interval=timeframe, start_str=start_str
    )
    n_raw = len(raw_klines)
    raw_klines = drop_unclosed_klines(raw_klines, now_ms=int(time.time() * 1000))
    if n_raw != len(raw_klines):
        logger.debug(
            f"[FETCH] {coin} {timeframe}: bỏ {n_raw - len(raw_klines)} nến chưa đóng"
        )

    parsed: List[OHLCV] = []
    skipped = 0

    for k in raw_klines:
        try:
            parsed.append(parse_kline(k, coin, timeframe))
        except ValueError as e:
            # Chỉ skip nến có giá âm thật sự — volume == 0 đã được cho qua ở validator
            logger.warning(f"[INVALID KLINE] {coin} {timeframe}: {e}")
            skipped += 1

    if skipped:
        logger.warning(f"[FETCH] {coin} {timeframe}: bỏ qua {skipped} nến không hợp lệ")

    return validate_gaps(parsed, timeframe)


# ---------------------------------------------------------------------------
# bulk_insert_ohlcv
# ---------------------------------------------------------------------------
async def bulk_insert_ohlcv(data: List[OHLCV]) -> None:
    """
    Upsert danh sách OHLCV vào PostgreSQL theo từng chunk.

    FIX 5 — CHUNK INSERT:
        Thay vì insert cả 8640 dòng (15m × 90 ngày) trong 1 transaction,
        chia thành lô INSERT_CHUNK_SIZE dòng.
        Lý do: transaction quá lớn chiếm lock lâu, dễ timeout, khó rollback.

    ON CONFLICT DO NOTHING:
        Safe để chạy lại nhiều lần (idempotent).
        Nếu nến đã tồn tại → bỏ qua, không ghi đè.
    """
    if not data:
        return

    insert_query = text(
        """
        INSERT INTO ohlcv (coin, timeframe, open_time, open, high, low, close, volume)
        VALUES (:coin, :timeframe, :open_time, :open, :high, :low, :close, :volume)
        ON CONFLICT (coin, timeframe, open_time) DO NOTHING
    """
    )

    # Chunk theo INSERT_CHUNK_SIZE để tránh transaction quá lớn
    for chunk_start in range(0, len(data), INSERT_CHUNK_SIZE):
        chunk = data[chunk_start : chunk_start + INSERT_CHUNK_SIZE]
        values = [item.model_dump() for item in chunk]

        async with _engine().begin() as conn:
            await conn.execute(insert_query, values)

        logger.debug(
            f"[DB] Inserted chunk {chunk_start // INSERT_CHUNK_SIZE + 1}: "
            f"{len(chunk)} rows"
        )


# ---------------------------------------------------------------------------
# Cửa sổ quét lùi theo watermark (2026-10-08, nợ #14)
# ---------------------------------------------------------------------------
def days_back_since(
    last_open_time: Optional[datetime], now: datetime, min_days: int = 2
) -> int:
    """
    Số ngày cần quét lùi để lấp từ nến cuối cùng đã có tới `now`.

    Trước 2026-10-08, DAG luôn quét cố định 2 ngày: stack tắt từ 2026-08-19
    tới 2026-10-07 → lỗ 47 ngày không bao giờ được lấp, không có cảnh báo.
    Giờ cửa sổ = khoảng trống thật + 1 ngày biên, tối thiểu `min_days`.

    Raises:
        ValueError: chưa có nến nào (phải chạy backfill_all() đầy đủ trước),
            hoặc nến cuối nằm ở tương lai (lệch timezone — quy ước naive=UTC).
    """
    if last_open_time is None:
        raise ValueError(
            "chưa có nến nào cho cặp này — chạy backfill_all() trước "
            f"(mặc định {BACKFILL_DAYS_DEFAULT} ngày)"
        )
    if last_open_time > now:
        raise ValueError(
            f"nến cuối {last_open_time} ở sau now={now} — lệch timezone? "
            f"(quy ước: naive = UTC)"
        )
    gap_days = (now - last_open_time).total_seconds() / 86400
    return max(min_days, math.ceil(gap_days) + 1)


async def get_last_open_time(coin: str, timeframe: str) -> Optional[datetime]:
    query = text(
        "SELECT max(open_time) FROM ohlcv WHERE coin = :coin AND timeframe = :tf"
    )
    async with _engine().connect() as conn:
        result = await conn.execute(query, {"coin": coin, "tf": timeframe})
        return result.scalar_one_or_none()


# ---------------------------------------------------------------------------
# Vòng lặp chung cho backfill_all và sync_recent  ← FIX 2: error isolation
# ---------------------------------------------------------------------------
async def _sync_pairs(
    days_for_pair: Callable[[str, str], Awaitable[int]], label: str
) -> None:
    """
    Chạy tuần tự mọi COINS × TIMEFRAMES.

    FIX 2 — ERROR ISOLATION: try/except theo từng cặp coin/tf, 1 cặp lỗi
    không làm chết các cặp còn lại.

    (2026-10-08) FAIL LOUDLY: trước đây lỗi chỉ được log, hàm vẫn kết thúc
    bình thường → DAG báo success kể cả khi mọi cặp lỗi. Giờ chạy hết các
    cặp rồi raise RuntimeError nếu có cặp lỗi, để Airflow đánh FAILED và
    retry.
    """
    client = await AsyncClient.create(
        api_key=BINANCE_API_KEY, api_secret=BINANCE_SECRET  # gitleaks:allow (tên biến)
    )

    success_count = 0
    failed: list[str] = []

    try:
        for coin in COINS:
            for tf in TIMEFRAMES:
                try:
                    days_back = await days_for_pair(coin, tf)
                    logger.info(
                        f"[{label}] Đang xử lý {coin} {tf} ({days_back} ngày)..."
                    )

                    data = await fetch_ohlcv(client, coin, tf, days_back=days_back)

                    if not data:
                        logger.warning(f"[{label}] {coin} {tf}: không có data")
                        continue

                    await bulk_insert_ohlcv(data)

                    logger.info(f"[{label}] ✓ {coin} {tf}: {len(data)} nến đã lưu")
                    success_count += 1

                except Exception as e:
                    logger.error(f"[{label}] ✗ {coin} {tf}: {e}", exc_info=True)
                    failed.append(f"{coin} {tf}")

                # Tránh Binance rate limit giữa mỗi request
                await asyncio.sleep(0.5)

    finally:
        await client.close_connection()
        if _engine_cache is not None:
            await _engine_cache.dispose()
        logger.info(
            f"[{label}] Hoàn thành. "
            f"Thành công: {success_count} | Lỗi: {len(failed)} "
            f"/ {len(COINS) * len(TIMEFRAMES)} cặp"
        )

    if failed:
        raise RuntimeError(f"[{label}] {len(failed)} cặp lỗi: {', '.join(failed)}")


async def backfill_all(days_back: int = BACKFILL_DAYS_DEFAULT) -> None:
    """Backfill đầy đủ: mọi cặp quét lùi cùng `days_back` ngày."""
    logger.info(
        f"[BACKFILL] Bắt đầu backfill {len(COINS)} coins × "
        f"{len(TIMEFRAMES)} timeframes × {days_back} ngày"
    )

    async def fixed(coin: str, tf: str) -> int:
        return days_back

    await _sync_pairs(fixed, "BACKFILL")


async def sync_recent(min_days_back: int = 2) -> None:
    """
    Đồng bộ định kỳ (DAG mỗi giờ): mỗi cặp quét lùi từ nến cuối đã có trong
    DB (days_back_since), không phải cửa sổ cố định. Tự lấp lỗ khi stack
    từng tắt lâu hơn min_days_back.
    """
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    async def from_watermark(coin: str, tf: str) -> int:
        return days_back_since(
            await get_last_open_time(coin, tf), now, min_days=min_days_back
        )

    await _sync_pairs(from_watermark, "SYNC")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    # Windows/WSL2: tránh lỗi "Event loop is closed"
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    asyncio.run(backfill_all())
