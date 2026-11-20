"""
bot/format.py

Dựng văn bản trả lời — hàm thuần (không DB, không Telegram).

Ngữ cảnh advisory v4: LLM KHÔNG thấy giá, điểm số chỉ là nhãn chữ. Vì vậy
bảng giá (entry / SL / TP / R:R), hướng, điểm tin cậy, mốc as_of và
strategy_version LUÔN lấy từ dòng signal_log (code tính), không bao giờ trích
từ lời giải thích. Lời giải thích (advisories.message) chỉ đứng ở cuối,
có nhãn rõ là của LLM.

Gửi dạng văn bản thuần (không parse_mode): lời LLM có thể chứa ký tự làm vỡ
Markdown/HTML; văn bản thuần không cần escape nên không có lỗi định dạng.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Iterable, Optional

VN_OFFSET = timedelta(hours=7)
TELEGRAM_MAX_LEN = 4096
# Tín hiệu cũ hơn mức này (so với lúc trả lời) thì cảnh báo rõ.
STALE_AFTER = timedelta(hours=2)

DIRECTION_LABEL = {
    "long": "MUA (long)",
    "short": "BÁN (short)",
    "neutral": "ĐỨNG NGOÀI (neutral)",
}
OUTCOME_LABEL = {
    "tp": "chốt lời",
    "sl": "cắt lỗ",
    "ambiguous_sl": "cắt lỗ (cùng nến chạm cả hai, tính bi quan)",
    "expired": "hết hạn 72 giờ",
}
STATUS_NOTE = {
    "llm_error": "LLM lỗi — đây là lời giải thích dự phòng",
    "guardrail_blocked": "lời LLM bị bộ lọc an toàn chặn — đây là bản dự phòng",
}


def base(coin: str) -> str:
    return coin.removesuffix("USDT")


def format_price(value: Any) -> str:
    """
    Số chữ số thập phân theo độ lớn: ≥ 6 chữ số có nghĩa, tối thiểu 2, tối
    đa 8 (cột giá là DECIMAL(20, 8) — in thêm số lẻ chỉ là số 0 giả).
    67234.5 → '67,234.50'; 145.2345 → '145.235'; 0.523456 → '0.523456'.
    Không làm tròn mất thông tin ở coin giá nhỏ (XRP) như khi cố định 2 số lẻ.
    """
    x = float(value)
    if not math.isfinite(x) or x <= 0:
        raise ValueError(f"giá không hợp lệ: {value!r}")
    decimals = min(8, max(2, 5 - math.floor(math.log10(x))))
    return f"{x:,.{decimals}f}"


def format_pct(x: float) -> str:
    return f"{x:+.2f}%"


def _utc_vn(t: datetime) -> str:
    if t.tzinfo is not None:
        raise ValueError("cần naive UTC")
    vn = t + VN_OFFSET
    return f"{t:%H:%M %d/%m/%Y} UTC ({vn:%H:%M %d/%m} giờ VN)"


def candle_close_1h(inputs: dict[str, Any]) -> datetime:
    """Lúc đóng của nến 1h cuối mà tín hiệu đã dùng (watermark ở signal_log.inputs)."""
    try:
        open_iso = inputs["candle_open"]["1h"]
    except (KeyError, TypeError) as e:
        raise ValueError("signal_log.inputs thiếu watermark candle_open.1h") from e
    if not open_iso:
        raise ValueError("signal_log.inputs.candle_open.1h rỗng")
    return datetime.fromisoformat(open_iso) + timedelta(hours=1)


def signal_close(inputs: dict[str, Any]) -> float:
    """
    Giá close nến 1h mà tín hiệu đã dùng: signal_log.inputs.close, do
    agent/ledger.log_signals ghi (record.close) — có ở MỌI dòng sổ, kể cả tín
    hiệu không vào lệnh (entry_price NULL). Evaluator đọc cùng khóa này.
    """
    try:
        value = inputs["close"]
    except (KeyError, TypeError) as e:
        raise ValueError("signal_log.inputs thiếu close") from e
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"signal_log.inputs.close không phải số: {value!r}")
    return float(value)


def price_table(signal: Any) -> list[str]:
    entry = float(signal.entry_price)
    sl, tp = float(signal.stop_loss), float(signal.take_profit)
    return [
        "BẢNG GIÁ (code tính, lấy từ sổ tín hiệu)",
        f"Vào lệnh:  {format_price(entry)}",
        f"Cắt lỗ:    {format_price(sl)} ({format_pct((sl / entry - 1) * 100)})",
        f"Chốt lời:  {format_price(tp)} ({format_pct((tp / entry - 1) * 100)})",
        f"R:R        1 : {Decimal(signal.rr_ratio):.2f}",
        f"Mức rủi ro: {signal.risk_level}",
    ]


def format_signal(
    signal: Any, advisory: Optional[Any], now: datetime, *, header: str = ""
) -> str:
    """Chi tiết 1 tín hiệu: phần code (sổ) trước, lời LLM sau cùng."""
    lines = [header] if header else []
    lines += [
        f"{base(signal.coin)} — tín hiệu mốc {_utc_vn(signal.as_of)}",
        f"Dữ liệu tới nến 1 giờ đóng lúc {_utc_vn(candle_close_1h(signal.inputs))}",
        # Cách A (2026-11-19): giá lúc tín hiệu do CODE hiển thị (từ sổ), cho mọi
        # tín hiệu; LLM không viết giá (ngữ cảnh v5 che cả giá trong tin).
        f"Giá lúc đó (close nến 1 giờ trên): {format_price(signal_close(signal.inputs))} USDT",
        f"Chiến lược: {signal.strategy_version} · sổ #{signal.id}",
    ]
    age = now - signal.as_of
    if age > STALE_AFTER:
        lines.append(f"⚠ Tín hiệu đã cũ {age.total_seconds() / 3600:.1f} giờ.")
    lines += [
        "",
        f"Hướng: {DIRECTION_LABEL[signal.direction]}"
        + (" · VÀO LỆNH" if signal.should_trade else " · không vào lệnh"),
        f"Điểm tin cậy: {Decimal(signal.confidence):.4f} "
        "(điểm 0-1 của thuật toán, KHÔNG phải xác suất thắng)",
    ]
    if signal.should_trade:
        lines += [""] + price_table(signal)
    lines.append("")
    if advisory is None:
        lines.append("Chưa có lời giải thích (LLM chưa chạy xong cho mốc này).")
    else:
        lines.append("GIẢI THÍCH (do LLM viết, không chứa giá)")
        note = STATUS_NOTE.get(advisory.explanation_status)
        if note:
            lines.append(f"({note})")
        lines.append(advisory.message)
    return fit_telegram("\n".join(lines))


def format_summary(signals: Iterable[Any], now: datetime) -> str:
    """Mỗi coin 1 dòng (tín hiệu mới nhất), cho /tinhieu không kèm coin."""
    rows = list(signals)
    if not rows:
        return "Chưa có tín hiệu nào trong sổ."
    lines = ["TÍN HIỆU MỚI NHẤT (từ sổ)"]
    for s in rows:
        trade = "VÀO LỆNH" if s.should_trade else "không lệnh"
        stale = " ⚠ cũ" if now - s.as_of > STALE_AFTER else ""
        lines.append(
            f"{base(s.coin)} {s.as_of:%H:%M %d/%m} UTC: "
            f"{DIRECTION_LABEL[s.direction]} · tin cậy "
            f"{Decimal(s.confidence):.2f} · {trade}{stale}"
        )
    lines.append("")
    lines.append("Chi tiết + bảng giá: /tinhieu btc (hoặc eth, sol, bnb, xrp)")
    return "\n".join(lines)


def fit_telegram(text: str, limit: int = TELEGRAM_MAX_LEN) -> str:
    if len(text) <= limit:
        return text
    tail = "\n…(đã cắt bớt)"
    return text[: limit - len(tail)] + tail


# --------------------------------------------------------------------------
# /ketqua
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ResultStats:
    evaluator_version: str
    n_evaluated: int  # mọi tín hiệu đã chấm, kể cả không lệnh
    outcomes: dict[str, int]  # tp / sl / ambiguous_sl / expired
    avg_return_pct: Optional[float]  # TB mỗi lệnh, sau phí; None khi 0 lệnh
    # mua & giữ cùng khoảng + cùng phí từng lệnh (e2); None khi 0 lệnh hoặc e1
    bh_avg_pct: Optional[float]
    n_directional: int  # tín hiệu long/short (kể cả không lệnh)
    n_direction_hit_24h: int

    @property
    def n_trades(self) -> int:
        return sum(self.outcomes.values())


def compute_stats(rows: Iterable[Any]) -> list[ResultStats]:
    """
    rows: (evaluator_version, outcome, return_pct, fwd_return_24h,
    bh_return_pct, direction) — 1 dòng / tín hiệu đã chấm. Tách theo
    evaluator_version: đổi cách chấm = version mới, không trộn số.
    bh_return_pct: e1 không tính (NULL hết) → None; một version mà lệnh có
    lệnh không → raise (dữ liệu hỏng, không lấy TB trên phần còn lại).
    """
    by_ver: dict[str, list[Any]] = {}
    for r in rows:
        by_ver.setdefault(r.evaluator_version, []).append(r)
    out = []
    for ver in sorted(by_ver):
        rs = by_ver[ver]
        trades = [r for r in rs if r.outcome != "no_trade"]
        unknown = {r.outcome for r in trades} - set(OUTCOME_LABEL)
        if unknown:
            raise ValueError(f"outcome lạ trong signal_outcomes: {unknown}")
        bh = [r.bh_return_pct for r in trades]
        if any(v is None for v in bh) and not all(v is None for v in bh):
            raise ValueError(f"{ver}: bh_return_pct thiếu ở một phần lệnh")
        directional = [r for r in rs if r.direction in ("long", "short")]
        hits = sum(
            (
                (float(r.fwd_return_24h) > 0)
                if r.direction == "long"
                else (float(r.fwd_return_24h) < 0)
            )
            for r in directional
        )
        out.append(
            ResultStats(
                evaluator_version=ver,
                n_evaluated=len(rs),
                outcomes=dict(Counter(r.outcome for r in trades)),
                avg_return_pct=(
                    sum(float(r.return_pct) for r in trades) / len(trades)
                    if trades
                    else None
                ),
                bh_avg_pct=(
                    sum(float(v) for v in bh) / len(bh)
                    if bh and bh[0] is not None
                    else None
                ),
                n_directional=len(directional),
                n_direction_hit_24h=hits,
            )
        )
    return out


def format_results(stats: list[ResultStats], strategy_version: str) -> str:
    if not stats:
        return (
            f"Chưa có tín hiệu nào của chiến lược {strategy_version} đủ 72 giờ để "
            "chấm. Mỗi tín hiệu được chấm sau 72 giờ; quay lại sau nhé."
        )
    blocks = []
    for st in stats:
        lines = [
            f"KẾT QUẢ — chiến lược {strategy_version}, cách chấm {st.evaluator_version}",
            f"Tín hiệu đã chấm: {st.n_evaluated} (có lệnh: {st.n_trades})",
        ]
        if st.n_trades:
            parts = [
                f"{OUTCOME_LABEL[k]} {st.outcomes.get(k, 0)}" for k in OUTCOME_LABEL
            ]
            tp_rate = st.outcomes.get("tp", 0) / st.n_trades * 100
            lines += [
                "Lệnh: " + " · ".join(parts),
                f"Tỉ lệ chốt lời: {tp_rate:.1f}%",
                "Lợi nhuận TB mỗi lệnh (đã trừ phí 0,1%/chiều): "
                + format_pct(st.avg_return_pct),
            ]
            lines.append(
                "So sánh — nếu chỉ mua và giữ trong đúng khoảng thời gian của "
                "từng lệnh (cùng phí): TB " + format_pct(st.bh_avg_pct)
                if st.bh_avg_pct is not None
                else "So sánh mua và giữ: cách chấm này chưa tính."
            )
        else:
            lines.append("Chưa có lệnh nào được chấm.")
        if st.n_directional:
            rate = st.n_direction_hit_24h / st.n_directional * 100
            lines.append(
                f"Đúng hướng sau 24 giờ: {st.n_direction_hit_24h}/"
                f"{st.n_directional} tín hiệu có hướng ({rate:.1f}%)"
            )
        blocks.append("\n".join(lines))
    blocks.append(
        "Lưu ý: số mẫu nhỏ thì chưa kết luận được gì. Kết quả quá khứ không "
        "bảo đảm kết quả tương lai. Đây không phải lời khuyên đầu tư."
    )
    return "\n\n".join(blocks)
