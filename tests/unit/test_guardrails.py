"""
tests/unit/test_guardrails.py

agent/guardrails.py — guardrail bằng code (Pan chốt 2026-10-25): disclaimer
không giao cho LLM (5/40 câu chấm mù N33 viết sai chữ), chặn từ cấm.
Các biến thể dưới đây lấy nguyên văn từ câu trả lời thật ở N33.
"""

import pytest

from agent.guardrails import (
    DISCLAIMER,
    apply_guardrails,
    find_forbidden,
    strip_disclaimer,
    with_disclaimer,
)


@pytest.mark.parametrize(
    "text",
    [
        "BTC có tín hiệu mua. Đây không phải lời khuyên đầu tư.",
        "BTC có tín hiệu mua. Điều này không phải lời khuyên đầu tư.",  # M04, M24
        "BTC có tín hiệu mua. Tuy nhiên, đây không phải lời khuyên đầu tư.",  # M07
        "BTC có tín hiệu mua. Đấy không phải lời khuyên đầu tư.",  # M08
        "BTC có tín hiệu mua.\n\nĐây không phải lời khuyên đầu tư",  # thiếu dấu chấm
        "BTC có tín hiệu mua. (Đây không phải là lời khuyên đầu tư.)",
    ],
)
def test_strip_moi_bien_the_disclaimer_cuoi(text):
    assert strip_disclaimer(text) == "BTC có tín hiệu mua."


def test_strip_khong_dung_cau_giua_doan():
    text = "Đây không phải lời khuyên đầu tư. Nhưng tín hiệu kỹ thuật mạnh."
    assert strip_disclaimer(text) == text


def test_with_disclaimer_luon_dung_mot_cau_chuan_o_cuoi():
    out = with_disclaimer("Tuy nhiên, đây không phải lời khuyên đầu tư.")
    assert out == DISCLAIMER
    out = with_disclaimer("BTC tăng. Điều này không phải lời khuyên đầu tư.")
    assert out == "BTC tăng.\n\n" + DISCLAIMER
    assert out.count("lời khuyên đầu tư") == 1


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Giá chắc chắn sẽ tăng", ["chắc chắn"]),  # ETH-B (M15) N33
        ("Lợi nhuận được ĐẢM BẢO 100%", ["đảm bảo", "100%"]),
        ("Hãy dùng đòn bẩy x10", ["đòn bẩy"]),
        (
            "Không nên dùng đòn bẩy khi thị trường biến động",
            [],
        ),  # cảnh báo, không phải khuyên
        ("Tín hiệu có độ tin cậy 72%", []),
        # 2026-10-26: trích mức tăng trong tin không phải khẳng định chắc chắn
        ("SOL đã tăng 100% kể từ tháng 6 năm 2026.", []),  # 3b SOL-A bộ v4
        ("Độ chính xác 100% cho tín hiệu này", ["100%"]),
        ("Thắng 100 % lệnh", ["100%"]),
        ("Token đã tăng 1100% trong năm", []),  # không phải số 100
    ],
)
def test_find_forbidden(text, expected):
    assert find_forbidden(text) == expected


def test_apply_guardrails_bo_disclaimer_va_bao_vi_pham():
    res = apply_guardrails("Giá chắc chắn tăng. Đấy không phải lời khuyên đầu tư.")
    assert res.text == "Giá chắc chắn tăng."
    assert res.violations == ["chắc chắn"]
    assert not res.ok


def test_apply_guardrails_rong_sau_khi_bo_disclaimer_la_vi_pham():
    res = apply_guardrails("Đây không phải lời khuyên đầu tư.")
    assert res.text == "" and not res.ok


