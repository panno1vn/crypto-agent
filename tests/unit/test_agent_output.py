"""
tests/unit/test_agent_output.py

agent/agent_output.py + agent/advisory.py (N34). Số liệu lấy từ code
(FinalSignal/TradeSetup), LLM chỉ viết phần giải thích → client LLM thay bằng
stub (LLM là phụ thuộc mạng); phần gọi Ollama thật nằm ở
scripts/manual/run_n34_agent_output.py.
"""

from datetime import datetime

import pytest
from pydantic import ValidationError

from agent.advisory import FALLBACK_MESSAGE, explain_signal
from agent.agent_output import AgentOutput, build_agent_output
from agent.guardrails import DISCLAIMER
from agent.llm_config import LLMResult
from agent.risk_manager import RiskLevel, calculate_sl_tp
from agent.signal_aggregator import FinalSignal, SignalWeights

SHA = "c" * 64
AS_OF = datetime(2026, 10, 12, 12, 0)


def _signal(should_trade=True, direction="long"):
    return FinalSignal(
        coin="BTCUSDT",
        direction=direction if should_trade else "neutral",
        confidence=0.72 if should_trade else 0.3,
        should_trade=should_trade,
        technical_score=0.81,
        sentiment_score=0.18,
        news_score=None,
        sentiment_available=True,
        news_status="neutral",
        weights_used=SignalWeights(technical=0.85, sentiment=0.15, news=0.0),
        reasoning="test",
    )


def _setup(direction="long"):
    return calculate_sl_tp(
        entry_price=63085.82,
        direction=direction,
        atr=86.7327,
        risk_level=RiskLevel.MEDIUM,
        support_levels=[62870.3],
        resistance_levels=[64102.0],
        account_balance=1000.0,
    )


class StubClient:
    """Trả lần lượt các câu cho trước; ghi lại seed mỗi lần gọi."""

    def __init__(self, answers, model="stub:1b"):
        self.answers = list(answers)
        self.seeds = []
        self.cfg = type("C", (), {"model": model, "seed": 42})()

    def chat(self, system, user, seed=None):
        self.seeds.append(seed)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return LLMResult(
            text=a,
            model=self.cfg.model,
            prompt_tokens=10,
            output_tokens=5,
            latency_s=0.1,
        )


# ---------------------------------------------------------------------------
# explain_signal
# ---------------------------------------------------------------------------
def test_ok_ngay_lan_dau():
    c = StubClient(["BTC có tín hiệu mua. Đấy không phải lời khuyên đầu tư."])
    r = explain_signal(c, _signal(), _setup(), [], ref_price=63085.82)
    assert (r.status, r.body, r.attempts) == ("ok", "BTC có tín hiệu mua.", 1)


def test_vi_pham_thi_sinh_lai_voi_seed_khac():
    c = StubClient(["Giá chắc chắn tăng.", "Tín hiệu mua có độ tin cậy 0.72."])
    r = explain_signal(c, _signal(), _setup(), [], ref_price=63085.82, max_attempts=2)
    assert r.status == "ok" and r.attempts == 2
    assert (
        len(set(c.seeds)) == 2
    )  # cùng seed + temperature 0.1 → sinh lại y hệt, vô dụng


def test_vi_pham_het_luot_thi_guardrail_blocked():
    c = StubClient(["Giá chắc chắn tăng.", "Lãi đảm bảo."])
    r = explain_signal(c, _signal(), _setup(), [], ref_price=63085.82, max_attempts=2)
    assert r.status == "guardrail_blocked" and r.body is None
    assert r.violations == ["đảm bảo"]


def test_bi_chan_thi_log_kem_van_ban_cat_ngan(caplog):
    # vụ SOL 2026-10-27: log chỉ có nhãn → phải chạy lại LLM mới biết chặn đúng/nhầm
    from agent.advisory import BLOCKED_LOG_CHARS

    long_text = "Tín hiệu cho thấy nên bán\n(short).  " + "x" * 1000
    c = StubClient([long_text, "Lãi đảm bảo."])
    explain_signal(c, _signal(), _setup(), [], ref_price=63085.82, max_attempts=2)
    lines = [r.getMessage() for r in caplog.records if "vi phạm guardrail" in r.message]
    assert len(lines) == 2
    assert (
        "văn bản: 'Tín hiệu cho thấy nên bán (short). xxx" in lines[0]
    )  # gộp khoảng trắng
    assert len(lines[0].split("văn bản: ")[1]) <= BLOCKED_LOG_CHARS + 2  # + 2 dấu nháy
    assert "văn bản: 'Lãi đảm bảo.'" in lines[1]


