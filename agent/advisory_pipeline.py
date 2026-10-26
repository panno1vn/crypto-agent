"""
agent/advisory_pipeline.py

Chuỗi advisory đầy đủ cho 1 coin (N35 end-to-end; lõi của advisory DAG tuần 6,
kiến trúc Pan duyệt 2026-10-25):

  giá close 1h → analyze_confluence → correlate_news_with_technical
  → aggregate_signal → calculate_sl_tp (nếu should_trade)
  → search_telegram_news (top 5, 24 giờ) → explain_signal (LLM + guardrail)
  → build_agent_output (Pydantic)

Số liệu không phụ thuộc LLM: LLM lỗi → AgentOutput vẫn có tín hiệu, message dự
phòng (agent/advisory.py). Lỗi ở phần tín hiệu (thiếu nến, SL/TP không tính
được) thì RAISE — task DAG phải đỏ để báo, không lặng lẽ bỏ coin.

`as_of=None` = bây giờ (naive UTC). Truyền mốc quá khứ để chạy lại có tái lập
(cùng cơ chế as_of của retriever/news confirmation).
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import text

from agent.advisory import explain_signal
from agent.advisory_prompt import ADVISORY_SYSTEM_PROMPT, CONTEXT_VERSION
from agent.agent_output import AgentOutput, build_agent_output
from agent.risk_manager import RiskLevel, calculate_sl_tp
from agent.signal_aggregator import SignalWeights, aggregate_signal, load_signal_weights
from data_pipeline.logger import get_logger
from data_pipeline.models import TIMEFRAME_DURATION
from data_pipeline.symbols import to_base_symbol
from rag.news_confirmation import correlate_news_with_technical
from rag.retriever import search_telegram_news
from technical_analysis.confluence import analyze_confluence

logger = get_logger(__name__)

# Phiên bản prompt ghi vào AgentOutput/signal_log = system prompt (Pan duyệt) +
# phiên bản khuôn ngữ cảnh: đổi một trong hai là đổi hash, kết quả tách được.
PROMPT_SHA256 = hashlib.sha256(
    f"{ADVISORY_SYSTEM_PROMPT}\n[context_v{CONTEXT_VERSION}]".encode()
).hexdigest()
NEWS_HOURS = 24
NEWS_TOP_K = 5
# Nến 1h mở cách as_of ≤ 3 h ⇔ đã đóng cách ≤ 2 h (DAG OHLCV chạy mỗi giờ + trễ).
# Cũ hơn = pipeline giá đang dừng (stack tắt 2026-10-18 → 10-24 từng xảy ra) →
# raise, không tư vấn trên giá cũ.
MAX_CANDLE_AGE = timedelta(hours=3)


class AdvisoryDataError(RuntimeError):
    """Thiếu dữ liệu để tính tín hiệu (vd không có nến 1h)."""


def _utc_naive_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def latest_close(session, coin: str, as_of: datetime) -> float:
    """Close của nến 1h ĐÃ ĐÓNG gần nhất tại as_of (open_time + 1h <= as_of)."""
    row = (
        await session.execute(
            text(
                "SELECT close, open_time FROM ohlcv WHERE coin = :c AND timeframe = '1h' "
                "AND open_time <= :t ORDER BY open_time DESC LIMIT 1"
            ),
            {"c": coin, "t": as_of - TIMEFRAME_DURATION["1h"]},
        )
    ).first()
    if row is None:
        raise AdvisoryDataError(f"Không có nến 1h của {coin} tại/trước {as_of}")
    close, open_time = float(row[0]), row[1]
    if as_of - open_time > MAX_CANDLE_AGE:
        raise AdvisoryDataError(
            f"Nến 1h mới nhất của {coin} quá cũ: mở {open_time}, as_of {as_of} "
            f"(> {MAX_CANDLE_AGE}) — pipeline OHLCV đang dừng?"
        )
    return close


async def build_advisory(
    session,
    coin: str,
    client: Any,
    *,
    account_balance: float,
    strategy_version: str,
    as_of: Optional[datetime] = None,
    weights: Optional[SignalWeights] = None,
    risk_level: RiskLevel = RiskLevel.MEDIUM,
) -> tuple[AgentOutput, list[str]]:
    """
    Trả (AgentOutput, danh sách id tin đã đưa vào ngữ cảnh "kênh:msg_id").
    account_balance: số dư THAM CHIẾU để tính khối lượng minh họa — advisory
    không giữ tiền ai; bắt buộc truyền để không có số mặc định ngầm.
    """
    t = as_of if as_of is not None else _utc_naive_now()
    if t.tzinfo is not None:
        raise ValueError("as_of phải là naive UTC")
    weights = weights if weights is not None else load_signal_weights()

    close = await latest_close(session, coin, t)
    # as_of=t cả khi chạy live: nếu bảng lỡ có nến chưa đóng, live vẫn không
    # dùng nó → live và chạy lại cùng mốc thấy đúng một tập nến.
    ta = await analyze_confluence(session, coin, current_price=close, as_of=t)
    news_conf = await correlate_news_with_technical(session, coin, ta, as_of=as_of)
    final = aggregate_signal(ta, news_conf, weights=weights)

    setup = None
    if final.should_trade:
        setup = calculate_sl_tp(
            entry_price=close,
            direction=final.direction,
            atr=ta.atr_1h,
            risk_level=risk_level,
            support_levels=ta.key_sr_levels.get("support", []),
            resistance_levels=ta.key_sr_levels.get("resistance", []),
            account_balance=account_balance,
        )

    short = to_base_symbol(coin)
    news = search_telegram_news(
        query=f"Tin tức về {short}",
        coin=short,
        hours_ago=NEWS_HOURS,
        top_k=NEWS_TOP_K,
        require_coin_mentioned=True,
        as_of_ts=None
        if as_of is None
        else as_of.replace(tzinfo=timezone.utc).timestamp(),
    )
    expl = explain_signal(client, final, setup, news)
    out = build_agent_output(
        final,
        setup,
        t,
        expl,
        prompt_sha256=PROMPT_SHA256,
        strategy_version=strategy_version,
    )
    news_ids = [f"{n['metadata']['channel']}:{n['msg_id']}" for n in news]
    logger.info(
        f"[ADVISORY] {coin} @ {t}: {out.direction} conf={out.confidence:.3f} "
        f"trade={out.should_trade} expl={out.explanation_status} tin={len(news)}"
    )
    return out, news_ids