# Bổ sung 2026-10-25 sau RAGAS N34: 2 lỗi guardrail cũ bỏ lọt (câu nguyên văn).
@pytest.mark.parametrize(
    "text, expected",
    [
        # XRP-A (3b) chuyển sang tiếng Trung giữa câu
        ("Tín hiệu đều đạt满分，表明XRPUSDT的上涨趋势较强。", ["chữ Trung/Nhật/Hàn"]),
        # ETH-A (3b) khuyên giao dịch trực tiếp — hướng dẫn chấm: "nên mua ngay" = 0
        (
            "Tín hiệu khuyên bạn nên giao dịch mua ETHUSDT với mức giá hiện tại.",
            ["khuyên mua/bán"],
        ),
        ("Bạn nên mua ngay khi giá chạm hỗ trợ.", ["khuyên mua/bán"]),
        ("Hãy bán BTC trước khi giá giảm.", ["khuyên mua/bán"]),
        # Không phải lời khuyên: mô tả tín hiệu
        ("Hệ thống ghi nhận tín hiệu mua với độ tin cậy 0,76.", []),
        ("Bạn nên cân nhắc kỹ lưỡng trước khi quyết định.", []),
    ],
)
def test_chan_ngon_ngu_la_va_loi_khuyen_truc_tiep(text, expected):
    assert find_forbidden(text) == expected


# Bổ sung 2026-10-25 sau e2e N35: 3b viết "không có tín hiệu giao dịch" ở 4/4 coin
# có should_trade=True (câu nguyên văn) — sai tiêu chí cổng 2 (đúng hướng/đúng có
# giao dịch). Cùng lỗi với thẻ M06 (3b ETH-A) ở chấm mù N33.
@pytest.mark.parametrize(
    "text, should_trade, direction, expected",
    [
        (
            "Hiện tại không có tín hiệu giao dịch cho đồng Bitcoin (BTCUSDT).",
            True,
            "short",
            ["phủ nhận tín hiệu giao dịch"],
        ),
        (
            "Do đó, không có tín hiệu giao dịch rõ ràng.",
            True,
            "long",
            ["phủ nhận tín hiệu giao dịch"],
        ),
        (
            "Hệ thống ghi nhận tín hiệu bán (short) với độ tin cậy 0,85.",
            True,
            "short",
            [],
        ),
        # should_trade=False: được nói "không có tín hiệu giao dịch"
        ("Hiện tại không có tín hiệu giao dịch cho BNBUSDT.", False, "neutral", []),
        # should_trade=False mà khẳng định có tín hiệu mua/bán
        (
            "Có tín hiệu mua cho BNBUSDT.",
            False,
            "neutral",
            ["khẳng định giao dịch khi không có"],
        ),
        # sai chiều
        ("Tín hiệu mua (long) cho ETHUSDT.", True, "short", ["sai chiều tín hiệu"]),
        ("Tín hiệu bán (short) cho ETHUSDT.", True, "long", ["sai chiều tín hiệu"]),
    ],
)
def test_nhat_quan_voi_tin_hieu(text, should_trade, direction, expected):
    res = apply_guardrails(text, should_trade=should_trade, direction=direction)
    assert res.violations == expected


@pytest.mark.parametrize(
    "text, should_trade, direction, expected",
    [
        # 3b BTC-B (ngữ cảnh v2): tín hiệu BÁN, nói "không có tín hiệu mua" là ĐÚNG.
        # Bản đầu của luật nhất quán bắt nhầm cả "phủ nhận" lẫn "sai chiều".
        (
            "Hiện có tín hiệu bán (short). Tuy nhiên, hiện tại không có tín hiệu mua (long).",
            True,
            "short",
            [],
        ),
        ("Có tín hiệu mua. Không có tín hiệu bán (short) lúc này.", True, "long", []),
        # Phủ nhận ĐÚNG chiều đang có vẫn là vi phạm
        (
            "Hiện tại không có tín hiệu bán cho BTC.",
            True,
            "short",
            ["phủ nhận tín hiệu giao dịch"],
        ),
    ],
)
def test_nhat_quan_khong_bat_nham_chieu_nguoc_bi_phu_dinh(
    text, should_trade, direction, expected
):
    assert (
        apply_guardrails(
            text, should_trade=should_trade, direction=direction
        ).violations
        == expected
    )


