"""
scripts/manual/reconcile_ohlcv.py

Đối chiếu bảng ohlcv với Binance (klines public, chỉ đọc). Exit 1 nếu lệch.

Vì sao cần: trước 2026-10-26, sync ghi cả nến ĐANG CHẠY rồi ON CONFLICT DO
NOTHING đóng băng nó (sửa ở drop_unclosed_klines). Quét ngày 2026-10-26: mỗi
coin 90/4646 nến 1h, 40/1162 nến 4h, 22/194 nến 1d, ~92/18583 nến 15m lệch
Binance — đúng những giờ stack đang chạy. Nến lệch nằm cả trong cửa sổ
ablation N32 (06-06 → 08-16). Chạy `check` trước mọi backtest/ablation, cạnh
check_ohlcv_gaps.py.

    PYTHONPATH=. python scripts/manual/reconcile_ohlcv.py check
    PYTHONPATH=. python scripts/manual/reconcile_ohlcv.py repair

`repair`: nến đã đóng mà lệch → UPDATE theo Binance; nến CHƯA đóng còn trong
bảng → DELETE (sync ghi lại khi đóng). Giá trị cũ ghi ra
logs/ohlcv_repair/<thời điểm>.json trước khi sửa, để hoàn tác được.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from binance import AsyncClient
from dotenv import load_dotenv
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

load_dotenv()

from data_pipeline.binance.ohlcv_pipeline import COINS, TIMEFRAMES  # noqa: E402
from rag.config import get_db_dsn  # noqa: E402

FIELDS = ("open", "high", "low", "close", "volume")  # kline [1]..[5]
AUDIT_DIR = Path("logs/ohlcv_repair")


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


async def _scan(engine, client) -> dict:
    now_ms = int(time.time() * 1000)
    result = {}
    async with engine.connect() as conn:
        for coin in COINS:
            for tf in TIMEFRAMES:
                rows = (
                    await conn.execute(
                        text(
                            "SELECT open_time, open, high, low, close, volume FROM ohlcv "
                            "WHERE coin = :c AND timeframe = :tf ORDER BY open_time"
                        ),
                        {"c": coin, "tf": tf},
                    )
                ).all()
                if not rows:
                    raise RuntimeError(f"{coin} {tf}: bảng ohlcv rỗng")
                klines = await client.get_historical_klines(
                    symbol=coin,
                    interval=tf,
                    start_str=_ms(rows[0][0]),
                    end_str=_ms(rows[-1][0]),
                )
                r = compare(rows, klines, now_ms)
                result[f"{coin} {tf}"] = {"rows": len(rows), **r}
                print(
                    f"{coin} {tf:3s}: {len(rows):6d} nến | lệch {len(r['mismatch']):4d} | "
                    f"chưa đóng {len(r['unclosed'])} | Binance không có "
                    f"{len(r['not_on_binance'])}",
                    flush=True,
                )
                await asyncio.sleep(0.2)
    return result


async def _repair(engine, result: dict) -> None:
    AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    audit = AUDIT_DIR / f"{datetime.now():%Y%m%dT%H%M%S}.json"
    audit.write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str))
    print(f"Giá trị cũ đã lưu: {audit}")
    upd = text(
        "UPDATE ohlcv SET open = :open, high = :high, low = :low, close = :close, "
        "volume = :volume WHERE coin = :c AND timeframe = :tf AND open_time = :t"
    )
    dele = text(
        "DELETE FROM ohlcv WHERE coin = :c AND timeframe = :tf AND open_time = :t"
    )
    async with engine.begin() as conn:  # một transaction: sửa hết hoặc không gì
        for key, r in result.items():
            coin, tf = key.split()
            for m in r["mismatch"]:
                res = await conn.execute(
                    upd,
                    {
                        **m["new"],
                        "c": coin,
                        "tf": tf,
                        "t": datetime.fromisoformat(m["open_time"]),
                    },
                )
                if res.rowcount != 1:
                    raise RuntimeError(
                        f"{key} {m['open_time']}: UPDATE {res.rowcount} dòng"
                    )
            for u in r["unclosed"]:
                await conn.execute(
                    dele,
                    {"c": coin, "tf": tf, "t": datetime.fromisoformat(u["open_time"])},
                )


async def main(cmd: str) -> int:
    engine = create_async_engine(
        get_db_dsn().replace("postgresql://", "postgresql+asyncpg://", 1)
    )
    client = await AsyncClient.create()  # klines public: không cần khóa
    try:
        result = await _scan(engine, client)
        bad = {k: r for k, r in result.items() if r["mismatch"] or r["unclosed"]}
        missing = sum(len(r["not_on_binance"]) for r in result.values())
        n_mis = sum(len(r["mismatch"]) for r in result.values())
        n_unc = sum(len(r["unclosed"]) for r in result.values())
        print(f"\nTổng: lệch {n_mis}, chưa đóng {n_unc}, Binance không có {missing}")
        if cmd == "repair" and bad:
            await _repair(engine, bad)
            print(f"Đã sửa {n_mis} nến, xóa {n_unc} nến chưa đóng. Chạy lại `check`.")
            return 0
        return 1 if (n_mis or n_unc or missing) else 0
    finally:
        await client.close_connection()
        await engine.dispose()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("cmd", choices=["check", "repair"])
    sys.exit(asyncio.run(main(p.parse_args().cmd)))
