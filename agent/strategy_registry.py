"""
agent/strategy_registry.py

Phiên bản chiến lược ghi vào signal_log (docs/MVP_DESIGN.md §3.3, Pan duyệt
2026-10-26).

Vấn đề: trọng số, ngưỡng, tham số news đọc từ env. Đổi env mà quên đổi
STRATEGY_VERSION thì sổ trộn 2 chiến lược dưới cùng một nhãn — kết quả forward
không còn tách được theo version (luật v3: đổi chiến lược = tăng version).

Cách chặn: strategy_hash = sha256 của MỌI tham số quyết định tín hiệu (JSON
chuẩn hóa). Registry ghim hash của từng version. verify_strategy(version) tính
hash từ cấu hình ĐANG NẠP, lệch → raise; dag_advisory gọi lúc khởi động nên
DAG đỏ thay vì ghi sổ sai nhãn.

KHÔNG gồm: phần giải thích (prompt, model LLM, CONTEXT_VERSION — đã có
prompt_sha256/model ở advisories), cổng dữ liệu (MAX_CANDLE_AGE), số dư tham
chiếu (chỉ đổi khối lượng minh họa, không ghi vào sổ). Thay đổi LOGIC trong
code thì hash không thấy — do code_version (git sha) + quy trình đóng băng lo.

Thêm version mới: đổi tham số → chạy `python -m agent.strategy_registry` lấy
hash → thêm dòng vào STRATEGIES (KHÔNG sửa dòng cũ).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from typing import Any

from agent.config import SIGNAL_MIN_CONFIDENCE_TO_TRADE
from agent.risk_manager import RISK_CONFIG, RiskLevel
from agent.signal_aggregator import CONFIDENCE_CAP, load_signal_weights
from rag.config import (
    NEWS_CONFIRMATION_CONFIRM_BOOST,
    NEWS_CONFIRMATION_CONFLICT_PENALTY,
    NEWS_CONFIRMATION_LOWER_THRESHOLD,
    NEWS_CONFIRMATION_MIN_MESSAGE_COUNT,
    NEWS_CONFIRMATION_UPPER_THRESHOLD,
    NEWS_CONFIRMATION_WINDOW_HOURS,
)
from technical_analysis.confluence import TF_WEIGHTS

# Mức rủi ro dùng để tính SL/TP ghi vào sổ (build_advisory mặc định MEDIUM).
ADVISORY_RISK_LEVEL = RiskLevel.MEDIUM

# version → strategy_hash. Chỉ THÊM dòng, không sửa dòng cũ.
STRATEGIES: dict[str, str] = {
    # 2026-10-26: TA 0.85 / sentiment 0.15 / news 0 (Pan giữ sau ablation sạch,
    # docs/WEEK5.md §5), should_trade > 0.65, RISK_CONFIG MEDIUM.
    "v1.0": "93204a63f361521bf2992da22d27ea24d1e042700fe5081ff9ca09a82cc19ac5",
    # Cùng chiến lược, nhãn cho lượt chạy TRƯỚC go-live (D-2026-11-21b; go-live
    # 1/12, D-2026-11-23a): dòng sổ bất biến vĩnh viễn nên dòng chạy thử mang
    # nhãn riêng. File hash ngày công khai xuất CẢ dòng "v1.0-dev" (kiểm 23/11:
    # 120 dòng/ngày) → mọi báo cáo kết quả phải lọc strategy_version = "v1.0".
    # Logic code của v1.0 được khóa riêng: agent/strategy_freeze.py.
    "v1.0-dev": "93204a63f361521bf2992da22d27ea24d1e042700fe5081ff9ca09a82cc19ac5",
}


class StrategyVersionError(RuntimeError):
    """Cấu hình đang nạp không khớp version khai báo."""


def strategy_params() -> dict[str, Any]:
    w = load_signal_weights()
    return {
        "weights": {"technical": w.technical, "sentiment": w.sentiment, "news": w.news},
        "min_confidence_to_trade": SIGNAL_MIN_CONFIDENCE_TO_TRADE,
        "confidence_cap": CONFIDENCE_CAP,
        "tf_weights": dict(TF_WEIGHTS),
        "news_confirmation": {
            "window_hours": NEWS_CONFIRMATION_WINDOW_HOURS,
            "upper_threshold": NEWS_CONFIRMATION_UPPER_THRESHOLD,
            "lower_threshold": NEWS_CONFIRMATION_LOWER_THRESHOLD,
            "confirm_boost": NEWS_CONFIRMATION_CONFIRM_BOOST,
            "conflict_penalty": NEWS_CONFIRMATION_CONFLICT_PENALTY,
            "min_message_count": NEWS_CONFIRMATION_MIN_MESSAGE_COUNT,
        },
        "risk_level": ADVISORY_RISK_LEVEL.value,
        "risk_config": {
            lvl.value: dataclasses.asdict(p) for lvl, p in RISK_CONFIG.items()
        },
    }


def strategy_hash(params: dict[str, Any] | None = None) -> str:
    p = strategy_params() if params is None else params
    canonical = json.dumps(p, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def verify_strategy(version: str) -> str:
    """Trả strategy_hash nếu cấu hình đang nạp khớp version; lệch → raise."""
    if version not in STRATEGIES:
        raise StrategyVersionError(
            f"STRATEGY_VERSION={version!r} không có trong registry: {sorted(STRATEGIES)}"
        )
    current = strategy_hash()
    if current != STRATEGIES[version]:
        raise StrategyVersionError(
            f"Cấu hình đang nạp (hash {current[:12]}…) khác {version} "
            f"({STRATEGIES[version][:12]}…). Đổi tham số chiến lược thì thêm "
            f"version mới vào agent/strategy_registry.py, không ghi sổ dưới nhãn cũ."
        )
    return current


if __name__ == "__main__":
    print(json.dumps(strategy_params(), indent=1, sort_keys=True))
    print(strategy_hash())
