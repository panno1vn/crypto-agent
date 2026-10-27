"""
bot/texts.py

Văn bản cố định của bot. DISCLAIMER là văn bản người dùng ĐỒNG Ý bằng /dongy:
bot_users.consent_text_sha256 = sha256(DISCLAIMER) — đổi một ký tự là hash
khác, người đã đồng ý bản cũ phải đồng ý lại (bot/logic.py::has_consent).
"""

from __future__ import annotations

import hashlib

INTRO = (
    "Xin chào! Đây là bot thử nghiệm (closed beta, miễn phí) của dự án "
    "crypto-agent: mỗi giờ hệ thống tính tín hiệu cho 5 coin (BTC, ETH, SOL, "
    "BNB, XRP) từ phân tích kỹ thuật + tin Telegram, ghi vào một sổ không sửa "
    "được, rồi giải thích bằng tiếng Việt.\n\n"
    "Trước khi nhận tín hiệu, hãy đọc kỹ điều khoản dưới đây."
)

DISCLAIMER = (
    "ĐIỀU KHOẢN SỬ DỤNG (phiên bản 2026-10-27)\n"
    "1. Đây là dự án học tập cá nhân của Pan, đang thử nghiệm kín, miễn "
    "phí. KHÔNG phải dịch vụ tư vấn đầu tư. Mọi nội dung bot gửi KHÔNG phải "
    "lời khuyên đầu tư, mua hay bán.\n"
    "2. Bot không giữ tiền, không giao dịch thay bạn, không bao giờ hỏi mật "
    "khẩu, khóa API, cụm từ khôi phục (seed phrase) hay ví của bạn. Ai nhân "
    "danh bot hỏi những thứ đó là lừa đảo.\n"
    "3. Tín hiệu do thuật toán tạo ra và có thể sai. Kết quả quá khứ (kể cả "
    "số âm, xem /ketqua) không bảo đảm kết quả tương lai. Trong kiểm thử "
    "trên dữ liệu lịch sử, chiến lược hiện tại có kết quả kém hơn việc mua "
    "và giữ.\n"
    "4. Giá vào lệnh là giá đóng cửa của nến 1 giờ gần nhất đã đóng lúc tính "
    "tín hiệu; khi bạn đọc tin, giá thị trường đã khác.\n"
    "5. Tín hiệu có thể đến trễ, bị thiếu hoặc không đến (máy chủ hay mạng "
    "lỗi). Bot có thể tạm dừng hoặc ngừng hẳn mà không báo trước. Bot không "
    "theo dõi lệnh đang mở của bạn.\n"
    "6. Tiền mã hóa biến động rất mạnh, bạn có thể mất toàn bộ số tiền đã bỏ "
    "vào. Bạn tự chịu trách nhiệm với mọi quyết định của mình.\n"
    "7. Bot lưu: mã người dùng Telegram, thời điểm bạn đồng ý, mã nhận dạng "
    "bản điều khoản bạn đã đồng ý, và trạng thái theo dõi. Bot không lưu nội "
    "dung tin nhắn của bạn. Nhật ký lỗi kỹ thuật có thể ghi mã người dùng "
    "khi gửi tin cho bạn bị lỗi. Dữ liệu không được chia sẻ hay bán cho ai.\n"
    "8. Ngừng nhận tin: gõ /theodoi để tắt. Xóa dữ liệu: nhắn @PanprovipPtit, "
    "dữ liệu được xóa trong vòng 7 ngày.\n"
    "9. Điều khoản có thể thay đổi. Khi đổi, bạn cần đọc và đồng ý lại "
    "(/start rồi /dongy) mới nhận tiếp tín hiệu.\n"
    "10. Bạn xác nhận đã đủ 18 tuổi.\n\n"
    "Gõ /dongy nếu bạn đã đọc và đồng ý."
)


def disclaimer_sha256(text: str = DISCLAIMER) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


HOW_IT_WORKS = (
    "CÁCH HOẠT ĐỘNG\n"
    "• Mỗi giờ (sau khi nến 1 giờ đóng), hệ thống tính tín hiệu cho 5 coin: "
    "điểm kỹ thuật (nhiều khung thời gian) kết hợp cảm xúc tin Telegram. "
    "Hướng (mua/bán/đứng ngoài), điểm tin cậy và bảng giá vào lệnh / cắt lỗ "
    "/ chốt lời đều do CODE tính, rồi ghi vào sổ tín hiệu TRƯỚC khi mô hình "
    "ngôn ngữ (LLM) viết lời giải thích.\n"
    "• LLM chỉ giải thích; nó không thấy giá và không đổi được tín hiệu. Bảng "
    "giá bot hiển thị lấy thẳng từ sổ, không lấy từ lời giải thích.\n"
    "• Sổ tín hiệu chỉ thêm, không sửa/xóa được; mỗi ngày hệ thống tính một "
    "mã băm nối chuỗi của sổ để ai cũng kiểm được là không có dòng nào bị "
    "sửa về sau.\n"
    "• Sau 72 giờ, mỗi tín hiệu có lệnh được chấm tự động: chạm chốt lời, "
    "chạm cắt lỗ, hay hết hạn. Nếu cùng một nến chạm cả hai, tính là cắt lỗ. "
    "Kết quả (kể cả lỗ) xem bằng /ketqua.\n"
    "• Điểm tin cậy là điểm 0-1 của thuật toán, KHÔNG phải xác suất thắng.\n\n"
    "Lệnh: /tinhieu [coin] · /theodoi · /ketqua · /cachhoatdong"
)

NEED_START = "Bạn chưa đọc điều khoản. Gõ /start để đọc trước, rồi /dongy."
NEED_CONSENT = (
    "Bạn cần đồng ý điều khoản trước khi nhận tín hiệu. Gõ /start để đọc, "
    "rồi /dongy."
)
CONSENT_OK = (
    "Đã ghi nhận bạn đồng ý điều khoản. Gõ /tinhieu để xem tín hiệu mới nhất, "
    "/theodoi để nhận tin khi có tín hiệu vào lệnh."
)
SUBSCRIBED_ON = (
    "Đã BẬT nhận tin: bot sẽ nhắn khi có tín hiệu vào lệnh. Gõ /theodoi lần "
    "nữa để tắt."
)
SUBSCRIBED_OFF = "Đã TẮT nhận tin. Gõ /theodoi để bật lại."
