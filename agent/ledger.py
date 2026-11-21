"""
agent/ledger.py

Ghi / đọc sổ tín hiệu append-only (docs/MVP_DESIGN.md §3.1-3.2).

- signal_log_row: SignalRecord → dòng signal_log. Cột là bản tóm tắt để truy
  vấn (DECIMAL làm tròn); `inputs.final_signal` / `inputs.trade_setup` giữ bản
  ĐẦY ĐỦ (float gốc, cả nearest_support/resistance — từ ngữ cảnh v3 prompt
  KHÔNG còn dùng S/R, chỉ hướng/mức rủi ro/R:R; advisory_prompt._setup_block).
- record_from_row: dựng lại SignalRecord từ dòng đã ghi. Bước giải thích LUÔN
  đi từ sổ → lời giải thích khớp đúng tín hiệu đã ghi, kể cả khi retry sau sự
  cố (tính lại có thể ra tín hiệu khác vì tin đến muộn). Cột lệch JSON → raise.
- code_version: hash NỘI DUNG mã nguồn đang chạy. Local mount code trực tiếp
  vào container nên git sha lúc khởi động container có thể không còn đúng.
"""

from __future__ import annotations

import dataclasses
import hashlib
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import insert, select

from agent.advisory_pipeline import SignalRecord
from agent.agent_output import AgentOutput
from agent.risk_manager import RiskLevel, TradeSetup
from agent.signal_aggregator import FinalSignal, SignalWeights
from data_pipeline.models import Advisory, SignalLog

CODE_DIRS = ("agent", "data_pipeline", "nlp", "rag", "technical_analysis")
_ROUND_TOL = Decimal("0.00005")  # nửa đơn vị cuối của DECIMAL(6,4)


class LedgerIntegrityError(RuntimeError):
    """Dòng sổ không nhất quán (cột tóm tắt ≠ JSON, hoặc một mốc ghi dở)."""


def code_version(root: Path) -> str:
    """'src-' + 36 hex đầu của sha256(đường dẫn + nội dung mọi .py trong CODE_DIRS)."""
    h = hashlib.sha256()
    files = sorted(p for d in CODE_DIRS for p in (root / d).rglob("*.py"))
    if not files:
        raise FileNotFoundError(f"không thấy mã nguồn trong {root} ({CODE_DIRS})")
    for p in files:
        h.update(str(p.relative_to(root)).encode())
        h.update(b"\0")
        h.update(p.read_bytes())
        h.update(b"\0")
    return "src-" + h.hexdigest()[:36]


def _setup_json(setup: Optional[TradeSetup]) -> Optional[dict[str, Any]]:
    if setup is None:
        return None
    d = dataclasses.asdict(setup)
    d["risk_level"] = setup.risk_level.value
    return d


def signal_log_row(
    record: SignalRecord,
    *,
    strategy_version: str,
    strategy_hash: str,
    code_version: str,
    created_ts: float,
) -> dict[str, Any]:
    f, s = record.final, record.setup
    return {
        "as_of": record.as_of,
        "coin": record.coin,
        "strategy_version": strategy_version,
        "strategy_hash": strategy_hash,
        "code_version": code_version,
        "direction": f.direction,
        "confidence": f.confidence,
        "should_trade": f.should_trade,
        "technical_score": f.technical_score,
        "sentiment_score": f.sentiment_score,
        "news_score": f.news_score,
        "sentiment_available": f.sentiment_available,
        "news_status": f.news_status,
        "entry_price": None if s is None else s.entry_price,
        "stop_loss": None if s is None else s.stop_loss,
        "take_profit": None if s is None else s.take_profit,
        "rr_ratio": None if s is None else s.rr_ratio,
        "risk_level": None if s is None else s.risk_level.value,
        "inputs": {
            **record.inputs,
            "close": record.close,
            "final_signal": dataclasses.asdict(f),
            "trade_setup": _setup_json(s),
        },
        "created_ts": created_ts,
    }


