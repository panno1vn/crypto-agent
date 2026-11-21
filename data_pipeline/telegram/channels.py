# data_pipeline/telegram/channels.py
"""
Danh sách kênh Telegram server thu tin — NGUỒN DUY NHẤT (D-2026-11-20d).

Trước đây DAG telegram_realtime_sync lấy kênh bằng
`SELECT DISTINCT channel_name FROM telegram_messages`: kênh chỉ "tồn tại" khi
đã có tin trong DB. Server bắt đầu sạch (DB rỗng) → DAG không đọc kênh nào;
và không xóa được kênh mà không xóa lịch sử của nó.

Cách dùng (sửa file này, commit, deploy):
- THÊM kênh: thêm 1 dòng Channel(...). Lượt DAG đầu tiên chỉ lấy tin mới nhất
  làm MỐC, từ lượt sau thu mọi tin sau mốc — không kéo lịch sử cũ.
- BỎ kênh: xóa dòng. Tin cũ của kênh vẫn ở DB; DAG không đọc kênh nữa. Lý do
  bỏ ghi ở commit message.
- Thêm LẠI kênh đã bỏ: DAG đi tiếp từ tin cuối đã lưu (bù khoảng nghỉ, 500
  tin/lượt), KHÔNG đặt mốc mới.

`language` chỉ là ghi chú: ngôn ngữ được phát hiện THEO TỪNG TIN
(detect_language), không quyết định model.

Đặt trong data_pipeline/ (đã mount vào container Airflow), không đặt ở
config/ (KHÔNG mount) — cùng lý do với EXCLUDED_CHANNELS.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from data_pipeline.telegram.channel_config import EXCLUDED_CHANNELS

LANGUAGES = frozenset({"vi", "en", "mixed"})

# Username công khai Telegram: chữ/số/gạch dưới, bắt đầu bằng chữ, tối đa 32.
_USERNAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{3,31}")


@dataclass(frozen=True)
class Channel:
    username: str  # KHÔNG có '@' — dùng nguyên làm channel_name trong DB
    language: str  # ghi chú: vi | en | mixed
    added: date  # ngày đưa vào danh sách server
    reason: str  # vì sao thu kênh này


_KEPT = date(2026, 11, 20)  # Pan chốt bộ 19 kênh tối 20/11
_KEEP = "kênh cũ (từ 06/2026) còn đăng tin, giữ lại"

CHANNELS: tuple[Channel, ...] = (
    # --- 6 kênh cũ còn hoạt động ---
    Channel("coin369channel", "vi", _KEPT, _KEEP),
    Channel("coingape", "en", _KEPT, _KEEP),
    Channel("Cointelegraph", "en", _KEPT, _KEEP),
    Channel("binance_announcements", "en", _KEPT, _KEEP + "; thông báo sàn"),
    Channel(
        "bd_ventures", "mixed", _KEPT, _KEEP + "; trộn en/vi (đo: 1055 en / 838 vi)"
    ),
    Channel("thichcheatair", "vi", _KEPT, _KEEP),
    # --- 13 kênh mới ---
    Channel("coin68", "vi", _KEPT, "tin tức crypto tiếng Việt"),
    Channel("margintradingTCVN", "vi", _KEPT, "cộng đồng trade tiếng Việt"),
    Channel(
        "scexofficialbyivy", "vi", _KEPT, "tiếng Việt; ít sub (286) — xét lại sau đo"
    ),
    Channel("CoinBureau", "en", _KEPT, "tin + phân tích tiếng Anh"),
    Channel("www_Bitcoin_com", "en", _KEPT, "tin tức Bitcoin.com"),
    Channel("cryptodotnews", "en", _KEPT, "tin tức tổng hợp"),
    Channel("protoslive", "en", _KEPT, "tin tức Protos"),
    Channel("panewsen", "en", _KEPT, "PANews bản tiếng Anh; 20 sub — kiểm chính chủ"),
    Channel(
        "TreeNewsFeed", "en", _KEPT, "tin nhanh; có thể rất nhiều tin/ngày — đo tải"
    ),
    Channel("cryptoquant_alert", "en", _KEPT, "cảnh báo on-chain CryptoQuant"),
    Channel("OnchainLens", "en", _KEPT, "theo dõi ví/on-chain"),
    Channel("cryptoquant_official", "en", _KEPT, "phân tích on-chain CryptoQuant"),
    Channel(
        "Toobit_announcements",
        "en",
        _KEPT,
        "thông báo sàn Toobit; ít giá trị — xét lại",
    ),
)


def validate(channels: tuple[Channel, ...]) -> None:
    """
    Raise nếu danh sách sai — chạy lúc import, DAG đỏ ngay lượt đầu thay vì
    âm thầm bỏ kênh. Username Telegram KHÔNG phân biệt hoa thường → trùng
    kiểu 'Coin68' / 'coin68' là 1 kênh bị thu 2 lần dưới 2 channel_name.
    """
    errors: list[str] = []
    if not channels:
        errors.append("danh sách kênh rỗng")
    seen: dict[str, str] = {}
    excluded = {k.lower() for k in EXCLUDED_CHANNELS}
    for ch in channels:
        name = ch.username
        if not _USERNAME_RE.fullmatch(name):
            errors.append(f"{name!r}: username sai dạng (không '@', 4-32 ký tự)")
        if ch.language not in LANGUAGES:
            errors.append(f"{name}: language {ch.language!r} ngoài {sorted(LANGUAGES)}")
        if not ch.reason.strip():
            errors.append(f"{name}: thiếu lý do")
        key = name.lower()
        if key in seen:
            errors.append(
                f"{name}: trùng với {seen[key]} (username không phân biệt hoa thường)"
            )
        seen[key] = name
        if key in excluded:
            errors.append(f"{name}: đang nằm trong EXCLUDED_CHANNELS")
    if errors:
        raise ValueError("Danh sách kênh sai: " + "; ".join(errors))


def active_usernames() -> list[str]:
    """Username các kênh DAG thu, giữ thứ tự trong file."""
    return [ch.username for ch in CHANNELS]


validate(CHANNELS)