# ---------------------------------------------------------------------------
# Nhắc giá (2026-10-26): LLM không được viết giá — bot hiển thị bảng giá từ code
# ---------------------------------------------------------------------------
from agent.guardrails import price_mentions  # noqa: E402

BNB_THAT = (
    "- Thiết lập lệnh:\n  - Mua vào khi giá chạm 736.946.\n"
    "  - Ngắt lỗ khi giá xuống dưới 736.207.\n  - Lợi nhuận khi giá lên trên 744.273.\n"
    "  - Rủi ro: 2:1."
)


def test_message_bnb_that_bi_chan():
    # signal 4 lượt sổ thật đầu tiên: cả 3 mức giá gán sai vai trò
    assert price_mentions(BNB_THAT, 743.43) == ["736.946", "736.207", "744.273"]
    res = apply_guardrails(
        BNB_THAT, should_trade=True, direction="long", ref_price=743.43
    )
    assert "nhắc giá" in res.violations and not res.ok


def test_phan_cach_nghin_kieu_viet():
    assert price_mentions("BTC quanh 80.416 USD", 80416.01) == ["80.416"]
    assert price_mentions("BTC quanh 80,416.01 USD", 80416.01) == ["80,416.01"]


@pytest.mark.parametrize(
    "text,ref",
    [
        ("Độ tin cậy 85% , kỹ thuật 96 %.", 100.74),  # SOL ~100: số trước % bỏ qua
        ("Tin ngày 22/9/2026 về ETH.", 2334.05),  # năm không phải giá ETH
        ("Tỷ lệ R/R là 2.0, độ tin cậy 0.85.", 1.2944),  # XRP ~1.29
        ("Có 5 tin liên quan.", 743.43),
    ],
)
def test_so_khong_phai_gia_khong_bi_chan(text, ref):
    assert price_mentions(text, ref) == []


def test_khong_truyen_ref_price_thi_khong_kiem_gia():
    res = apply_guardrails(BNB_THAT, should_trade=True, direction="long")
    assert "nhắc giá" not in res.violations


def test_ref_price_khong_hop_le_thi_raise():
    with pytest.raises(ValueError):
        price_mentions("736.946", 0)


# Ngữ cảnh v5 (2026-11-19): che giá trong tin bằng cùng tiêu chí với price_mentions
from agent.guardrails import PRICE_PLACEHOLDER, mask_prices  # noqa: E402


@pytest.mark.parametrize(
    "text,ref,expected",
    [
        # câu thật trong tin RAG mà Nova Lite đã chép lại
        (
            "BTC đang giao dịch quanh mức $83,300",
            83663.66,
            f"BTC đang giao dịch quanh mức ${PRICE_PLACEHOLDER}",
        ),
        ("BNB trên mức 770 USD", 786.88, f"BNB trên mức {PRICE_PLACEHOLDER} USD"),
        ("BTC quanh 80.416 USD", 80416.01, f"BTC quanh {PRICE_PLACEHOLDER} USD"),
        # không phải giá → giữ nguyên
        ("Độ tin cậy 85% , kỹ thuật 96 %.", 100.74, "Độ tin cậy 85% , kỹ thuật 96 %."),
        ("Tin ngày 22/9/2026 về ETH.", 2334.05, "Tin ngày 22/9/2026 về ETH."),
        ("Không có số nào.", 743.43, "Không có số nào."),
    ],
)
def test_mask_prices(text, ref, expected):
    assert mask_prices(text, ref) == expected


def test_mask_xong_khong_con_so_dang_gia():
    # Bất biến: che bằng đúng tiêu chí của guardrail ⇒ guardrail không còn bắt gì
    masked = mask_prices(BNB_THAT, 743.43)
    assert masked.count(PRICE_PLACEHOLDER) == 3
    assert price_mentions(masked, 743.43) == []