def _close(col: Any, value: Optional[float], name: str, row_id: Any) -> None:
    if (col is None) != (value is None):
        raise LedgerIntegrityError(
            f"signal_log {row_id}: {name} cột={col} json={value}"
        )
    if col is not None and abs(Decimal(str(col)) - Decimal(str(value))) > _ROUND_TOL:
        raise LedgerIntegrityError(
            f"signal_log {row_id}: {name} cột={col} json={value}"
        )


def record_from_row(row: Any) -> SignalRecord:
    """Dựng lại SignalRecord từ dòng signal_log (ORM SignalLog hoặc Row cùng tên cột)."""
    inp = dict(row.inputs)
    fs = dict(inp.pop("final_signal"))
    ts = inp.pop("trade_setup")
    close = inp.pop("close")
    final = FinalSignal(**{**fs, "weights_used": SignalWeights(**fs["weights_used"])})
    setup = (
        None
        if ts is None
        else TradeSetup(**{**ts, "risk_level": RiskLevel(ts["risk_level"])})
    )
    if (
        final.coin != row.coin
        or final.direction != row.direction
        or final.should_trade != row.should_trade
        or final.news_status != row.news_status
        or final.sentiment_available != row.sentiment_available
        or (setup is not None) != row.should_trade
    ):
        raise LedgerIntegrityError(f"signal_log {row.id}: cột khác final_signal JSON")
    _close(row.confidence, final.confidence, "confidence", row.id)
    _close(row.technical_score, final.technical_score, "technical_score", row.id)
    _close(row.sentiment_score, final.sentiment_score, "sentiment_score", row.id)
    if setup is not None:
        for name in ("entry_price", "stop_loss", "take_profit"):
            col = Decimal(str(getattr(row, name)))
            if abs(col - Decimal(str(getattr(setup, name)))) > Decimal("0.00000001"):
                raise LedgerIntegrityError(f"signal_log {row.id}: {name} cột ≠ JSON")
    return SignalRecord(row.coin, row.as_of, close, final, setup, inp)


def advisory_row(
    signal_id: int,
    out: AgentOutput,
    news_ids: list[str],
    llm_latency_s: Optional[float],
    created_ts: float,
) -> dict[str, Any]:
    return {
        "signal_id": signal_id,
        "message": out.message,
        "explanation_status": out.explanation_status,
        "model": out.model,
        "prompt_sha256": out.prompt_sha256,
        "news_ids": news_ids,
        "llm_latency_s": llm_latency_s,
        "created_ts": created_ts,
    }


async def signals_at(session, as_of, strategy_version: str) -> list[SignalLog]:
    res = await session.execute(
        select(SignalLog)
        .where(SignalLog.as_of == as_of, SignalLog.strategy_version == strategy_version)
        .order_by(SignalLog.id)
    )
    return list(res.scalars())


async def signals_without_advisory(
    session, as_of, strategy_version: str
) -> list[SignalLog]:
    res = await session.execute(
        select(SignalLog)
        .outerjoin(Advisory, Advisory.signal_id == SignalLog.id)
        .where(
            SignalLog.as_of == as_of,
            SignalLog.strategy_version == strategy_version,
            Advisory.id.is_(None),
        )
        .order_by(SignalLog.id)
    )
    return list(res.scalars())


async def insert_signal_rows(session, rows: list[dict[str, Any]]) -> list[int]:
    """INSERT trong transaction của session; người gọi commit (tất cả hoặc không gì)."""
    ids = []
    for r in rows:
        ids.append(
            (
                await session.execute(
                    insert(SignalLog).values(**r).returning(SignalLog.id)
                )
            ).scalar_one()
        )
    return ids


async def insert_advisory_row(session, row: dict[str, Any]) -> int:
    return (
        await session.execute(insert(Advisory).values(**row).returning(Advisory.id))
    ).scalar_one()
