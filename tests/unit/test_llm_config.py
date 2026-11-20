"""
tests/unit/test_llm_config.py

agent/llm_config.py + agent/advisory_prompt.py, không cần Ollama.
Phần gọi server thật: tests/integration/test_llm_ollama.py.
"""

import json

import pytest

from agent.advisory_prompt import (
    ADVISORY_SYSTEM_PROMPT,
    NEWS_CHAR_CAP,
    build_advisory_user_message,
)
from agent.llm_config import (
    ContextOverflowError,
    LLMConfig,
    LLMConfigError,
    check_context,
    load_llm_config,
)
from agent.risk_manager import RiskLevel, calculate_sl_tp
from agent.signal_aggregator import FinalSignal, SignalWeights

ENV = ("LLM_PROVIDER", "LLM_MODEL", "OLLAMA_BASE_URL")


@pytest.fixture
def clean_env(monkeypatch):
    for name in ENV:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


# ---------------------------------------------------------------------------
# load_llm_config: env bắt buộc, không default
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("missing", ENV)
def test_thieu_env_bat_buoc_thi_raise(clean_env, missing):
    values = {
        "LLM_PROVIDER": "ollama",
        "LLM_MODEL": "qwen2.5:7b",
        "OLLAMA_BASE_URL": "http://localhost:11434",
    }
    for name, value in values.items():
        if name != missing:
            clean_env.setenv(name, value)
    with pytest.raises(LLMConfigError, match=missing):
        load_llm_config()


def test_env_rong_cung_tinh_la_thieu(clean_env):
    clean_env.setenv("LLM_PROVIDER", "ollama")
    clean_env.setenv("LLM_MODEL", "  ")
    clean_env.setenv("OLLAMA_BASE_URL", "http://localhost:11434")
    with pytest.raises(LLMConfigError, match="LLM_MODEL"):
        load_llm_config()


def test_bedrock_bat_buoc_aws_region_khong_can_ollama_url(clean_env):
    clean_env.delenv("AWS_REGION", raising=False)
    clean_env.setenv("LLM_PROVIDER", "bedrock")
    clean_env.setenv("LLM_MODEL", "apac.amazon.nova-micro-v1:0")
    with pytest.raises(LLMConfigError, match="AWS_REGION"):
        load_llm_config()
    clean_env.setenv("AWS_REGION", "ap-southeast-1")
    cfg = load_llm_config()
    assert (cfg.provider, cfg.model, cfg.region, cfg.base_url) == (
        "bedrock",
        "apac.amazon.nova-micro-v1:0",
        "ap-southeast-1",
        "",
    )


def test_provider_la_raise(clean_env):
    clean_env.setenv("LLM_PROVIDER", "openai")
    with pytest.raises(LLMConfigError, match="không hỗ trợ"):
        load_llm_config()


def test_cau_hinh_hop_le(clean_env):
    clean_env.setenv("LLM_PROVIDER", "Ollama")
    clean_env.setenv("LLM_MODEL", "qwen2.5:7b")
    clean_env.setenv("OLLAMA_BASE_URL", "http://localhost:11434/")
    cfg = load_llm_config()
    assert (cfg.provider, cfg.model, cfg.base_url) == (
        "ollama",
        "qwen2.5:7b",
        "http://localhost:11434",
    )
    assert cfg.keep_alive == "1h"  # mặc định Ollama 5 phút → nạp lại mỗi giờ


# ---------------------------------------------------------------------------
# check_context: Ollama cắt prompt vượt num_ctx mà không báo
# ---------------------------------------------------------------------------
CFG = LLMConfig(
    provider="ollama", model="m", base_url="http://x", num_ctx=4096, num_predict=300
)


def test_prompt_n33_khong_tran():
    check_context(1398, CFG)  # prompt thật đo ở N33


def test_prompt_cham_nguong_thi_raise():
    with pytest.raises(ContextOverflowError):
        check_context(4096 - 300, CFG)


# ---------------------------------------------------------------------------
# build_advisory_user_message
# ---------------------------------------------------------------------------
# Ngữ cảnh v5: ref_price bắt buộc (che giá trong tin). BTC ~80.863 như _setup().
REF_BTC = 80863.0


def _msg(*args, ref_price: float = REF_BTC) -> str:
    return build_advisory_user_message(*args, ref_price=ref_price)


def _signal(should_trade: bool, sentiment_available: bool = True) -> FinalSignal:
    return FinalSignal(
        coin="BTCUSDT",
        direction="long" if should_trade else "neutral",
        confidence=0.72 if should_trade else 0.3,
        should_trade=should_trade,
        technical_score=0.81,
        sentiment_score=0.18 if sentiment_available else None,
        news_score=None,
        sentiment_available=sentiment_available,
        news_status="neutral",
        weights_used=SignalWeights(technical=0.85, sentiment=0.15, news=0.0),
        reasoning="test",
    )


def _setup():
    return calculate_sl_tp(
        entry_price=80863.0,
        direction="long",
        atr=900.0,
        risk_level=RiskLevel.MEDIUM,
        support_levels=[79000.0],
        resistance_levels=[86000.0],
        account_balance=1000.0,
    )


def test_tin_dai_bi_cat():
    news = [{"document": "x" * 5000}]
    msg = _msg(_signal(True), _setup(), news)
    line = next(ln for ln in msg.splitlines() if ln.startswith("[1] "))
    assert len(line) <= len("[1] ") + NEWS_CHAR_CAP + 2