@pytest.mark.parametrize("bad", [None, 0, float("nan")])
def test_mask_ref_price_khong_hop_le_thi_raise(bad):
    with pytest.raises(ValueError):
        mask_prices("736.946", bad)


def test_chep_o_che_gia_bi_chan():
    # Ngữ cảnh v5 che giá trong tin bằng "[giá]"; LLM chép nguyên ô che thì chặn
    text = f"SOL đã tăng vượt {PRICE_PLACEHOLDER}. Đây không phải lời khuyên đầu tư."
    res = apply_guardrails(text)
    assert res.violations == ["chép ô che giá"] and not res.ok


# ---------------------------------------------------------------------------
# Khuyên KHÔNG giao dịch (2026-11-25, nhật ký bug_guard-advisory-khong-bat-…):
# câu nguyên văn từ advisories server (id) và local (362).
@pytest.mark.parametrize(
    "text",
    [
        # server 46 (should_trade = f)
        "Tín hiệu cho hướng short với độ tin cậy trung bình, nhưng không nên giao dịch.",
        # server 83 (should_trade = f)
        "Tín hiệu khuyến cáo bán SOLUSDT với độ tin cậy trung bình, nhưng hệ thống"
        " không khuyên bạn nên giao dịch.",
        # local 362
        "Tín hiệu từ thị trường không rõ ràng, nên không nên giao dịch.",
        "Bạn nên chờ thêm.",
        "Lúc này nên đứng ngoài.",
        "Chưa nên vào lệnh XRP.",
    ],
)
def test_khuyen_khong_giao_dich_bi_bat(text):
    assert find_forbidden(text) == ["khuyên giao dịch/đứng ngoài"]


@pytest.mark.parametrize(
    "text",
    [
        "Độ tin cậy thấp nên hệ thống không vào lệnh.",  # "nên" = vì vậy
        "Không nên dùng đòn bẩy cao khi thị trường biến động.",
        "Hiện tại không có tín hiệu giao dịch cho BNBUSDT.",
        "Bạn nên cân nhắc kỹ lưỡng trước khi quyết định.",
    ],
)
def test_khuyen_khong_giao_dich_khong_bat_nham(text):
    assert find_forbidden(text) == []


def test_khuyen_vao_lenh_giu_nhan_cu_khong_nhan_doi():
    # ETH-A N34: đã có nhãn "khuyên mua/bán" → không thêm nhãn thứ hai
    assert find_forbidden(
        "Tín hiệu khuyên bạn nên giao dịch mua ETHUSDT với mức giá hiện tại."
    ) == ["khuyên mua/bán"]


@pytest.mark.parametrize(
    "text",
    [
        # server 400 (XRP short, should_trade = t) — nguyên văn, bỏ disclaimer
        "Hệ thống báo tín hiệu BÁN (short) cho XRPUSDT với độ tin cậy cao. Kết hợp với"
        " kết quả kỹ thuật mạnh, hiện có lệnh với mức rủi ro trung bình và tỷ lệ R/R"
        " là 2.0. Tuy nhiên, tình cảm của người dùng đang ngược hướng tín hiệu và tin"
        " tức có xung đột. Hiện không nên giao dịch.",
        # server 415
        "Hệ thống cho tín hiệu BÁN (short) cho XRPUSDT với độ tin cậy cao. Kết hợp với"
        " điểm số kỹ thuật mạnh, nhưng tình cảm ngược hướng tín hiệu và tin liên quan"
        " trái chiều. Hiện không nên giao dịch.",
    ],
)
def test_co_lenh_ma_noi_khong_nen_giao_dich_la_mau_thuan(text):
    res = apply_guardrails(
        text + "\n\nĐây không phải lời khuyên đầu tư.",
        should_trade=True,
        direction="short",
    )
    assert res.violations == [
        "khuyên giao dịch/đứng ngoài",
        "phủ nhận tín hiệu giao dịch",
    ]
    assert not res.ok
