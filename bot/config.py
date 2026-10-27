"""
bot/config.py

Cấu hình bot Telegram (docs/MVP_DESIGN.md §3.6). Mọi biến đều BẮT BUỘC:
thiếu → raise lúc khởi động, liệt kê đủ tên biến (luật "fail loudly").

Bot chạy container RIÊNG (requirements-bot.txt, không torch) nên KHÔNG import
agent/ hay rag/ (kéo torch / sentence-transformers). DSN Postgres dựng ở đây
chứ không qua rag.config.get_db_dsn vì lý do đó.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping
from urllib.parse import quote

from dotenv import load_dotenv

load_dotenv()

# Phải khớp agent/advisory_run.COINS (tests/unit/test_bot_format.py kiểm) —
# không import được agent/ ở đây.
BOT_COINS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT")

REQUIRED_ENV = (
    "TELEGRAM_BOT_TOKEN",
    "BOT_STRATEGY_VERSION",
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "POSTGRES_HOST",
    "POSTGRES_PORT",
    "POSTGRES_DB",
)


class BotConfigError(RuntimeError):
    """Thiếu / sai biến môi trường bắt buộc của bot."""


@dataclass(frozen=True)
class BotSettings:
    token: str
    strategy_version: str
    db_dsn: str  # postgresql+asyncpg://...

    def __repr__(self) -> str:  # không bao giờ in token / mật khẩu ra log
        return f"BotSettings(strategy_version={self.strategy_version!r})"


def load_settings(env: Mapping[str, str] = os.environ) -> BotSettings:
    values = {k: (env.get(k) or "").strip() for k in REQUIRED_ENV}
    missing = [k for k, v in values.items() if not v]
    if missing:
        raise BotConfigError(f"Thiếu env bắt buộc của bot: {', '.join(missing)}")
    if not values["POSTGRES_PORT"].isdigit():
        raise BotConfigError("POSTGRES_PORT phải là số")
    dsn = (
        "postgresql+asyncpg://"
        f"{quote(values['POSTGRES_USER'], safe='')}"
        f":{quote(values['POSTGRES_PASSWORD'], safe='')}"
        f"@{values['POSTGRES_HOST']}:{values['POSTGRES_PORT']}"
        f"/{values['POSTGRES_DB']}"
    )
    return BotSettings(
        token=values["TELEGRAM_BOT_TOKEN"],
        strategy_version=values["BOT_STRATEGY_VERSION"],
        db_dsn=dsn,
    )