def test_khong_co_tin_thi_noi_ro():
    msg = _msg(_signal(True, sentiment_available=False), _setup(), [])
    assert "không có tin" in msg
    assert '"sentiment_available": false' in msg


def test_khong_giao_dich_thi_khong_co_thiet_lap_lenh():
    msg = _msg(_signal(False), None, [{"document": "tin"}])
    assert "Thiết lập lệnh" not in msg
    assert '"should_trade": false' in msg


def test_du_lieu_mau_thuan_thi_raise():
    with pytest.raises(ValueError):
        _msg(_signal(False), _setup(), [])
    with pytest.raises(ValueError):
        _msg(_signal(True), None, [])


def test_system_prompt_co_guardrail():
    for phrase in (
        "Đây không phải lời khuyên đầu tư.",
        "KHÔNG phải xác suất",
        "đòn bẩy",
    ):
        assert phrase in ADVISORY_SYSTEM_PROMPT


def test_ngu_canh_v3_khong_chua_gia():
    # 2026-10-26: 3b chép sai vai trò cả 3 mức giá BNB khi ngữ cảnh có giá; bỏ
    # hẳn giá khỏi ngữ cảnh. Dùng chính detector của guardrail để kiểm.
    from agent.guardrails import price_mentions

    setup = calculate_sl_tp(
        entry_price=63085.82,
        direction="long",
        atr=86.7327,
        risk_level=RiskLevel.MEDIUM,
        support_levels=[62870.34416666666],
        resistance_levels=[64102.00416666667],
        account_balance=1000.0,
    )
    msg = _msg(_signal(True), setup, [])
    setup_line = next(ln for ln in msg.splitlines() if ln.startswith("Thiết lập lệnh"))
    assert json.loads(setup_line.split(": ", 1)[1]) == {
        "direction": "long",
        "risk_level": "medium",
        "rr_ratio": 2.0,
    }
    assert price_mentions(msg, setup.entry_price) == []


# Ngữ cảnh v2 (2026-10-25): 3b phủ nhận tín hiệu ở 5/20 ca N33 + 4/4 e2e khi
# sentiment_available=false → ghi KẾT LUẬN bằng tiếng Việt ngay đầu ngữ cảnh.
def test_ngu_canh_v2_ghi_ket_luan_co_giao_dich():
    msg = _msg(_signal(True, sentiment_available=False), _setup(), [])
    lines = msg.splitlines()
    assert lines[1].startswith("Kết luận của hệ thống: CÓ tín hiệu MUA (long)")
    assert "không phải lý do" in msg.lower()  # thiếu sentiment ≠ không có tín hiệu


def test_ngu_canh_v2_ghi_ket_luan_khong_giao_dich():
    msg = _msg(_signal(False), None, [])
    assert msg.splitlines()[1].startswith(
        "Kết luận của hệ thống: KHÔNG có tín hiệu giao dịch"
    )


def test_ngu_canh_v4_diem_so_thanh_nhan_chu():
    # 2026-10-26: 3b viết "Độ tin cậy 55.6%" (= sentiment_score) — ngữ cảnh không
    # còn điểm số dạng số. Toàn bộ dòng "Tín hiệu" không có chữ số nào.
    msg = _msg(_signal(True), _setup(), [])
    line = next(ln for ln in msg.splitlines() if ln.startswith("Tín hiệu: "))
    d = json.loads(line.split(": ", 1)[1])
    assert d["confidence"] in ("cao", "trung bình", "thấp")
    assert d["technical_score"] in ("mạnh", "vừa", "yếu")
    assert not any(ch.isdigit() for ch in line)


# ---------------------------------------------------------------------------
# Ngữ cảnh v5 (2026-11-19): che giá trong tin
# ---------------------------------------------------------------------------
# Câu thật Nova Lite viết từ tin (logs/bedrock/quality_bedrock.json, ngữ cảnh v4):
# "SOL đã tăng vượt $120", "BNB đang trên mức $770" — số có trong tin RAG.
SOL_NEWS = "Solana tăng vượt $120, ETF SOL hút 45 triệu USD trong 24 giờ, RSI 61%."


def test_ngu_canh_v5_che_gia_trong_tin():
    from agent.guardrails import PRICE_PLACEHOLDER, price_mentions

    msg = _msg(_signal(False), None, [{"document": SOL_NEWS}], ref_price=121.28)
    line = next(ln for ln in msg.splitlines() if ln.startswith("[1] "))
    assert "$" + PRICE_PLACEHOLDER in line and "120" not in line
    # Số không phải giá giữ nguyên (ngoài ±20 %, đứng trước %, năm)
    assert "45 triệu" in line and "61%" in line and "24 giờ" in line
    # Bất biến: ngữ cảnh đã che không còn số nào guardrail coi là giá
    assert price_mentions(msg, 121.28) == []


@pytest.mark.parametrize("bad", [None, 0, -5.0])
def test_ngu_canh_v5_thieu_ref_price_thi_raise(bad):
    # Raise kể cả khi không có tin: thiếu giá là lỗi dữ liệu, không im lặng bỏ che
    with pytest.raises(ValueError):
        build_advisory_user_message(_signal(False), None, [], ref_price=bad)
    with pytest.raises(TypeError):
        build_advisory_user_message(_signal(False), None, [])  # quên truyền
