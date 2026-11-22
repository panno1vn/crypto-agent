"""
bot/logic.py

Quy tắc consent / theo dõi / chọn coin — hàm thuần, không DB, không Telegram,
để unit test được trên cloud. `user` là dòng bot_users (ORM BotUser hoặc
object có cùng tên thuộc tính) hoặc None khi chưa /start.
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Any, Optional

from bot.config import BOT_COINS
from data_pipeline.symbols import SymbolError, to_pair_symbol


def has_consent(user: Optional[Any], current_sha256: str) -> bool:
    """
    Đã đồng ý ĐÚNG văn bản điều khoản hiện hành. Đổi điều khoản (hash khác)
    → người đã đồng ý bản cũ phải /dongy lại: đồng ý là với một văn bản cụ
    thể, không phải với "bất cứ thứ gì bot hiển thị sau này".
    """
    return (
        user is not None
        and user.consent_at is not None
        and user.consent_text_sha256 == current_sha256
    )


def can_receive_push(user: Optional[Any], current_sha256: str) -> bool:
    return has_consent(user, current_sha256) and bool(user.subscribed)


class CoinArgError(ValueError):
    """Coin người dùng gõ không thuộc danh sách bot hỗ trợ."""


def parse_coin_arg(arg: str) -> str:
    """'btc' / 'BTC' / 'btcusdt' → 'BTCUSDT'; coin ngoài BOT_COINS → raise."""
    try:
        pair = to_pair_symbol(arg)
    except SymbolError as e:
        raise CoinArgError(str(e)) from e
    if pair not in BOT_COINS:
        names = ", ".join(c.removesuffix("USDT") for c in BOT_COINS)
        raise CoinArgError(f"Bot chỉ theo dõi: {names}. Bạn gõ: {arg!r}")
    return pair


# --------------------------------------------------------------------------
# Cơ chế người dùng (Pan chọn A+B+D 2026-11-21)
# --------------------------------------------------------------------------


def may_consent(user: Any, consented_users: int, cap: int) -> bool:
    """
    A — giới hạn số người. Người ĐÃ từng /dongy (bản điều khoản nào cũng được)
    luôn đồng ý lại được: đổi điều khoản không được đá người cũ ra khi đủ chỗ.
    Người mới chỉ vào khi số người từng đồng ý < cap.
    """
    return user.consent_at is not None or consented_users < cap


class FeedbackError(ValueError):
    """Góp ý rỗng hoặc quá dài — message là câu trả lời cho người dùng."""


def parse_feedback(message_text: Optional[str], max_chars: int) -> str:
    """
    '/gopy nội dung...' → 'nội dung...' (giữ xuống dòng; bỏ '/gopy' và
    '/gopy@tenbot'). Rỗng / quá dài → FeedbackError.
    """
    body = ""
    if message_text:
        parts = message_text.split(maxsplit=1)
        body = parts[1].strip() if len(parts) == 2 else ""
    if not body:
        raise FeedbackError(
            "Gõ góp ý ngay sau lệnh, ví dụ:\n/gopy Tín hiệu BTC sáng nay khó hiểu"
        )
    if len(body) > max_chars:
        raise FeedbackError(
            f"Góp ý dài {len(body)} ký tự, tối đa {max_chars}. "
            "Bạn chia thành nhiều lần gửi nhé."
        )
    return body


# Tên lưu vào bot_command_log. Lệnh lạ / tin nhắn thường → OTHER_COMMAND: không
# lưu chuỗi người dùng gõ (có thể chứa nội dung riêng tư).
KNOWN_COMMANDS = (
    "start",
    "dongy",
    "tinhieu",
    "theodoi",
    "ketqua",
    "cachhoatdong",
    "gopy",
)
OTHER_COMMAND = "khac"


def command_name(message_text: Optional[str]) -> str:
    """'/TinHieu@bot btc' → 'tinhieu'; không phải lệnh đã biết → 'khac'."""
    if not message_text or not message_text.startswith("/"):
        return OTHER_COMMAND
    name = message_text.split(maxsplit=1)[0][1:].split("@", 1)[0].lower()
    return name if name in KNOWN_COMMANDS else OTHER_COMMAND


def usage_user_hash(key: str, user_id: int) -> str:
    """
    HMAC-SHA256(key, str(user_id)) dạng hex — cột bot_command_log.user_hash.
    Cùng hàm dùng để XÓA theo yêu cầu (điều 8): tính lại từ id + khóa rồi
    DELETE theo user_hash (docker-compose.bot.yml ghi lệnh).
    """
    return hmac.new(
        key.encode("utf-8"), str(user_id).encode("ascii"), hashlib.sha256
    ).hexdigest()
