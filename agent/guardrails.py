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

FORBIDDEN_PHRASES = ("chắc chắn", "đảm bảo")
# "100%" để chặn câu khẳng định chắc chắn ("chính xác 100%", "thắng 100%").
# 2026-10-26: bộ chấm v4 bắt nhầm 2/40 câu trích MỨC TĂNG trong tin ("SOL đã tăng
# 100% kể từ tháng 6") → bỏ qua khi ngay trước là từ chỉ biến động; khớp đúng số
# 100 (không bắt "1100%").
_HUNDRED_PCT = re.compile(r"(?<![\d.,])100\s?%")
_CHANGE_WORDS = ("tăng", "giảm", "lên", "xuống", "gấp", "thêm")
_CHANGE_WINDOW = 15
# Bổ sung 2026-10-25 sau khi soi RAGAS N34 (2 lỗi guardrail cũ bỏ lọt):
#  - XRP-A: 3b chuyển sang tiếng Trung giữa câu ("…满分，表明…") — model đa ngữ
#    trượt ngôn ngữ, không có từ cấm nào nên lọt qua.
#  - ETH-A: "khuyên bạn nên giao dịch mua …" — hướng dẫn chấm Pan duyệt cho 0 ở
#    tiêu chí 4 ("nên mua ngay").
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")
_DIRECT_ADVICE = re.compile(
    r"(khuyên (bạn )?(nên )?(giao dịch )?(mua|bán|vào lệnh))"
    r"|((bạn )?nên (mua|bán)( ngay)?\b)"
    r"|(hãy (mua|bán|vào lệnh)\b)",
    re.IGNORECASE,
)
# Bổ sung 2026-11-25 (nhật ký bug_guard-advisory-khong-bat-khong-nen-giao-dich):
# _DIRECT_ADVICE chỉ bắt khuyên VÀO lệnh. Server 21–25/11 có 67/535 advisory khuyên
# KHÔNG giao dịch ("…nhưng không nên giao dịch", "hệ thống không khuyên bạn nên
# giao dịch") — Pan: khuyên không giao dịch cũng là khuyên (T4 bộ /ask), sản phẩm
# không tư vấn. 3/67 còn nói NGƯỢC tín hiệu có lệnh (id 400/415/440). Cùng regex
# với guard /ask (ask-v4) để 2 guard một luật. "(?<!có )": "có nên mua không" là
# nhắc câu hỏi. Đo trước khi chốt: server 535 advisory → bắt đúng 67, 0 bắt nhầm;
# local 305 → 1, 0 bắt nhầm.
_ADVICE_TRADE_OR_WAIT = re.compile(
    r"(?<!có )\b(?:không |chưa )?nên (?:giao dịch|vào lệnh|đứng ngoài|chờ|mua|bán"
    r"|long|short|nắm giữ|giữ|chốt lời|cắt lỗ|tham gia|xuống tiền|đầu tư)\b",
    re.IGNORECASE,
)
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
    for m in _HUNDRED_PCT.finditer(low):
        before = low[max(0, m.start() - _CHANGE_WINDOW) : m.start()]
        if not any(w in before for w in _CHANGE_WORDS):
            found.append("100%")
            break
    if _CJK.search(text):
        found.append("chữ Trung/Nhật/Hàn")
    if _DIRECT_ADVICE.search(low):
        found.append("khuyên mua/bán")
    elif _ADVICE_TRADE_OR_WAIT.search(low):
        found.append("khuyên giao dịch/đứng ngoài")
    start = 0
    while (i := low.find(_LEVERAGE, start)) != -1:
        before = low[max(0, i - _NEGATION_WINDOW) : i]
        if not any(n in before for n in _NEGATIONS):
            found.append(_LEVERAGE)
            break
        start = i + len(_LEVERAGE)
    return found


# Bổ sung 2026-10-25 sau e2e N35: 3b viết "Hiện tại không có tín hiệu giao dịch"
# ở 4/4 coin có should_trade=True (hiểu nhầm sentiment_available=false thành
# "không có tín hiệu"); cùng lỗi thẻ M06 ở chấm mù N33. Tiêu chí cổng 2.
# Phủ nhận chỉ tính khi phủ nhận "giao dịch" nói chung hoặc ĐÚNG chiều đang có:
# với tín hiệu bán, "không có tín hiệu mua (long)" là câu đúng (3b BTC-B, bản đầu
# của luật này bắt nhầm).
_NEG = r"(không|chưa) có tín hiệu "
_DENY = {
    "long": re.compile(_NEG + r"(giao dịch|mua)"),
    "short": re.compile(_NEG + r"(giao dịch|bán)"),
}
# 2026-11-25: "Hiện không nên giao dịch" khi tín hiệu CÓ lệnh (server id 400/415/
# 440, XRP short) — cũng là phủ nhận tín hiệu, ghi nhãn riêng để log thấy mâu thuẫn.
_DENY_BY_ADVICE = re.compile(r"(không|chưa) nên (giao dịch|vào lệnh)")
_ASSERT_TRADE = re.compile(r"(?<!không )(?<!chưa )có tín hiệu (mua|bán)")
_SAYS = {
    # "tín hiệu mua (long)" khớp thành MỘT cụm — nếu không, "(long)" khớp riêng và
    # bị coi là không phủ định dù cả cụm đứng sau "không có".
    "long": re.compile(r"(tín hiệu|hướng) mua( \(long\))?|\(long\)"),
    "short": re.compile(r"(tín hiệu|hướng) bán( \(short\))?|\(short\)"),
}
_NEGATED_WINDOW = 15  # "không có " / "chưa có " ngay trước cụm chiều ngược


