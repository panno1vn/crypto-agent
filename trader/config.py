"""
trader/config.py

Cấu hình tiến trình trader. Mọi biến BẮT BUỘC, thiếu/sai → TraderConfigError lúc
khởi động, nêu đủ tên biến (luật fail loudly, file 19 §8).

- BOT_STRATEGY_VERSION: dùng CHUNG biến với bot, vì trader phải trade đúng
  những tín hiệu người dùng được gửi (bộ lọc của bot/push.py). Hai biến riêng
  thì có ngày lệch nhau mà không ai thấy.
- TRADER_KEY_ENC_KEY: khoá Fernet giải mã key ví (trader/crypto.py).
- POSTGRES_*: qua rag.config.get_db_dsn (nguồn DSN duy nhất của repo).
- ALERT_CHANNEL (+ ALERT_BOT_TOKEN/ALERT_CHAT_ID khi telegram): kiểm bằng
  agent.alerting.alert_config ngay lúc khởi động, không đợi lần cảnh báo đầu.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()

from sqlalchemy.engine import make_url  # noqa: E402

from agent.alerting import alert_config  # noqa: E402
from rag.config import get_db_dsn  # noqa: E402
from trader.crypto import make_fernet  # noqa: E402

REQUIRED_ENV = ("BOT_STRATEGY_VERSION", "TRADER_KEY_ENC_KEY")


class TraderConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class TraderSettings:
    strategy_version: str
    db_dsn: str  # postgresql+asyncpg://…
    enc_key: str

    def __repr__(self) -> str:  # không in khoá / mật khẩu ra log
        return f"TraderSettings(strategy_version={self.strategy_version!r})"


def load_settings() -> TraderSettings:
    """Đọc os.environ (alert_config, get_db_dsn cũng đọc đó)."""
    values = {k: (os.environ.get(k) or "").strip() for k in REQUIRED_ENV}
    missing = [k for k, v in values.items() if not v]
    if missing:
        raise TraderConfigError(f"Thiếu env bắt buộc của trader: {', '.join(missing)}")
    try:
        make_fernet(values["TRADER_KEY_ENC_KEY"])
        alert_config()
        dsn = get_db_dsn()
    except (ValueError, RuntimeError) as e:
        raise TraderConfigError(str(e)) from None
    url = make_url(dsn).set(drivername="postgresql+asyncpg")
    return TraderSettings(
        strategy_version=values["BOT_STRATEGY_VERSION"],
        db_dsn=url.render_as_string(hide_password=False),
        enc_key=values["TRADER_KEY_ENC_KEY"],
    )
