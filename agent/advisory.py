"""
agent/advisory.py

N34 — Sinh phần GIẢI THÍCH cho một tín hiệu, qua guardrail bằng code.

Nguyên tắc (kiến trúc Pan duyệt 2026-10-25, docs/GHI_CHU_NGAY33.md §4):
  - Số liệu (hướng, confidence, entry/SL/TP) KHÔNG đến từ LLM — lấy từ
    FinalSignal/TradeSetup (agent/agent_output.py).
  - LLM lỗi không làm mất tín hiệu: trả status "llm_error", người gọi vẫn ghi
    signal_log và đăng thông báo dự phòng + cảnh báo cho Pan.
  - Vi phạm guardrail (từ cấm) → sinh lại với SEED KHÁC; hết lượt →
    "guardrail_blocked", không đăng giải thích.

Chỉ bắt lỗi hạ tầng đã biết (mạng, tràn context, nội dung rỗng, JSON hỏng);
lỗi lập trình (TypeError, AttributeError…) vẫn ném ra.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Optional

import requests

from agent.advisory_prompt import ADVISORY_SYSTEM_PROMPT, build_advisory_user_message
from agent.guardrails import apply_guardrails
from agent.llm_config import ContextOverflowError
from agent.risk_manager import TradeSetup
from agent.signal_aggregator import FinalSignal
from data_pipeline.logger import get_logger

logger = get_logger(__name__)

FALLBACK_MESSAGE = "Phần giải thích tạm thời không khả dụng; tín hiệu vẫn được ghi nhận như bình thường."
BLOCKED_LOG_CHARS = 400  # đủ cho 2-4 câu giải thích của 3b
ExplanationStatus = Literal["ok", "llm_error", "guardrail_blocked"]
_INFRA_ERRORS = (
    requests.RequestException,
    ContextOverflowError,
    RuntimeError,
    ValueError,
    KeyError,
)


@dataclass(frozen=True)
class ExplanationResult:
    status: ExplanationStatus
    body: Optional[str]  # đã bỏ disclaimer LLM tự viết; None khi không đăng
    model: str
    attempts: int
    violations: list[str] = field(default_factory=list)
    error: Optional[str] = None


def explain_signal(
    client: Any,
    signal: FinalSignal,
    setup: Optional[TradeSetup],
    news: list[dict[str, Any]],
    *,
    ref_price: float,
    max_attempts: int = 2,
) -> ExplanationResult:
    """
    Ghép ngữ cảnh từ tín hiệu + tin rồi sinh giải thích (đường chạy thật).
    ref_price: giá hiện tại (close nến vừa đóng): che số dạng giá trong tin
    (ngữ cảnh v5) VÀ để guardrail chặn văn bản nhắc giá. Bắt buộc, > 0.
    (Chạy lại thí nghiệm cũ thiếu giá thì dùng explain_message.)
    """
    user = build_advisory_user_message(signal, setup, news, ref_price=ref_price)
    return explain_message(
        client,
        signal.coin,
        user,
        should_trade=signal.should_trade,
        direction=signal.direction,
        ref_price=ref_price,
        max_attempts=max_attempts,
    )


def explain_message(
    client: Any,
    coin: str,
    user: str,
    *,
    should_trade: bool,
    direction: str,
    ref_price: Optional[float],
    max_attempts: int = 2,
) -> ExplanationResult:
    """
    Lõi: sinh giải thích từ message ĐÃ GHÉP. Tách riêng để chạy lại đúng 20 ca
    chấm N33 (logs/n33/fixtures.json lưu message do build_advisory_user_message
    ghép) mà không cần Chroma. should_trade/direction bắt buộc: guardrail kiểm
    văn bản không nói ngược tín hiệu (e2e N35: 4/4 "không có tín hiệu giao dịch").
    """
    if max_attempts < 1:
        raise ValueError(f"max_attempts phải >= 1: {max_attempts}")
    model = client.cfg.model
    violations: list[str] = []
    for attempt in range(1, max_attempts + 1):
        try:
            res = client.chat(
                ADVISORY_SYSTEM_PROMPT, user, seed=client.cfg.seed + attempt - 1
            )
        except _INFRA_ERRORS as e:
            logger.error(
                f"[ADVISORY] {coin}: LLM {model} lỗi lần {attempt} — đăng tín hiệu "
                f"không kèm giải thích",
                exc_info=True,
            )
            return ExplanationResult(
                "llm_error", None, model, attempt, error=f"{type(e).__name__}: {e}"
            )
        g = apply_guardrails(
            res.text,
            should_trade=should_trade,
            direction=direction,
            ref_price=ref_price,
        )
        if g.ok:
            return ExplanationResult("ok", g.text, model, attempt)
        violations = g.violations or ["rỗng sau khi bỏ disclaimer"]
        # Ghi kèm văn bản bị chặn (cắt ngắn): văn bản không lưu ở DB, thiếu nó
        # thì muốn biết chặn đúng hay nhầm phải chạy lại LLM với đúng seed (vụ
        # SOL 2026-10-27 — chặn ĐÚNG, mất 1 lượt tái hiện mới biết).
        snippet = " ".join(res.text.split())[:BLOCKED_LOG_CHARS]
        logger.warning(
            f"[ADVISORY] {coin}: lần {attempt} vi phạm guardrail {violations} — "
            f"văn bản: {snippet!r}"
        )
    return ExplanationResult(
        "guardrail_blocked", None, model, max_attempts, violations=violations
    )
