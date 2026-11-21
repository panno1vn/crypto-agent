"""
tests/unit/test_channels.py

2026-11-21 (D-2026-11-20d): danh sách kênh server nằm trong
data_pipeline/telegram/channels.py thay cho SELECT DISTINCT trên
telegram_messages. Danh sách sai phải làm DAG đỏ ngay (validate lúc import),
không âm thầm bỏ hay thu trùng kênh.
"""

from datetime import date

import pytest

from data_pipeline.telegram.channel_sync import (
    ChannelResult,
    changed_results,
    format_alert,
)
from data_pipeline.telegram.channels import (
    CHANNELS,
    Channel,
    active_usernames,
    validate,
)

D = date(2026, 11, 21)


def test_bo_kenh_that_hop_le_va_du_19_kenh():
    validate(CHANNELS)  # import đã chạy; gọi lại cho rõ ý
    assert len(active_usernames()) == 19


def test_bo_kenh_that_khong_con_kenh_da_bo():
    # Pan bỏ 20/11: kênh im từ lâu. Thêm lại phải là quyết định có chủ đích.
    bo = {
        "whale_alert",
        "bitcoin_vietnam_news",
        "chatdautucrypto",
        "Tradecoinspeed",
        "crypto_musk1m",
        "nghiencryptochannel",
        "RIC_Capital_Channel",
    }
    assert not bo & set(active_usernames())


@pytest.mark.parametrize(
    "channels, loi",
    [
        ((), "rỗng"),
        ((Channel("@coin68", "vi", D, "x"),), "sai dạng"),
        ((Channel("abc", "vi", D, "x"),), "sai dạng"),  # < 4 ký tự
        ((Channel("coin68", "jp", D, "x"),), "language"),
        ((Channel("coin68", "vi", D, "  "),), "thiếu lý do"),
        (
            (Channel("Coin68", "vi", D, "x"), Channel("coin68", "vi", D, "x")),
            "trùng",
        ),
        ((Channel("RIC_Capital_Channel", "en", D, "x"),), "EXCLUDED_CHANNELS"),
    ],
)
def test_danh_sach_sai_thi_raise(channels, loi):
    with pytest.raises(ValueError, match=loi):
        validate(channels)


def _r(channel, ok):
    return ChannelResult(channel, ok, "chi tiết")


def test_chi_bao_khi_doi_trang_thai():
    prev = {"a": True, "b": False, "c": False, "d": True}
    results = [_r("a", False), _r("b", False), _r("c", True), _r("d", True)]
    # a: ok→lỗi (báo); b: vẫn lỗi (im); c: lỗi→ok (báo); d: vẫn ok (im)
    assert [r.channel for r in changed_results(prev, results)] == ["a", "c"]


def test_kenh_lan_dau_thay_chi_bao_neu_loi():
    results = [_r("moi_ok", True), _r("moi_loi", False)]
    assert [r.channel for r in changed_results({}, results)] == ["moi_loi"]


def test_noi_dung_canh_bao():
    text = format_alert(
        [ChannelResult("a", False, "UsernameInvalidError: x"), _r("b", True)]
    )
    assert "🔴 a: UsernameInvalidError: x" in text
    assert "✅ b chạy lại" in text
