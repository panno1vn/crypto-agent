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
from datetime import timedelta
from typing import Mapping
from urllib.parse import quote

from dotenv import load_dotenv

load_dotenv()

# Phải khớp agent/advisory_run.COINS (tests/unit/test_bot_format.py kiểm) —
# không import được agent/ ở đây.
BOT_COINS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT")

# Cơ chế người dùng (Pan chọn A+B+D 2026-11-21, D-2026-11-21c/d). Hằng trong
# code, không phải env: đổi là quyết định sản phẩm, đi qua commit + test.
# A — số người TỐI ĐA từng /dongy (tính mọi bản điều khoản: người cũ đồng ý
#     lại bản mới không bị chặn bởi giới hạn).
MAX_BETA_USERS = 50
# B — /gopy: độ dài tối đa (tin chuyển cho Pan phải vừa 1 tin Telegram) và số
#     góp ý / người / 24 giờ (chặn spam vào chat cảnh báo của Pan).
FEEDBACK_MAX_CHARS = 1000
FEEDBACK_MAX_PER_DAY = 5
FEEDBACK_WINDOW = timedelta(hours=24)
# openssl rand -hex 32 = 64 ký tự; 32 là sàn (khóa ngắn thì thử được).
USAGE_HASH_KEY_MIN_LEN = 32

REQUIRED_ENV = (
    "TELEGRAM_BOT_TOKEN",
    "BOT_STRATEGY_VERSION",
    # /gopy chuyển góp ý sang bot cảnh báo (cùng bot với Airflow, chỉ GỬI —
    # không long-poll nên dùng chung token không bị Conflict).
    "ALERT_BOT_TOKEN",
    "ALERT_CHAT_ID",
    # Khóa HMAC băm user id trong bot_command_log (models.BotCommandLog). Giữ
    # kín như mật khẩu; ĐỔI khóa = mọi người thành "người mới" trong số đếm.
    "BOT_USAGE_HASH_KEY",
    # Telegram user id được dùng lệnh trader /vi_ds, /autotrade, /laiLo (file 19
    # §6, D1: chỉ Pan). Danh sách số cách nhau bằng dấu phẩy, không rỗng.
    "TRADER_ALLOWED_TG_IDS",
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
    alert_token: str
    alert_chat_id: int
    usage_hash_key: str
    trader_admin_ids: frozenset[int]

    def __repr__(self) -> str:  # không bao giờ in token / mật khẩu ra log
        return f"BotSettings(strategy_version={self.strategy_version!r})"


def load_settings(env: Mapping[str, str] = os.environ) -> BotSettings:
    values = {k: (env.get(k) or "").strip() for k in REQUIRED_ENV}
    missing = [k for k, v in values.items() if not v]
    if missing:
        raise BotConfigError(f"Thiếu env bắt buộc của bot: {', '.join(missing)}")
    if not values["POSTGRES_PORT"].isdigit():
        raise BotConfigError("POSTGRES_PORT phải là số")
    if len(values["BOT_USAGE_HASH_KEY"]) < USAGE_HASH_KEY_MIN_LEN:
        raise BotConfigError(
            f"BOT_USAGE_HASH_KEY phải dài ≥ {USAGE_HASH_KEY_MIN_LEN} ký tự "
            "(tạo bằng: openssl rand -hex 32)"
        )
    try:
        alert_chat_id = int(values["ALERT_CHAT_ID"])  # chat nhóm có dấu "-"
    except ValueError:
        raise BotConfigError("ALERT_CHAT_ID phải là số nguyên") from None
    trader_admin_ids = parse_tg_ids(values["TRADER_ALLOWED_TG_IDS"])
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
        alert_token=values["ALERT_BOT_TOKEN"],
        alert_chat_id=alert_chat_id,
        usage_hash_key=values["BOT_USAGE_HASH_KEY"],
        trader_admin_ids=trader_admin_ids,
    )


def parse_tg_ids(raw: str) -> frozenset[int]:
    """'123, 456' → {123, 456}. Id người dùng Telegram luôn dương (id âm là
    nhóm/kênh: lệnh quản trị chỉ chạy trong chat riêng). Sai → raise, không bỏ
    qua phần tử lỗi (bỏ qua im lặng = có thể khoá luôn Pan ngoài mà không biết)."""
    ids = set()
    for part in raw.split(","):
        p = part.strip()
        if not p.isdigit() or int(p) == 0:
            raise BotConfigError(
                "TRADER_ALLOWED_TG_IDS phải là các user id Telegram (số dương) "
                "cách nhau bằng dấu phẩy"
            )
        ids.add(int(p))
    return frozenset(ids)
