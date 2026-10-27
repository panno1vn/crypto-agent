"""
bot/texts.py: văn bản cố định của bot.

- /start gửi INTRO + DISCLAIMER trong MỘT tin (bot/app.py), các hằng còn lại
  cũng gửi nguyên văn (không qua fit_telegram) — Telegram giới hạn 4096 ký tự,
  đếm theo đơn vị UTF-16 (emoji ngoài BMP = 2). Vượt → Telegram trả lỗi, lệnh hỏng.
- Điều 7 của DISCLAIMER là cam kết "bot lưu gì": mỗi cột bot_users phải được
  nêu trong văn bản HOẶC nằm trong danh sách miễn kèm lý do. Thêm cột mà chưa
  quyết → test đỏ. (Sửa văn bản = hash đổi = người dùng phải /dongy lại.)
"""

from bot import texts
from bot.format import TELEGRAM_MAX_LEN
from data_pipeline.models import BotUser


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


# cột bot_users → cụm từ PHẢI có nguyên văn trong DISCLAIMER (điều 7)
DISCLOSED = {
    "telegram_user_id": "mã người dùng Telegram",
    "consent_at": "thời điểm bạn đồng ý",
    "consent_text_sha256": "mã nhận dạng bản điều khoản",
    "subscribed": "trạng thái theo dõi",
}
# Cột KHÔNG nêu riêng trong điều 7 — lý do ghi rõ. 2026-10-27: hai cột thời
# điểm kỹ thuật này CHƯA được nêu; Pan quyết có thêm vào khi sửa văn bản lần sau.
NOT_DISCLOSED = {
    "created_at": "lúc tạo dòng (lần /start đầu) — chưa nêu, chờ Pan",
    "updated_at": "lúc dòng đổi gần nhất — chưa nêu, chờ Pan",
}


def test_dieu_7_phu_moi_cot_bot_users():
    cols = {c.name for c in BotUser.__table__.columns}
    assert cols == set(DISCLOSED) | set(
        NOT_DISCLOSED
    ), "bot_users đổi cột: quyết nêu trong điều 7 (DISCLOSED) hay miễn (NOT_DISCLOSED)"
    for col, phrase in DISCLOSED.items():
        assert phrase in texts.DISCLAIMER, col
