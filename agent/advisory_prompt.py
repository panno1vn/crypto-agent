"""
agent/advisory_prompt.py

Ngày 33 — Prompt advisory: system prompt + ghép ngữ cảnh từ FinalSignal,
TradeSetup và tin RAG.

ADVISORY_SYSTEM_PROMPT v2 — Pan DUYỆT 2026-10-25: bản v1 roadmap chỉ có ở
E:\\docs_for_CA (ngoài repo). Nội dung bám tiêu chí chấm nháp
docs/N33_BO_PROMPT_NHAP.md (3 cổng: không bịa số, đúng hướng, guardrail) —
Đổi nội dung = đổi version (ảnh hưởng điểm chấm, track record).

Cắt mỗi tin còn ≤ NEWS_CHAR_CAP ký tự trước khi ghép: prompt đo ở N33 là
1398 token với 5 tin, nhưng tin dài (bài phân tích, thông báo listing) có
thể đẩy tới num_ctx mà Ollama cắt bớt không báo (agent/llm_config.py).
"""

from __future__ import annotations

import json
from typing import Any, Optional

from agent.guardrails import DISCLAIMER, mask_prices
from agent.risk_manager import TradeSetup
from agent.signal_aggregator import FinalSignal

NEWS_CHAR_CAP = 600
MAX_NEWS = 5
# Ngữ cảnh v2 (2026-10-25): dòng "Kết luận của hệ thống" bằng tiếng Việt ngay đầu.
# v1 chỉ có JSON → qwen2.5:3b phủ nhận tín hiệu ở 5/20 ca chấm N33 và 4/4 coin
# e2e khi sentiment_available=false (hiểu "thiếu tin" thành "không có tín hiệu").
# Đổi nội dung ngữ cảnh = tăng CONTEXT_VERSION (đi vào prompt_sha256 của AgentOutput).
# v3 (2026-10-26): BỎ mọi mức giá khỏi ngữ cảnh. Lượt sổ thật đầu tiên 3b gán sai
# vai trò cả 3 mức giá BNB; đo 20 ca: 73/77 số giá LLM viết ra chép từ khối
# "Thiết lập lệnh", quy tắc 8 trong prompt KHÔNG giảm (3b 4→6/20, 7b 12→14/20
# câu nhắc giá). Bảng giá do bot hiển thị từ code (Pan chốt: LLM không viết giá).
# v4 (2026-10-26 22:20, Pan chốt): điểm số (confidence, technical, sentiment)
# thành nhãn chữ. Advisory thật #6 BTC viết "Độ tin cậy 55.6%" (= sentiment_score).
# Thí nghiệm 20 ca (scripts/manual/run_n35_context_labels_ab.py): câu có số
# (trừ R/R) 3b 14→3/20, 7b 20→5/20; vi phạm guardrail ngang nhau.
# v5 (2026-11-19, Pan chốt cách A): CHE GIÁ TRONG TIN (mask_prices, cùng tiêu
# chí guardrail). Đo Bedrock 20 ca (logs/bedrock/quality_bedrock.json, ngữ cảnh
# v4): Nova Lite bị chặn lần 1 5/20, 4 ca vì chép giá từ tin; tin tới 24 giờ
# tuổi, không kèm giờ đăng → LLM viết giá cũ như giá hiện tại. Giá lúc tín hiệu
# do bot hiển thị từ code.
CONTEXT_VERSION = 5
_SIDE_VI = {"long": "MUA (long)", "short": "BÁN (short)"}

ADVISORY_SYSTEM_PROMPT = (
    "Bạn là trợ lý giải thích tín hiệu crypto cho người dùng Việt Nam.\n"
    "Quy tắc bắt buộc:\n"
    "1. Chỉ dùng số liệu và tin có trong phần NGỮ CẢNH. Không bịa giá, phần trăm, "
    "sự kiện hay nguồn tin.\n"
    "2. Giải thích đúng hướng tín hiệu: nếu should_trade=false thì nói rõ hiện "
    "KHÔNG có tín hiệu giao dịch, không gợi ý mua hay bán.\n"
    "3. Nếu thiếu dữ liệu (sentiment_available=false hoặc không có tin) thì nói "
    "rõ phần nào thiếu, không tự điền.\n"
    "4. confidence là độ mạnh của tín hiệu tổng hợp, KHÔNG phải xác suất thắng.\n"
    "5. Không dùng các từ 'chắc chắn', 'đảm bảo', '100%'. Không khuyên dùng đòn bẩy.\n"
    "6. Tiếng Việt tự nhiên, tối đa 150 từ.\n"
    f"7. Kết thúc bằng đúng câu: '{DISCLAIMER}'\n"
    # 2026-10-26 (Pan chốt): 3b chép sai vai trò cả 3 mức giá BNB ở lượt sổ thật
    # đầu tiên; bot hiển thị bảng giá từ code, guardrail chặn số dạng giá.
    "8. KHÔNG viết bất kỳ mức giá nào (giá hiện tại, giá vào lệnh, dừng lỗ, chốt "
    "lời, hỗ trợ, kháng cự, giá trong tin): hệ thống tự hiển thị bảng giá. Có thể "
    "nói có thiết lập lệnh, mức rủi ro và tỷ lệ R/R."
)