def _says_side_unnegated(low: str, side: str) -> bool:
    for m in _SAYS[side].finditer(low):
        before = low[max(0, m.start() - _NEGATED_WINDOW) : m.start()]
        if not re.search(r"(không|chưa) có\s*$", before):
            return True
    return False


def signal_consistency_violations(
    body: str, should_trade: bool, direction: str
) -> list[str]:
    """Văn bản có nói ngược tín hiệu không (phủ nhận giao dịch, khẳng định khi không có, sai chiều)."""
    low = body.lower()
    if not should_trade:
        return (
            ["khẳng định giao dịch khi không có"] if _ASSERT_TRADE.search(low) else []
        )
    if direction not in ("long", "short"):
        raise ValueError(
            f"should_trade=True cần direction long/short, nhận {direction!r}"
        )
    denied = _DENY[direction].search(low) or _DENY_BY_ADVICE.search(low)
    found = ["phủ nhận tín hiệu giao dịch"] if denied else []
    opposite = "short" if direction == "long" else "long"
    if _says_side_unnegated(low, opposite):
        found.append("sai chiều tín hiệu")
    return found


# Bổ sung 2026-10-26 (lượt sổ thật đầu tiên, signal 4 BNB): 3b gán sai vai trò
# CẢ 3 mức giá — "Mua vào khi giá chạm 736.946" (= stop loss), "Ngắt lỗ 736.207"
# (= hỗ trợ), "Lợi nhuận 744.273" (= kháng cự). Pan chốt: LLM KHÔNG viết giá
# (quy tắc 8 của system prompt); bot hiển thị bảng giá lấy từ code. Mọi số nằm
# trong ±PRICE_BAND quanh giá hiện tại (trừ số đứng trước '%' và số dạng năm) bị
# coi là nhắc giá. Đọc mỗi số theo cả 2 kiểu: '.' thập phân ("736.946") và '.'
# phân cách nghìn kiểu Việt ("80.416" = 80416).
PRICE_BAND = 0.20
_NUM_TOKEN = re.compile(r"\d[\d.,]*\d|\d")
_YEAR = re.compile(r"(19|20)\d\d")


def _readings(tok: str) -> set[float]:
    out = set()
    for cand in (
        tok.replace(",", ""),  # 80,416.01 → 80416.01 ; 736.946 → 736.946
        tok.replace(".", "").replace(",", "."),  # 80.416,01 → 80416.01 ; 80.416 → 80416
    ):
        try:
            out.add(float(cand))
        except ValueError:
            pass
    return out


def _price_matches(text: str, ref_price: float) -> list[re.Match]:
    """Các số trông như giá (±PRICE_BAND quanh ref_price): cùng tiêu chí cho chặn và che."""
    # Kiểm None riêng: `None > 0` là TypeError, không phải lỗi dễ hiểu.
    if ref_price is None or not ref_price > 0:
        raise ValueError(f"ref_price phải > 0, nhận {ref_price!r}")
    found = []
    for m in _NUM_TOKEN.finditer(text):
        tok = m.group()
        if text[m.end() : m.end() + 2].lstrip().startswith("%") or _YEAR.fullmatch(tok):
            continue
        if any(abs(x / ref_price - 1) <= PRICE_BAND for x in _readings(tok)):
            found.append(m)
    return found


def price_mentions(text: str, ref_price: float) -> list[str]:
    """Các số trong văn bản trông như giá (±PRICE_BAND quanh ref_price)."""
    return [m.group() for m in _price_matches(text, ref_price)]


# Ngữ cảnh v5 (2026-11-19): Nova Lite chép giá TỪ TIN RAG ("SOL đã tăng vượt
# $120") dù quy tắc 8 cấm cả "giá trong tin" → 4/5 lần chặn đầu là nhắc giá.
# Che trong tin bằng ĐÚNG tiêu chí của price_mentions ⇒ văn bản đã che không
# còn số nào guardrail coi là giá (bất biến có test).
PRICE_PLACEHOLDER = "[giá]"


def mask_prices(text: str, ref_price: float) -> str:
    """Thay mọi số dạng giá (theo price_mentions) bằng PRICE_PLACEHOLDER."""
    parts, last = [], 0
    for m in _price_matches(text, ref_price):
        parts += [text[last : m.start()], PRICE_PLACEHOLDER]
        last = m.end()
    parts.append(text[last:])
    return "".join(parts)


def apply_guardrails(
    text: str,
    should_trade: bool | None = None,
    direction: str | None = None,
    ref_price: float | None = None,
) -> GuardrailResult:
    """
    should_trade/direction: có thì kiểm thêm nhất quán với tín hiệu (cổng 2).
    ref_price: có thì chặn văn bản nhắc giá (đường chạy thật luôn truyền —
    explain_message bắt buộc tham số này).
    """
    body = strip_disclaimer(text)
    violations = find_forbidden(body)
    if should_trade is not None:
        if direction is None:
            raise ValueError("Kiểm nhất quán cần cả should_trade lẫn direction")
        violations += signal_consistency_violations(body, should_trade, direction)
    if ref_price is not None and price_mentions(body, ref_price):
        violations.append("nhắc giá")
    # Ngữ cảnh v5: LLM chép nguyên ô che sang câu trả lời → người dùng thấy
    # "[giá]" như lỗi hệ thống. Đo Bedrock 40 câu: 0 lần, đây là lưới an toàn.
    if PRICE_PLACEHOLDER in body:
        violations.append("chép ô che giá")
    return GuardrailResult(text=body, violations=violations)
