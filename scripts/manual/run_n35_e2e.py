"""
scripts/manual/run_n35_e2e.py

Ngày 35 — Review tuần 5, mục end-to-end: chạy agent/advisory_pipeline.build_advisory
cho 5 coin trên dữ liệu THẬT tại thời điểm chạy (hoặc --as-of), in AgentOutput
JSON + thời gian từng coin. Đây là đúng việc advisory DAG (tuần 6) sẽ làm mỗi giờ.

    LLM_PROVIDER=ollama LLM_MODEL=qwen2.5:3b OLLAMA_BASE_URL=http://localhost:11434 \\
    PYTHONPATH=. python scripts/manual/run_n35_e2e.py [--as-of 2026-10-20T12:00]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from agent.advisory_pipeline import build_advisory  # noqa: E402
from agent.llm_config import get_llm_client  # noqa: E402
from rag.config import get_db_dsn  # noqa: E402
from rag.retriever import warm_up  # noqa: E402

COINS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"]
ACCOUNT_BALANCE = 1000.0  # số dư THAM CHIẾU để minh họa khối lượng
STRATEGY_VERSION = "v1.0-dev"
OUT_DIR = Path("logs/n35")


async def main(as_of: datetime | None) -> None:
    t_start = time.perf_counter()
    warm_up()
    client = get_llm_client()
    client.health_check()
    t_ready = time.perf_counter()
    engine = create_async_engine(
        get_db_dsn().replace("postgresql://", "postgresql+asyncpg://", 1)
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    results = []
    try:
        for coin in COINS:
            t0 = time.perf_counter()
            async with factory() as session:
                out, news_ids = await build_advisory(
                    session,
                    coin,
                    client,
                    account_balance=ACCOUNT_BALANCE,
                    strategy_version=STRATEGY_VERSION,
                    as_of=as_of,
                )
            dt = time.perf_counter() - t0
            results.append(
                {
                    "seconds": dt,
                    "news_ids": news_ids,
                    "output": out.model_dump(mode="json"),
                }
            )
            trade = out.trade.model_dump() if out.trade else None
            print(
                f"\n=== {coin} ({dt:.1f}s) {out.direction} conf={out.confidence:.3f} "
                f"trade={out.should_trade} expl={out.explanation_status} tin={len(news_ids)}"
            )
            if trade:
                print(
                    "   trade:",
                    {
                        k: (round(v, 6) if isinstance(v, float) else v)
                        for k, v in trade.items()
                    },
                )
            print("   " + out.message.replace("\n", "\n   "))
    finally:
        await engine.dispose()
    total = time.perf_counter() - t_start
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = (as_of or datetime.now()).strftime("%Y%m%dT%H%M")
    path = OUT_DIR / f"e2e_{stamp}.json"
    path.write_text(
        json.dumps(
            {
                "as_of": None if as_of is None else as_of.isoformat(),
                "warmup_s": t_ready - t_start,
                "total_s": total,
                "results": results,
            },
            ensure_ascii=False,
            indent=1,
        )
    )
    print(
        f"\nKhởi động (embedder+reranker+LLM) {t_ready - t_start:.1f}s | 5 coin "
        f"{total - (t_ready - t_start):.1f}s | tổng {total:.1f}s | lưu {path}"
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument(
        "--as-of", type=datetime.fromisoformat, default=None, help="naive UTC"
    )
    asyncio.run(main(p.parse_args().as_of))