def test_llm_loi_thi_llm_error_khong_raise():
    c = StubClient([RuntimeError("LLM trả nội dung rỗng")])
    r = explain_signal(c, _signal(), _setup(), [], ref_price=63085.82)
    assert r.status == "llm_error" and r.body is None and "rỗng" in r.error


# ---------------------------------------------------------------------------
# AgentOutput
# ---------------------------------------------------------------------------
def _build(signal=None, setup=None, answers=("Có tín hiệu mua.",)):
    signal = signal or _signal()
    if setup is None and signal.should_trade:
        setup = _setup(signal.direction)
    expl = explain_signal(
        StubClient(list(answers)), signal, setup, [], ref_price=63085.82
    )
    return build_agent_output(
        signal, setup, AS_OF, expl, prompt_sha256=SHA, strategy_version="v1.0"
    )


def test_output_ok_co_dung_mot_disclaimer_o_cuoi():
    out = _build()
    assert out.message.endswith(DISCLAIMER)
    assert out.message.count("lời khuyên đầu tư") == 1
    assert out.trade is not None and out.trade.stop_loss < out.trade.entry_price


def test_output_khong_giao_dich_thi_khong_co_trade():
    out = _build(
        signal=_signal(should_trade=False), answers=("Hiện không có tín hiệu.",)
    )
    assert out.trade is None and out.direction == "neutral"


def test_output_llm_loi_van_co_tin_hieu_va_fallback():
    out = _build(answers=(RuntimeError("timeout"),))
    assert out.explanation_status == "llm_error"
    assert out.message == f"{FALLBACK_MESSAGE}\n\n{DISCLAIMER}"
    assert out.should_trade and out.trade is not None  # tín hiệu không phụ thuộc LLM


def test_schema_tu_choi_trade_khi_khong_giao_dich():
    good = _build()
    with pytest.raises(ValidationError):
        AgentOutput(**{**good.model_dump(), "should_trade": False})


def test_schema_tu_choi_sl_sai_phia():
    good = _build()
    bad_trade = {**good.trade.model_dump(), "stop_loss": good.trade.take_profit + 1}
    with pytest.raises(ValidationError):
        AgentOutput(**{**good.model_dump(), "trade": bad_trade})


def test_schema_tu_choi_message_thieu_disclaimer():
    good = _build()
    with pytest.raises(ValidationError):
        AgentOutput(**{**good.model_dump(), "message": "Có tín hiệu mua."})


def test_schema_tu_choi_message_noi_nguoc_tin_hieu():
    good = _build()  # long, should_trade
    bad = "Hiện tại không có tín hiệu giao dịch.\n\n" + DISCLAIMER
    with pytest.raises(ValidationError):
        AgentOutput(**{**good.model_dump(), "message": bad})


def test_explain_noi_nguoc_tin_hieu_thi_sinh_lai():
    c = StubClient(
        ["Hiện tại không có tín hiệu giao dịch.", "Có tín hiệu mua cho BTC."]
    )
    r = explain_signal(c, _signal(), _setup(), [], ref_price=63085.82, max_attempts=2)
    assert r.status == "ok" and r.attempts == 2


def test_schema_tu_choi_confidence_vuot_tran():
    good = _build()
    with pytest.raises(ValidationError):
        AgentOutput(**{**good.model_dump(), "confidence": 0.9})


def test_short_tp_duoi_entry_duoi_sl():
    # Câu mẫu phải khớp chiều: "Có tín hiệu mua." cho tín hiệu bán giờ bị guardrail
    # nhất quán chặn (đúng) — dữ liệu test cũ sai.
    out = _build(signal=_signal(direction="short"), answers=("Có tín hiệu bán.",))
    t = out.trade
    assert t.take_profit < t.entry_price < t.stop_loss