def _level(x: float, high: str, mid: str, low: str) -> str:
    return high if x >= 0.75 else (mid if x >= 0.5 else low)


def _sentiment_label(alignment: Optional[float]) -> Optional[str]:
    # sentiment_score của FinalSignal = MỨC ỦNG HỘ hướng tín hiệu ∈ [0, 1]
    # (agent/signal_aggregator.sentiment_alignment), 0.5 = trung tính.
    if alignment is None:
        return None
    if alignment > 0.55:
        return "ủng hộ hướng tín hiệu"
    if alignment < 0.45:
        return "ngược hướng tín hiệu"
    return "trung tính"


def _signal_block(signal: FinalSignal) -> dict[str, Any]:
    # Ngữ cảnh v4: điểm số thành NHÃN CHỮ — LLM không thấy số nên không gán
    # sai vai trò số (bot hiển thị số chính xác từ signal_log).
    return {
        "coin": signal.coin,
        "direction": signal.direction,
        "confidence": _level(signal.confidence, "cao", "trung bình", "thấp"),
        "should_trade": signal.should_trade,
        "technical_score": _level(signal.technical_score, "mạnh", "vừa", "yếu"),
        "sentiment_score": _sentiment_label(signal.sentiment_score),
        "sentiment_available": signal.sentiment_available,
        "news_status": signal.news_status,
    }


def _setup_block(setup: TradeSetup) -> dict[str, Any]:
    # Không có giá (ngữ cảnh v3): LLM không thể chép sai thứ nó không thấy.
    return {
        "direction": setup.direction,
        "risk_level": setup.risk_level.value,
        "rr_ratio": round(setup.rr_ratio, 2),
    }


def build_advisory_user_message(
    signal: FinalSignal,
    setup: Optional[TradeSetup],
    news: list[dict[str, Any]],
    *,
    ref_price: float,
) -> str:
    """
    Ghép ngữ cảnh. `news` là kết quả rag.retriever.search_telegram_news (dùng
    key "document"). setup phải None khi signal.should_trade=False.
    ref_price: close nến 1h đã đóng tại as_of — số dạng giá trong tin bị che
    (v5). Bắt buộc, kể cả khi không có tin: thiếu giá là lỗi dữ liệu.
    """
    if ref_price is None or not ref_price > 0:
        raise ValueError(f"ref_price phải > 0, nhận {ref_price!r}")
    if setup is not None and not signal.should_trade:
        raise ValueError("Có TradeSetup nhưng should_trade=False — dữ liệu mâu thuẫn")
    if signal.should_trade and setup is None:
        raise ValueError("should_trade=True nhưng thiếu TradeSetup")

    if signal.should_trade:
        verdict = (
            f"Kết luận của hệ thống: CÓ tín hiệu {_SIDE_VI[signal.direction]}, "
            "có thiết lập lệnh (bảng giá vào lệnh/dừng lỗ/chốt lời do hệ thống "
            "hiển thị riêng)."
        )
    else:
        verdict = (
            "Kết luận của hệ thống: KHÔNG có tín hiệu giao dịch (độ mạnh chưa đủ)."
        )
    lines = ["NGỮ CẢNH", verdict]
    if not signal.sentiment_available:
        lines.append(
            "Lưu ý: thiếu dữ liệu sentiment/tin tức — đây KHÔNG phải lý do để đổi "
            "kết luận trên, chỉ cần nói rõ phần nào thiếu."
        )
    lines.append("Tín hiệu: " + json.dumps(_signal_block(signal), ensure_ascii=False))
    if setup is not None:
        lines.append(
            "Thiết lập lệnh: " + json.dumps(_setup_block(setup), ensure_ascii=False)
        )
    if news:
        lines.append("Tin liên quan:")
        for i, item in enumerate(news[:MAX_NEWS], start=1):
            doc = mask_prices(" ".join((item.get("document") or "").split()), ref_price)
            if len(doc) > NEWS_CHAR_CAP:
                doc = doc[:NEWS_CHAR_CAP].rstrip() + " …"
            lines.append(f"[{i}] {doc}")
    else:
        lines.append("Tin liên quan: (không có tin nào trong cửa sổ thời gian)")
    lines.append("")
    lines.append("Hãy giải thích tín hiệu này cho người dùng theo đúng quy tắc.")
    return "\n".join(lines)
