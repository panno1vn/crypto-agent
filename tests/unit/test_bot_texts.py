"""
bot/texts.py: văn bản cố định của bot.

- /start gửi INTRO + DISCLAIMER trong MỘT tin (bot/app.py), các hằng còn lại
  cũng gửi nguyên văn (không qua fit_telegram) — Telegram giới hạn 4096 ký tự,
  đếm theo đơn vị UTF-16 (emoji ngoài BMP = 2). Vượt → Telegram trả lỗi, lệnh hỏng.
- Điều 7 của DISCLAIMER là cam kết "bot lưu gì": mỗi cột của bot_users,
  bot_feedback, bot_command_log phải được nêu trong văn bản. Thêm cột mà chưa
  sửa điều 7 → test đỏ. (Sửa văn bản = hash đổi = người dùng phải /dongy lại.)
"""

import pytest

from bot import texts
from bot.app import COMMANDS_HINT
from bot.config import FEEDBACK_MAX_PER_DAY, MAX_BETA_USERS
from bot.format import TELEGRAM_MAX_LEN
from bot.logic import KNOWN_COMMANDS
from data_pipeline.models import BotCommandLog, BotFeedback, BotUser


def tg_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def test_tin_start_va_moi_hang_van_ban_vua_mot_tin_telegram():
    assert tg_len(texts.INTRO + "\n\n" + texts.DISCLAIMER) <= TELEGRAM_MAX_LEN
    consts = {
        k: v for k, v in vars(texts).items() if k.isupper() and isinstance(v, str)
    }
    assert "DISCLAIMER" in consts and len(consts) >= 5  # không lặng lẽ kiểm 0 hằng
    for name, value in consts.items():
        assert tg_len(value) <= TELEGRAM_MAX_LEN, name


def test_tg_len_dem_emoji_la_hai():
    assert tg_len("🔔") == 2 and len("🔔") == 1
    assert tg_len("Điều khoản") == len("Điều khoản")


# cột → cụm từ PHẢI có nguyên văn trong DISCLAIMER (điều 7). Mọi bảng chứa
# dữ liệu gắn với người dùng hoặc hành vi của họ đều phải phủ ở đây.
DISCLOSED = {
    "bot_users": {
        "telegram_user_id": "mã người dùng Telegram",
        "consent_at": "thời điểm bạn đồng ý",
        "consent_text_sha256": "mã nhận dạng bản điều khoản",
        "subscribed": "trạng thái theo dõi",
        # 2026-11-21: nêu khi sửa văn bản lần này (trước đó để "chờ Pan")
        "created_at": "thời điểm bạn bắt đầu dùng bot",
        "updated_at": "lần cập nhật gần nhất",
    },
    "bot_feedback": {
        "telegram_user_id": "mã người dùng Telegram",
        "text": "nội dung góp ý bạn gửi bằng /gopy",
        "created_at": "kèm thời điểm gửi",
        "forwarded_at": "góp ý được chuyển cho Pan đọc",
        "id": "không kèm mã người dùng",  # id góp ý là thứ Pan nhận được
    },
    "bot_command_log": {
        "command": "bot ghi tên lệnh",
        "created_at": "thời điểm và một mã băm",
        "user_hash": "mã băm một chiều từ mã người dùng của bạn",
        "id": "Mỗi lần bạn dùng lệnh",
    },
}


@pytest.mark.parametrize("model", [BotUser, BotFeedback, BotCommandLog])
def test_dieu_7_phu_moi_cot_bang_nguoi_dung(model):
    table = model.__tablename__
    cols = {c.name for c in model.__table__.columns}
    assert cols == set(
        DISCLOSED[table]
    ), f"{table} đổi cột: phải nêu trong điều 7 DISCLAIMER (= người dùng /dongy lại)"
    for col, phrase in DISCLOSED[table].items():
        assert phrase in texts.DISCLAIMER, (table, col)


def test_dieu_khoan_neu_dung_gioi_han_nguoi_dung():
    assert f"tối đa {MAX_BETA_USERS} người" in texts.DISCLAIMER
    assert str(MAX_BETA_USERS) in texts.BETA_FULL
    assert str(FEEDBACK_MAX_PER_DAY) in texts.FEEDBACK_LIMIT


def test_danh_sach_lenh_cho_nguoi_dung_co_du_lenh():
    for name in KNOWN_COMMANDS:
        if name in ("start", "dongy"):  # HOW_IT_WORKS dành cho người đã vào
            continue
        assert f"/{name}" in texts.HOW_IT_WORKS, name
        assert f"/{name}" in COMMANDS_HINT, name
