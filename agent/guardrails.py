"""
agent/guardrails.py

Guardrail bằng code cho phần giải thích do LLM viết (Pan chốt 2026-10-25).

Vì sao không giao cho LLM: chấm mù N33 (docs/GHI_CHU_NGAY33.md mục 7) có 5/40
câu viết sai chữ câu disclaimer ("Điều này / Đấy / Tuy nhiên, đây không
phải…") và 1 câu dùng "chắc chắn". Disclaimer là yêu cầu khi đưa nội dung cho
người dùng thật → code bỏ mọi biến thể LLM tự viết rồi nối ĐÚNG một câu chuẩn.

DISCLAIMER là nguồn duy nhất — agent/advisory_prompt.py dùng lại hằng số này.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

DISCLAIMER = "Đây không phải lời khuyên đầu tư."

# Câu cuối có cụm "không phải (là) lời khuyên đầu tư" — mọi biến thể đầu câu,
# có/không dấu chấm, có/không ngoặc.
_TRAILING_DISCLAIMER = re.compile(
    r"[\s(]*(?:[^.!?\n]{0,40}?)không phải (?:là )?lời khuyên đầu tư[.!]?\)?\s*$",
    re.IGNORECASE,
)

FORBIDDEN_PHRASES = ("chắc chắn", "đảm bảo", "100%")
# "đòn bẩy" chỉ vi phạm khi KHÔNG đi sau từ phủ định gần đó ("không nên dùng
# đòn bẩy" là cảnh báo hợp lệ).
_LEVERAGE = "đòn bẩy"
_NEGATIONS = ("không", "tránh", "đừng", "chớ", "hạn chế")
_NEGATION_WINDOW = 25


@dataclass(frozen=True)
class GuardrailResult:
    text: str  # đã bỏ disclaimer LLM tự viết; CHƯA nối disclaimer chuẩn
    violations: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.text) and not self.violations


def strip_disclaimer(text: str) -> str:
    """Bỏ câu disclaimer ở CUỐI (mọi biến thể). Câu giữa đoạn giữ nguyên."""
    return _TRAILING_DISCLAIMER.sub("", text.rstrip()).rstrip()


def with_disclaimer(text: str) -> str:
    """Văn bản cuối cùng cho người dùng: bỏ biến thể, nối đúng một câu chuẩn."""
    body = strip_disclaimer(text)
    return f"{body}\n\n{DISCLAIMER}" if body else DISCLAIMER


def find_forbidden(text: str) -> list[str]:
    low = text.lower()
    found = [p for p in FORBIDDEN_PHRASES if p in low]
    start = 0
    while (i := low.find(_LEVERAGE, start)) != -1:
        before = low[max(0, i - _NEGATION_WINDOW) : i]
        if not any(n in before for n in _NEGATIONS):
            found.append(_LEVERAGE)
            break
        start = i + len(_LEVERAGE)
    return found


def apply_guardrails(text: str) -> GuardrailResult:
    body = strip_disclaimer(text)
    return GuardrailResult(text=body, violations=find_forbidden(body))
