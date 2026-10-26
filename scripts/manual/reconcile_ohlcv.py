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
from datetime import datetime
from pathlib import Path

from binance import AsyncClient
from dotenv import load_dotenv
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

load_dotenv()

from data_pipeline.binance.ohlcv_pipeline import COINS, TIMEFRAMES  # noqa: E402
from data_pipeline.binance.reconcile import scan  # noqa: E402
from rag.config import get_db_dsn  # noqa: E402

AUDIT_DIR = Path("logs/ohlcv_repair")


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
        result = await scan(
            engine, client, COINS, TIMEFRAMES, progress=lambda m: print(m, flush=True)
        )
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
