"""
bot/logic.py

Quy tắc consent / theo dõi / chọn coin — hàm thuần, không DB, không Telegram,
để unit test được trên cloud. `user` là dòng bot_users (ORM BotUser hoặc
object có cùng tên thuộc tính) hoặc None khi chưa /start.
"""

from __future__ import annotations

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
