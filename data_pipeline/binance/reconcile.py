"""
data_pipeline/binance/reconcile.py

Đối chiếu bảng ohlcv với Binance (klines public, chỉ đọc). Lõi dùng chung cho
scripts/manual/reconcile_ohlcv.py (check/repair toàn bảng) và dag_monitor
(cửa sổ gần) — nằm trong data_pipeline/ vì container Airflow không mount
scripts/.

Vì sao cần: trước 2026-10-26 sync ghi nến ĐANG CHẠY rồi ON CONFLICT DO NOTHING
đóng băng nó (1.218 nến lệch, docs/nhat-ky/2026-10-26_bug_ohlcv-...). Check
"đủ nến" (check_ohlcv_gaps) không thấy lỗi GIÁ TRỊ; chỉ so với nguồn mới thấy.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Callable, Iterable, Optional

from sqlalchemy import text

FIELDS = ("open", "high", "low", "close", "volume")  # kline [1]..[5]


def _utc(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).replace(tzinfo=None)


def _ms(t: datetime) -> int:
    return int(t.replace(tzinfo=timezone.utc).timestamp() * 1000)


def compare(db_rows: list, klines: list, now_ms: int) -> dict:
    """
    db_rows: (open_time, open, high, low, close, volume) đọc từ DB.
    Trả {"mismatch": [...], "unclosed": [...], "not_on_binance": [...]}.
    So sau khi đổi về float, cùng đường đi của pipeline (parse_kline → float →
    NUMERIC(20,8)): volume XRP 1d 100195741.9 lưu thành ...90000001. So
    Decimal chính xác báo thêm 64 nến XRP "lệch" chỉ vì làm tròn float.
    """
    by_open = {_utc(k[0]): k for k in klines}
    out = {"mismatch": [], "unclosed": [], "not_on_binance": []}
    for row in db_rows:
        t = row[0]
        k = by_open.get(t)
        if k is None:
            out["not_on_binance"].append({"open_time": t.isoformat()})
            continue
        old = dict(zip(FIELDS, (Decimal(str(v)) for v in row[1:6])))
        if int(k[6]) >= now_ms:
            out["unclosed"].append({"open_time": t.isoformat(), "old": old})
            continue
        new = dict(zip(FIELDS, (Decimal(x) for x in k[1:6])))
        if any(float(old[f]) != float(new[f]) for f in FIELDS):
            out["mismatch"].append({"open_time": t.isoformat(), "old": old, "new": new})
    return out


async def scan(
    engine,
    client,
    coins: Iterable[str],
    timeframes: Iterable[str],
    since: Optional[datetime] = None,
    progress: Optional[Callable[[str], None]] = None,
) -> dict:
    """
    Đối chiếu mọi (coin, khung) — cả bảng, hoặc chỉ nến open_time >= since
    (naive UTC). Bảng rỗng trong phạm vi → raise (không có gì để so là bất thường).
    """
    now_ms = int(time.time() * 1000)
    result = {}
    async with engine.connect() as conn:
        for coin in coins:
            for tf in timeframes:
                rows = (
                    await conn.execute(
                        text(
                            "SELECT open_time, open, high, low, close, volume FROM ohlcv "
                            "WHERE coin = :c AND timeframe = :tf AND open_time >= :s "
                            "ORDER BY open_time"
                        ),
                        {"c": coin, "tf": tf, "s": since or datetime(1970, 1, 1)},
                    )
                ).all()
                if not rows:
                    raise RuntimeError(f"{coin} {tf}: không có nến từ {since}")
                # +1 ms: python-binance trả 0 nến khi start == end (cửa sổ 48 giờ
                # chỉ có 1 nến 1d → "Binance không có" giả, 2026-10-26).
                klines = await client.get_historical_klines(
                    symbol=coin,
                    interval=tf,
                    start_str=_ms(rows[0][0]),
                    end_str=_ms(rows[-1][0]) + 1,
                )
                r = compare(rows, klines, now_ms)
                result[f"{coin} {tf}"] = {"rows": len(rows), **r}
                if progress:
                    progress(
                        f"{coin} {tf:3s}: {len(rows):6d} nến | lệch {len(r['mismatch']):4d} | "
                        f"chưa đóng {len(r['unclosed'])} | Binance không có "
                        f"{len(r['not_on_binance'])}"
                    )
                await asyncio.sleep(0.2)
    return result


def summarize(result: dict) -> dict[str, int]:
    return {
        k: sum(len(r[k]) for r in result.values())
        for k in ("mismatch", "unclosed", "not_on_binance")
    }
