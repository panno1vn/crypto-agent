"""
tests/unit/test_ohlcv_pipeline.py

Ngày 7 — Unit Tests cho OHLCV Pipeline
========================================
Covers:
  - parse_kline: timezone, giá trị hợp lệ
  - OHLCV validator: giá âm, volume == 0, volume âm
  - validate_gaps: không xóa nến, chỉ warn
"""

from datetime import datetime, timezone

import pytest

from data_pipeline.binance.ohlcv_pipeline import OHLCV, parse_kline, validate_gaps


# ---------------------------------------------------------------------------
# Fixture — raw kline giả từ Binance
# ---------------------------------------------------------------------------
def make_raw_kline(
    open_time_ms: int = 1_700_000_000_000,
    open: float = 35000.0,
    high: float = 36000.0,
    low: float = 34000.0,
    close: float = 35500.0,
    volume: float = 100.0,
) -> list:
    """Tạo raw kline list theo format Binance (chỉ dùng 6 field đầu)."""
    return [open_time_ms, str(open), str(high), str(low), str(close), str(volume)]


# ---------------------------------------------------------------------------
# Group 1: parse_kline — timezone awareness (FIX 1)
# ---------------------------------------------------------------------------


def test_parse_kline_returns_naive_utc_datetime():
    """
    open_time phải là naive datetime (UTC theo quy ước project).

    Đây là FIX quan trọng nhất: trước đây code gọi .replace(tzinfo=utc)
    khiến datetime mang tzinfo trong khi cột DB naive → asyncpg lỗi.
    """
    kline = make_raw_kline(open_time_ms=1_700_000_000_000)
    result = parse_kline(kline, "BTCUSDT", "1h")

    # Phải naive — KHÔNG được mang tzinfo (cột DB là TIMESTAMP WITHOUT TIME ZONE)
    assert result.open_time.tzinfo is None, (
        "open_time phải là naive datetime (UTC theo quy ước project). "
        "Cột DB là TIMESTAMP WITHOUT TIME ZONE — không được gắn tzinfo!"
    )


def test_parse_kline_correct_values():
    """parse_kline chuyển đúng tất cả giá trị từ raw kline."""
    kline = make_raw_kline(
        open=35000.0, high=36000.0, low=34000.0, close=35500.0, volume=100.0
    )
    result = parse_kline(kline, "ETHUSDT", "4h")

    assert result.coin == "ETHUSDT"
    assert result.timeframe == "4h"
    assert result.open == 35000.0
    assert result.high == 36000.0
    assert result.low == 34000.0
    assert result.close == 35500.0
    assert result.volume == 100.0


# ---------------------------------------------------------------------------
# Group 2: OHLCV Validators
# ---------------------------------------------------------------------------


def test_ohlcv_rejects_negative_price():
    """Giá âm phải bị reject — không thể xảy ra trong thực tế."""
    with pytest.raises(ValueError, match="âm"):
        OHLCV(
            coin="BTCUSDT",
            timeframe="1h",
            open_time=datetime.now(timezone.utc),
            open=-1.0,
            high=100.0,
            low=50.0,
            close=80.0,
            volume=10.0,
        )


def test_ohlcv_accepts_zero_volume():
    """
    volume == 0 PHẢI được chấp nhận (FIX 3).

    Lý do: coin thanh khoản thấp hoặc thị trường đứng yên có thể có
    volume = 0 trong một nến. Reject sẽ tạo gap giả trong chuỗi OHLCV,
    làm RSI/MACD tính sai ở tuần 2.
    """
    candle = OHLCV(
        coin="XRPUSDT",
        timeframe="15m",
        open_time=datetime.now(timezone.utc),
        open=0.5,
        high=0.51,
        low=0.49,
        close=0.50,
        volume=0.0,
    )
    assert candle.volume == 0.0, "volume == 0 phải được chấp nhận"


def test_ohlcv_rejects_negative_volume():
    """Volume âm là dữ liệu lỗi thật sự — phải bị reject."""
    with pytest.raises(ValueError):
        OHLCV(
            coin="BTCUSDT",
            timeframe="1h",
            open_time=datetime.now(timezone.utc),
            open=35000.0,
            high=36000.0,
            low=34000.0,
            close=35500.0,
            volume=-5.0,
        )


