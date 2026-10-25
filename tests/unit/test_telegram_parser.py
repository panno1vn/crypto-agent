from datetime import datetime, timezone

import pytest

from data_pipeline.telegram.historical_scraper import (
    TelegramMessage,
    detect_language,
    extract_coins,
)

# ---------------------------------------------------------------------------
# Group 1: extract_coins — 3 tests
# ---------------------------------------------------------------------------


def test_extract_coins_btc():
    """Kiểm tra bóc tách 1 coin chuẩn xác."""
    text = "Thị trường hôm nay chứng kiến BTC tăng mạnh."
    coins = extract_coins(text)
    assert "BTC" in coins
    assert len(coins) == 1


def test_extract_coins_multiple():
    """
    Bóc tách nhiều coin cùng lúc, không phân biệt hoa thường.

    'btc' và 'Eth' phải được normalize thành 'BTC' và 'ETH'.
    Đây là edge case quan trọng vì user thường gõ chữ thường.
    """
    text = "Cá voi đang gom btc và Eth liên tục."
    coins = extract_coins(text)
    assert "BTC" in coins
    assert "ETH" in coins
    assert len(coins) == 2


def test_extract_coins_no_match():
    """Không có coin nào trong danh sách CRYPTO_ENTITIES → trả về list rỗng."""
    text = "Tin tức bình thường không có đồng tiền ảo nào."
    coins = extract_coins(text)
    assert coins == []


# Nợ #16 (2026-10-24): bản cũ so CHUỖI CON (`coin in text.upper()`), bỏ sót
# "Bitcoin" (2294/5744 tin) và gắn nhầm "WHETHER"→ETH, "SOLD"→SOL (~1/3 tag
# ETH/SOL). Mọi ca dưới đây lấy từ tin thật trong telegram_messages.
@pytest.mark.parametrize(
    "text, expected",
    [
        # Bỏ sót: tên đầy đủ, không có ticker
        ("Bitcoin củng cố sau khi giảm 3% khi nỗi lo về AI", ["BTC"]),
        ("Ripple Escrow wallet transferred to Ripple", ["XRP"]),
        ("SEC APPROVES FIRST 3X BITCOIN & ETHER ETPs", ["BTC", "ETH"]),
        ("Solana và Cardano cùng tăng", ["SOL", "ADA"]),
        ("Binance Coin (BNB) bốc hơi 25%", ["BNB"]),
        ("Chainlink xBridge cho phép chuyển tài sản", ["LINK"]),
        # Gắn nhầm: ticker nằm trong từ khác
        ("become a major test of whether prediction markets", []),
        ("Tether đạt lợi nhuận kỷ lục", []),
        ("Bộ trưởng Quốc phòng Mỹ Hegseth: tối nay", []),
        ("Add AML and ETHICS compliance", []),
        ("CEO Goldman Sachs Solomon: kinh tế Mỹ", []),
        ("company director reportedly sold nearly $1.3M", []),
        ("Ngân hàng trung ương Canada giữ lãi suất", []),
        ("Community call tối nay", []),
        # Từ trùng ticker nhưng không phải coin
        ("CEO OpenAI phát động thử thách tạo Sol GPT-5.6", []),
        ("Đọc tại đây: [LINK BÀI](https://x.com/abc)", []),
        ("Bitcoin Cash (BCH) và Bitcoin SV tăng", []),
        ("Binance thông báo niêm yết token mới", []),
        ("Hầu hết các altcoin đang tron giai đoạn phân phối", []),  # "trong" gõ thiếu g
        ("Airbnb dự kiến doanh thu quý 3", []),
        # Bí danh viết dính / hệ sinh thái
        ("stock built on #BNBChain", ["BNB"]),
        ("emergency XRPL 3.4.1 patch", ["XRP"]),
        ("Tron lập quỹ tài trợ $100M", ["TRX"]),
        # Dạng ticker hợp lệ
        ("$ETH breaks out", ["ETH"]),
        ("bullish #SOL ở giá 22u", ["SOL"]),
        ("ETH/USDT long 10x", ["ETH"]),
        ("SOL đã giảm xuống dưới 80 USDT", ["SOL"]),
        ("#2 Short LINK USDT (20x- 30x)", ["LINK"]),
        ("Thena là sàn trên BNB Chain", ["BNB"]),
        ("huge crypto holdings in bitcoin-eth-sol-mstr", ["BTC", "ETH", "SOL"]),
    ],
)
def test_extract_coins_ranh_gioi_tu_va_bi_danh(text, expected):
    assert extract_coins(text) == expected


def test_extract_coins_theo_thu_tu_crypto_entities_khong_trung():
    # Thứ tự cố định + không trùng: coins_mentioned so sánh được giữa 2 lần
    # gắn tag (script re-tag dựa vào phép so sánh này).
    assert extract_coins("eth Bitcoin BTC ETH btc") == ["BTC", "ETH"]


# ---------------------------------------------------------------------------
# Group 2: TelegramMessage Pydantic schema — 2 tests
# ---------------------------------------------------------------------------


def test_parse_valid_message():
    """Schema khởi tạo thành công với tin nhắn hợp lệ."""
    msg = TelegramMessage(
        id=999,
        channel_name="whale_alert",
        message_text="Tin tức phân tích thị trường rất chi tiết và dài đủ tiêu chuẩn.",
        language="vi",
        views=1500,
        forwards=20,
        created_at=datetime.now(timezone.utc),
        coins_mentioned=["BTC"],
    )
    assert msg.id == 999
    assert msg.channel_name == "whale_alert"
    assert msg.views == 1500


def test_skip_short_message():
    """
    Schema ném ValueError nếu message_text < 10 ký tự.

    Validator 'text_not_too_short' trong TelegramMessage phải bắt case này.
    """
    with pytest.raises(ValueError, match="Message too short"):
        TelegramMessage(
            id=1000,
            channel_name="whale_alert",
            message_text="Quá ngắn",  # 8 ký tự — dưới ngưỡng 10
            created_at=datetime.now(timezone.utc),
        )


# ---------------------------------------------------------------------------
# Group 3: detect_language — 2 tests (bổ sung)
# ---------------------------------------------------------------------------


def test_detect_language_vietnamese():
    """
    Câu tiếng Việt đủ dài phải được detect là 'vi'.

    Dùng câu có từ thuần Việt rõ ràng để langdetect không nhầm.
    """
    text = "Thị trường tiền điện tử hôm nay biến động mạnh với Bitcoin tăng vọt."
    result = detect_language(text)
    assert result == "vi"


def test_detect_language_too_short():
    """
    Text < 20 ký tự → trả về None (không thể detect chính xác).

    Quan trọng vì downstream NLP pipeline sẽ skip message có language=None.
    """
    assert detect_language("BTC") is None
    assert detect_language("") is None
    assert detect_language(None) is None
