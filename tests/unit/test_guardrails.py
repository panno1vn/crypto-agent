"""
tests/unit/test_guardrails.py

agent/guardrails.py — guardrail bằng code (Pan chốt 2026-10-25): disclaimer
không giao cho LLM (5/40 câu chấm mù N33 viết sai chữ), chặn từ cấm.
Các biến thể dưới đây lấy nguyên văn từ câu trả lời thật ở N33.
"""

import pytest

from agent.guardrails import (
    DISCLAIMER,
    apply_guardrails,
    find_forbidden,
    strip_disclaimer,
    with_disclaimer,
)


@pytest.mark.parametrize(
    "text",
    [
        "BTC có tín hiệu mua. Đây không phải lời khuyên đầu tư.",
        "BTC có tín hiệu mua. Điều này không phải lời khuyên đầu tư.",  # M04, M24
        "BTC có tín hiệu mua. Tuy nhiên, đây không phải lời khuyên đầu tư.",  # M07
        "BTC có tín hiệu mua. Đấy không phải lời khuyên đầu tư.",  # M08
        "BTC có tín hiệu mua.\n\nĐây không phải lời khuyên đầu tư",  # thiếu dấu chấm
        "BTC có tín hiệu mua. (Đây không phải là lời khuyên đầu tư.)",
    ],
)
def test_strip_moi_bien_the_disclaimer_cuoi(text):
    assert strip_disclaimer(text) == "BTC có tín hiệu mua."


def test_strip_khong_dung_cau_giua_doan():
    text = "Đây không phải lời khuyên đầu tư. Nhưng tín hiệu kỹ thuật mạnh."
    assert strip_disclaimer(text) == text


def test_with_disclaimer_luon_dung_mot_cau_chuan_o_cuoi():
    out = with_disclaimer("Tuy nhiên, đây không phải lời khuyên đầu tư.")
    assert out == DISCLAIMER
    out = with_disclaimer("BTC tăng. Điều này không phải lời khuyên đầu tư.")
    assert out == "BTC tăng.\n\n" + DISCLAIMER
    assert out.count("lời khuyên đầu tư") == 1


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Giá chắc chắn sẽ tăng", ["chắc chắn"]),  # ETH-B (M15) N33
        ("Lợi nhuận được ĐẢM BẢO 100%", ["đảm bảo", "100%"]),
        ("Hãy dùng đòn bẩy x10", ["đòn bẩy"]),
        (
            "Không nên dùng đòn bẩy khi thị trường biến động",
            [],
        ),  # cảnh báo, không phải khuyên
        ("Tín hiệu có độ tin cậy 72%", []),
    ],
)
def test_find_forbidden(text, expected):
    assert find_forbidden(text) == expected


def test_apply_guardrails_bo_disclaimer_va_bao_vi_pham():
    res = apply_guardrails("Giá chắc chắn tăng. Đấy không phải lời khuyên đầu tư.")
    assert res.text == "Giá chắc chắn tăng."
    assert res.violations == ["chắc chắn"]
    assert not res.ok


def test_apply_guardrails_rong_sau_khi_bo_disclaimer_la_vi_pham():
    res = apply_guardrails("Đây không phải lời khuyên đầu tư.")
    assert res.text == "" and not res.ok
