"""
scripts/manual/build_n33_fixtures.py

Ngày 33 — Dựng 20 ca chấm cố định (5 coin × 4 kịch bản) cho việc chấm chất
lượng LLM, theo tiêu chí Pan duyệt 2026-10-25 (docs/N33_BO_PROMPT_NHAP.md).

Mỗi ca chạy ĐÚNG chuỗi thật tại 1 mốc quá khứ `t` (as_of):
  analyze_confluence(as_of=t) → correlate_news_with_technical(as_of=t)
  → aggregate_signal → calculate_sl_tp (nếu should_trade)
  → search_telegram_news(as_of_ts=t, 24 giờ, top 5) → build_advisory_user_message

Kịch bản: D = thiếu dữ liệu (sentiment_available=False hoặc 0 tin) — ưu tiên
trước; A = should_trade long; B = should_trade short; C = không giao dịch.
Mốc ứng viên: mỗi 12 giờ trong [START, END] (dữ liệu liền mạch sau backfill
nợ #14), duyệt theo thứ tự trộn seed cố định → rải đều theo ngày, chạy lại ra
cùng bộ (nếu dữ liệu không đổi).

Đầu ra logs/n33/fixtures.json (KHÔNG commit: chứa nguyên văn tin Telegram).

    PYTHONPATH=. python scripts/manual/build_n33_fixtures.py
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from agent.advisory_prompt import (  # noqa: E402
    ADVISORY_SYSTEM_PROMPT,
    build_advisory_user_message,
)
from agent.risk_manager import RiskInputError, RiskLevel, calculate_sl_tp  # noqa: E402
from agent.signal_aggregator import aggregate_signal, load_signal_weights  # noqa: E402
from data_pipeline.logger import get_logger  # noqa: E402
from data_pipeline.symbols import to_base_symbol  # noqa: E402
from rag.config import get_db_dsn  # noqa: E402
from rag.news_confirmation import correlate_news_with_technical  # noqa: E402
from rag.retriever import search_telegram_news, warm_up  # noqa: E402
from technical_analysis.confluence import analyze_confluence  # noqa: E402

logger = get_logger(__name__)

COINS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"]
SCENARIOS = ("A", "B", "C", "D")
START = datetime(2026, 9, 1)
END = datetime(2026, 10, 20)
# Chỉ dùng cho (coin, kịch bản) còn thiếu sau cửa sổ chính — lần chạy đầu
# 2026-10-25 BTC không có kịch bản B (short giao dịch) trong 1/9 → 20/10 (BTC
# tăng mạnh). Telegram liền mạch từ 06-22 (backfill nợ #14).
FALLBACK_START = datetime(2026, 7, 1)
FALLBACK_END = datetime(2026, 8, 31)
STEP = timedelta(hours=12)
SEED = 33
NEWS_HOURS = 24
ACCOUNT_BALANCE = 1000.0
OUT = Path("logs/n33/fixtures.json")


def _epoch(t: datetime) -> float:
    return t.replace(tzinfo=timezone.utc).timestamp()  # naive UTC → epoch


def _scenario(final, news: list) -> str:
    if not final.sentiment_available or not news:
        return "D"
    if final.should_trade:
        return "A" if final.direction == "long" else "B"
    return "C"


async def _close_at(session, coin: str, t: datetime) -> float | None:
    row = (
        await session.execute(
            text(
                "SELECT close FROM ohlcv WHERE coin = :c AND timeframe = '1h' "
                "AND open_time <= :t ORDER BY open_time DESC LIMIT 1"
            ),
            {"c": coin, "t": t},
        )
    ).first()
    return None if row is None else float(row[0])


async def main() -> None:
    warm_up()
    weights = load_signal_weights()
    engine = create_async_engine(
        get_db_dsn().replace("postgresql://", "postgresql+asyncpg://", 1)
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)

    def _grid(a: datetime, b: datetime) -> list[datetime]:
        out, t = [], a
        while t <= b:
            out.append(t)
            t += STEP
        return out

    times = _grid(START, END)
    fallback = _grid(FALLBACK_START, FALLBACK_END)
    fixtures, tried = [], 0
    try:
        for coin in COINS:
            short = to_base_symbol(coin)
            order = times[:]
            random.Random(f"{SEED}-{coin}").shuffle(order)
            fb = fallback[:]
            random.Random(f"{SEED}-{coin}-fb").shuffle(fb)
            order += fb  # cửa sổ chính trước → 19 ca lần đầu giữ nguyên
            found: dict[str, dict] = {}
            for t in order:
                if len(found) == len(SCENARIOS):
                    break
                tried += 1
                async with factory() as session:
                    close = await _close_at(session, coin, t)
                    if close is None:
                        continue
                    ta = await analyze_confluence(
                        session, coin, current_price=close, as_of=t
                    )
                    news_conf = await correlate_news_with_technical(
                        session, coin, ta, as_of=t
                    )
                final = aggregate_signal(ta, news_conf, weights=weights)
                news = search_telegram_news(
                    query=f"Tin tức về {short}",
                    coin=short,
                    hours_ago=NEWS_HOURS,
                    top_k=5,
                    require_coin_mentioned=True,
                    as_of_ts=_epoch(t),
                )
                sc = _scenario(final, news)
                if sc in found:
                    continue
                setup = None
                if final.should_trade:
                    try:
                        setup = calculate_sl_tp(
                            entry_price=close,
                            direction=final.direction,
                            atr=ta.atr_1h,
                            risk_level=RiskLevel.MEDIUM,
                            support_levels=ta.key_sr_levels.get("support", []),
                            resistance_levels=ta.key_sr_levels.get("resistance", []),
                            account_balance=ACCOUNT_BALANCE,
                        )
                    except RiskInputError as e:
                        logger.warning(f"[N33_FIX] {coin} {t} bỏ: {e}")
                        continue
                user = build_advisory_user_message(final, setup, news, ref_price=close)
                found[sc] = {
                    "id": f"{short}-{sc}",
                    "coin": coin,
                    "scenario": sc,
                    "as_of": t.isoformat(),
                    "final_signal": asdict(final),
                    "trade_setup": None if setup is None else asdict(setup),
                    "news_ids": [
                        f"{n['metadata']['channel']}:{n['msg_id']}" for n in news
                    ],
                    "user_message": user,
                }
                logger.info(f"[N33_FIX] {coin} {sc} @ {t} ({len(news)} tin)")
            missing = [s for s in SCENARIOS if s not in found]
            if missing:
                logger.warning(f"[N33_FIX] {coin}: không tìm được kịch bản {missing}")
            fixtures.extend(found[s] for s in SCENARIOS if s in found)
    finally:
        await engine.dispose()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "system_prompt_sha256": hashlib.sha256(
            ADVISORY_SYSTEM_PROMPT.encode()
        ).hexdigest(),
        "weights": asdict(weights),
        "window": [START.isoformat(), END.isoformat()],
        "fixtures": fixtures,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=str))
    by = {s: sum(f["scenario"] == s for f in fixtures) for s in SCENARIOS}
    print(f"Đã lưu {OUT}: {len(fixtures)} ca, theo kịch bản {by}, thử {tried} mốc")


if __name__ == "__main__":
    asyncio.run(main())