def test_ohlcv_accepts_valid_candle():
    """Nến hợp lệ đầy đủ phải được tạo thành công."""
    candle = OHLCV(
        coin="BTCUSDT",
        timeframe="1h",
        open_time=datetime.now(timezone.utc),
        open=35000.0,
        high=36000.0,
        low=34000.0,
        close=35500.0,
        volume=150.0,
    )
    assert candle.coin == "BTCUSDT"


# ---------------------------------------------------------------------------
# Group 3: validate_gaps
# ---------------------------------------------------------------------------


def make_ohlcv_at(ts: datetime) -> OHLCV:
    """Helper tạo OHLCV với open_time tùy chọn."""
    return OHLCV(
        coin="BTCUSDT",
        timeframe="1h",
        open_time=ts,
        open=35000.0,
        high=36000.0,
        low=34000.0,
        close=35500.0,
        volume=10.0,
    )


def test_validate_gaps_returns_all_candles():
    """
    validate_gaps KHÔNG xóa nến — chỉ cảnh báo.

    Dù có gap bất thường, tất cả nến vẫn phải được trả về.
    """
    from datetime import timedelta

    base = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
    candles = [
        make_ohlcv_at(base),
        make_ohlcv_at(base + timedelta(hours=1)),
        make_ohlcv_at(base + timedelta(hours=10)),  # gap lớn bất thường
        make_ohlcv_at(base + timedelta(hours=11)),
    ]

    result = validate_gaps(candles, "1h")
    # Phải trả về đúng 4 nến, không bị mất nến nào
    assert len(result) == 4


def test_validate_gaps_single_candle():
    """Chỉ có 1 nến → không có gì để compare → trả về nguyên."""
    base = datetime(2024, 1, 1, tzinfo=timezone.utc)
    candles = [make_ohlcv_at(base)]
    result = validate_gaps(candles, "1h")
    assert len(result) == 1


# ---------------------------------------------------------------------------
# 2026-10-08, nợ #14 — cửa sổ quét lùi theo watermark + fail loudly
# ---------------------------------------------------------------------------
from datetime import timedelta  # noqa: E402
from unittest.mock import AsyncMock, patch  # noqa: E402

from data_pipeline.binance import ohlcv_pipeline  # noqa: E402
from data_pipeline.binance.ohlcv_pipeline import days_back_since  # noqa: E402

NOW = datetime(2026, 10, 7, 18, 0)


def test_days_back_since_lo_47_ngay_quet_du():
    # Lỗ thật: nến cuối 2026-08-19 17:00, DAG chạy lại 2026-10-07 18:00.
    days = days_back_since(datetime(2026, 8, 19, 17, 0), NOW)
    assert days == 51  # 49 ngày 1 giờ = 49.04 → ceil = 50, + 1 ngày biên
    assert NOW - timedelta(days=days) < datetime(2026, 8, 19, 17, 0)


def test_days_back_since_binh_thuong_giu_toi_thieu():
    assert days_back_since(NOW - timedelta(hours=1), NOW, min_days=2) == 2


def test_days_back_since_chua_co_nen_thi_raise():
    with pytest.raises(ValueError):
        days_back_since(None, NOW)


def test_days_back_since_nen_o_tuong_lai_thi_raise():
    with pytest.raises(ValueError):
        days_back_since(NOW + timedelta(hours=7), NOW)


async def test_sync_pairs_raise_khi_co_cap_loi():
    # Mock biên mạng (Binance client) và DB. Trước 2026-10-08 hàm này log
    # lỗi rồi kết thúc bình thường → DAG báo success dù không lấy được gì.
    fake_client = AsyncMock()

    async def days(coin, tf):
        return 2

    with patch.object(
        ohlcv_pipeline.AsyncClient, "create", new=AsyncMock(return_value=fake_client)
    ), patch.object(
        ohlcv_pipeline, "fetch_ohlcv", new=AsyncMock(side_effect=OSError("mạng"))
    ), patch.object(
        ohlcv_pipeline, "_engine", new=lambda: AsyncMock()
    ), patch.object(
        ohlcv_pipeline.asyncio, "sleep", new=AsyncMock()
    ):
        with pytest.raises(RuntimeError, match="20 cặp lỗi"):
            await ohlcv_pipeline._sync_pairs(days, "TEST")
    fake_client.close_connection.assert_awaited_once()


# ---------------------------------------------------------------------------
# drop_unclosed_klines (2026-10-26): nến đang chạy bị ghi rồi đóng băng
# ---------------------------------------------------------------------------
from data_pipeline.binance.ohlcv_pipeline import drop_unclosed_klines  # noqa: E402

