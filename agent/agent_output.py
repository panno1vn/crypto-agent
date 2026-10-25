"""
agent/agent_output.py

N34 — AgentOutput: bản ghi advisory có cấu trúc, validate bằng Pydantic.

Khác gợi ý roadmap (LLM sinh JSON theo schema): mọi trường số liệu lấy từ
FinalSignal/TradeSetup do code tính; LLM chỉ đóng góp `message` (đã qua
guardrail). Để LLM sinh JSON thì nó có thể chép sai SL/hướng NGAY TRONG dữ
liệu có cấu trúc — đúng lớp lỗi im lặng repo này tránh.

Bất biến được validate (thiếu/sai là raise, không sửa hộ):
  - should_trade ⇔ có trade; direction "neutral" ⇒ không giao dịch
  - long: SL < entry < TP; short: TP < entry < SL; mọi giá > 0
  - 0 ≤ confidence ≤ CONFIDENCE_CAP
  - message kết thúc đúng 1 câu DISCLAIMER; status khác "ok" ⇒ message dự phòng
  - status "ok" ⇒ không có từ cấm, không nói ngược tín hiệu
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent.advisory import FALLBACK_MESSAGE, ExplanationResult, ExplanationStatus
from agent.guardrails import (
    DISCLAIMER,
    find_forbidden,
    signal_consistency_violations,
    strip_disclaimer,
    with_disclaimer,
)
from agent.risk_manager import TradeSetup
from agent.signal_aggregator import CONFIDENCE_CAP, FinalSignal

SCHEMA_VERSION = "1"


class TradeOut(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    entry_price: float = Field(gt=0)
    stop_loss: float = Field(gt=0)
    take_profit: float = Field(gt=0)
    rr_ratio: float = Field(gt=0)
    risk_level: Literal["low", "medium", "high"]


class AgentOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal["1"] = SCHEMA_VERSION
    coin: str = Field(min_length=1)
    as_of: datetime  # naive UTC (quy ước repo)
    direction: Literal["long", "short", "neutral"]
    confidence: float = Field(ge=0.0, le=CONFIDENCE_CAP)
    should_trade: bool
    trade: Optional[TradeOut]
    message: str
    explanation_status: ExplanationStatus
    model: str = Field(min_length=1)
    prompt_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    strategy_version: str = Field(min_length=1)

    @model_validator(mode="after")
    def _invariants(self) -> "AgentOutput":
        if self.as_of.tzinfo is not None:
            raise ValueError("as_of phải là naive UTC")
        if self.should_trade != (self.trade is not None):
            raise ValueError("should_trade phải đi kèm trade và ngược lại")
        if self.direction == "neutral" and self.should_trade:
            raise ValueError("direction neutral không thể should_trade")
        if self.trade is not None:
            t = self.trade
            if (
                self.direction == "long"
                and not t.stop_loss < t.entry_price < t.take_profit
            ):
                raise ValueError("long cần SL < entry < TP")
            if (
                self.direction == "short"
                and not t.take_profit < t.entry_price < t.stop_loss
            ):
                raise ValueError("short cần TP < entry < SL")
        if (
            not self.message.endswith(DISCLAIMER)
            or self.message.count("lời khuyên đầu tư") != 1
        ):
            raise ValueError("message phải kết thúc đúng 1 câu disclaimer chuẩn")
        body = strip_disclaimer(self.message)
        if self.explanation_status == "ok":
            if not body or find_forbidden(body):
                raise ValueError("status ok nhưng message rỗng hoặc có từ cấm")
            bad = signal_consistency_violations(body, self.should_trade, self.direction)
            if bad:
                raise ValueError(f"message nói ngược tín hiệu: {bad}")
        elif body != FALLBACK_MESSAGE:
            raise ValueError("status khác ok phải dùng message dự phòng")
        return self


def build_agent_output(
    signal: FinalSignal,
    setup: Optional[TradeSetup],
    as_of: datetime,
    explanation: ExplanationResult,
    prompt_sha256: str,
    strategy_version: str,
) -> AgentOutput:
    trade = None
    if setup is not None:
        trade = TradeOut(
            entry_price=setup.entry_price,
            stop_loss=setup.stop_loss,
            take_profit=setup.take_profit,
            rr_ratio=setup.rr_ratio,
            risk_level=setup.risk_level.value,
        )
    body = explanation.body if explanation.status == "ok" else FALLBACK_MESSAGE
    return AgentOutput(
        coin=signal.coin,
        as_of=as_of,
        direction=signal.direction,
        confidence=signal.confidence,
        should_trade=signal.should_trade,
        trade=trade,
        message=with_disclaimer(body),
        explanation_status=explanation.status,
        model=explanation.model,
        prompt_sha256=prompt_sha256,
        strategy_version=strategy_version,
    )