H_MS = 3_600_000
T14_MS = 1_792_936_800_000  # 2026-10-25 14:00 UTC — nến BNB 1h lệch thật


def _kline_12(open_ms: int, interval_ms: int = H_MS) -> list:
    # Đủ 12 trường như Binance trả; [6] = close_time = open + interval - 1.
    return [open_ms, "737.7", "737.33", "737.17", "737.17", "3.321",
            open_ms + interval_ms - 1, "0", 10, "0", "0", "0"]  # fmt: skip


def test_drop_unclosed_bo_nen_dang_chay():
    # DAG chạy 14:00:05 — nến 13:00 vừa đóng, nến 14:00 mới chạy 5 giây.
    ks = [_kline_12(T14_MS - H_MS), _kline_12(T14_MS)]
    kept = drop_unclosed_klines(ks, now_ms=T14_MS + 5_000)
    assert [k[0] for k in kept] == [T14_MS - H_MS]


def test_drop_unclosed_giu_nen_dong_dung_moc():
    # close_time = 13:59:59.999 < now = 14:00:00.000 → đã đóng
    kept = drop_unclosed_klines([_kline_12(T14_MS - H_MS)], now_ms=T14_MS)
    assert len(kept) == 1


def test_drop_unclosed_nen_1d_trong_ngay_bi_bo():
    day_ms = 24 * H_MS
    d0 = T14_MS - 14 * H_MS  # 2026-10-25 00:00 UTC
    kept = drop_unclosed_klines(
        [_kline_12(d0 - day_ms, day_ms), _kline_12(d0, day_ms)], now_ms=T14_MS
    )
    assert [k[0] for k in kept] == [d0 - day_ms]


def test_drop_unclosed_kline_thieu_close_time_thi_raise():
    with pytest.raises(ValueError):
        drop_unclosed_klines([make_raw_kline()], now_ms=T14_MS)


async def test_fetch_ohlcv_khong_tra_nen_chua_dong():
    # Biên mạng giả lập; kiểm fetch_ohlcv THẬT SỰ gọi bộ lọc (không chỉ hàm thuần).
    client = AsyncMock()
    client.get_historical_klines.return_value = [
        _kline_12(T14_MS - H_MS),
        _kline_12(T14_MS),
    ]
    with patch.object(ohlcv_pipeline.time, "time", return_value=T14_MS / 1000 + 5):
        data = await ohlcv_pipeline.fetch_ohlcv(client, "BNBUSDT", "1h", days_back=2)
    assert [d.open_time for d in data] == [datetime(2026, 10, 25, 13, 0)]


# ---------------------------------------------------------------------------
# 2026-11-21 — backfill phải đủ sâu cho confluence (diễn tập khởi động sạch)
# ---------------------------------------------------------------------------
def _confluence_candle_limit() -> int:
    """limit= của fetch_ohlcv_from_db trong analyze_confluence, đọc từ source (AST)."""
    import ast
    from pathlib import Path

    src = Path(__file__).resolve().parents[2] / "technical_analysis" / "confluence.py"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    fn = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.AsyncFunctionDef) and n.name == "analyze_confluence"
    )
    limits = [
        kw.value.value
        for call in ast.walk(fn)
        if isinstance(call, ast.Call)
        and getattr(call.func, "id", None) == "fetch_ohlcv_from_db"
        for kw in call.keywords
        if kw.arg == "limit"
    ]
    assert len(limits) == 1, f"không tìm thấy đúng 1 limit= trong confluence: {limits}"
    return limits[0]


def test_backfill_mac_dinh_du_nen_1d_cho_confluence():
    # Server bắt đầu với DB rỗng (D-2026-11-20d): backfill 90 ngày = 89 nến 1d
    # < 200 nến confluence dùng → S/R trong sổ khác DB đủ lịch sử 26-28/60 ca
    # (đo 2026-11-21). 1 ngày = 1 nến 1d; nến hôm nay chưa đóng → cần > limit.
    import inspect

    from data_pipeline.binance.ohlcv_pipeline import BACKFILL_DAYS_DEFAULT, backfill_all

    limit = _confluence_candle_limit()
    assert BACKFILL_DAYS_DEFAULT > limit
    default = inspect.signature(backfill_all).parameters["days_back"].default
    assert default == BACKFILL_DAYS_DEFAULT
