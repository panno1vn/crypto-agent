"""bot/logic.py: consent theo hash điều khoản, theo dõi, chọn coin."""

from datetime import datetime
from types import SimpleNamespace

import pytest

from bot import texts
from bot.logic import (
    OTHER_COMMAND,
    CoinArgError,
    FeedbackError,
    can_receive_push,
    command_name,
    has_consent,
    may_consent,
    parse_coin_arg,
    parse_feedback,
    usage_user_hash,
)

SHA = texts.disclaimer_sha256()


def user(consent_at=datetime(2026, 10, 27), sha=SHA, subscribed=True):
    return SimpleNamespace(
        consent_at=consent_at, consent_text_sha256=sha, subscribed=subscribed
    )


def test_hash_la_sha256_cua_dung_van_ban_hien_thi():
    import hashlib

    assert SHA == hashlib.sha256(texts.DISCLAIMER.encode("utf-8")).hexdigest()
    assert len(SHA) == 64


def test_chua_start_chua_dong_y():
    assert not has_consent(None, SHA)
    assert not can_receive_push(None, SHA)


def test_start_nhung_chua_dongy():
    assert not has_consent(user(consent_at=None, sha=None), SHA)


def test_dong_y_dung_ban_hien_hanh():
    assert has_consent(user(), SHA)


def test_doi_dieu_khoan_thi_phai_dong_y_lai():
    old = user(sha=texts.disclaimer_sha256(texts.DISCLAIMER + " "))
    assert not has_consent(old, SHA)
    assert not can_receive_push(old, SHA)


def test_nhan_tin_can_ca_dong_y_lan_theo_doi():
    assert can_receive_push(user(subscribed=True), SHA)
    assert not can_receive_push(user(subscribed=False), SHA)
    assert not can_receive_push(user(consent_at=None, subscribed=True), SHA)


@pytest.mark.parametrize(
    "arg,pair",
    [
        ("btc", "BTCUSDT"),
        ("BTC", "BTCUSDT"),
        ("xrpusdt", "XRPUSDT"),
        (" sol ", "SOLUSDT"),
    ],
)
def test_parse_coin(arg, pair):
    assert parse_coin_arg(arg) == pair


@pytest.mark.parametrize("arg", ["doge", "usdt", "", "ETHBTC"])
def test_coin_ngoai_danh_sach_raise(arg):
    with pytest.raises(CoinArgError):
        parse_coin_arg(arg)


# --------------------------------------------------------------------------
# A — giới hạn số người
# --------------------------------------------------------------------------


def test_nguoi_moi_vao_khi_con_cho_bi_chan_khi_du():
    new = user(consent_at=None, sha=None)
    assert may_consent(new, 49, 50) is True
    assert may_consent(new, 50, 50) is False
    assert may_consent(new, 51, 50) is False  # thừa (vd hạ cap) vẫn chặn


def test_nguoi_cu_dong_y_lai_ban_moi_khong_bi_gioi_han_chan():
    old = user(sha="0" * 64)  # đồng ý bản điều khoản cũ
    assert may_consent(old, 50, 50) is True


# --------------------------------------------------------------------------
# B — /gopy
# --------------------------------------------------------------------------


@pytest.mark.parametrize("text", [None, "", "/gopy", "/gopy   ", "/gopy@test_bot \n "])
def test_gop_y_rong_bao_cach_dung(text):
    with pytest.raises(FeedbackError, match="Gõ góp ý ngay sau lệnh"):
        parse_feedback(text, 1000)


def test_gop_y_giu_xuong_dong_bo_ten_lenh():
    assert parse_feedback("/gopy  Dòng 1\nDòng 2 ", 1000) == "Dòng 1\nDòng 2"
    assert parse_feedback("/gopy@test_bot hay", 1000) == "hay"


def test_gop_y_dung_gioi_han_thi_nhan_vuot_thi_tu_choi():
    assert parse_feedback("/gopy " + "a" * 10, 10) == "a" * 10
    with pytest.raises(FeedbackError, match="dài 11 ký tự, tối đa 10"):
        parse_feedback("/gopy " + "a" * 11, 10)


# --------------------------------------------------------------------------
# D — tên lệnh lưu vào bot_command_log
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, name",
    [
        ("/tinhieu btc", "tinhieu"),
        ("/TinHieu@test_bot", "tinhieu"),
        ("/gopy nội dung riêng tư", "gopy"),
        ("/start", "start"),
        # không lưu chuỗi người dùng gõ: lệnh lạ / tin thường → "khac"
        ("/matkhau 123456", OTHER_COMMAND),
        ("chào bot", OTHER_COMMAND),
        ("", OTHER_COMMAND),
        (None, OTHER_COMMAND),
    ],
)
def test_ten_lenh(text, name):
    assert command_name(text) == name


def test_bam_user_id_la_hmac_khong_phai_sha256_tran():
    import hashlib

    h = usage_user_hash("k" * 64, 123456789)
    assert len(h) == 64 and h == usage_user_hash("k" * 64, 123456789)
    assert h != usage_user_hash("k" * 64, 123456780)  # người khác → mã khác
    assert h != usage_user_hash("j" * 64, 123456789)  # đổi khóa → mã khác
    # sha256 trần của id ~10 chữ số thử hết được → không được trùng với nó
    assert h != hashlib.sha256(b"123456789").hexdigest()
    # vector cố định: đổi thuật toán (vd encode khác) thì số đếm cũ không nối
    # được với số mới — phải đỏ để người sửa biết
    assert h == "376d66e991c7e6cb184e234ecda0a3354556f8b9fa7fa21a474d2705be2fc203"


# ---------------------------------------------------------------- lệnh trader B9


def test_lenh_trader_duoc_dem_nhung_khong_quang_cao():
    from bot.logic import ADMIN_COMMANDS, KNOWN_COMMANDS

    assert command_name("/laiLo 2026-12-04") == "lailo"
    assert command_name("/vi_ds@bot") == "vi_ds"
    assert not set(ADMIN_COMMANDS) & set(KNOWN_COMMANDS)
    for name in ADMIN_COMMANDS:
        assert f"/{name}" not in texts.HOW_IT_WORKS.lower()


@pytest.mark.parametrize(
    "uid, chat, ok",
    [(7, "private", True), (8, "private", False), (7, "group", False),
     (7, "supergroup", False), (7, "channel", False)],
)  # fmt: skip
def test_chi_id_cho_phep_trong_chat_rieng(uid, chat, ok):
    from bot.logic import is_trader_admin

    assert is_trader_admin(uid, chat, frozenset({7})) is ok


def test_parse_autotrade():
    from bot.logic import AdminArgError, parse_autotrade_args

    assert parse_autotrade_args(["v", "BAT"]) == ("v", True, None)
    assert parse_autotrade_args(["v", "tat", "bảo", "trì"]) == ("v", False, "bảo trì")
    for bad in ([], ["v"], ["v", "on"], ["bat", "v"]):
        with pytest.raises(AdminArgError, match="Cú pháp"):
            parse_autotrade_args(bad)


def test_parse_lailo():
    from datetime import date

    from bot.logic import AdminArgError, parse_lailo_args

    t = date(2026, 12, 4)
    assert parse_lailo_args([], t) == (None, t)
    assert parse_lailo_args(["2026-12-01"], t) == (None, date(2026, 12, 1))
    assert parse_lailo_args(["v"], t) == ("v", t)
    assert parse_lailo_args(["v", "2026-12-04"], t) == ("v", t)
    for bad, msg in (
        (["a", "b"], "Cú pháp"),
        (["a", "b", "c"], "Cú pháp"),
        (["2026-02-30"], "Ngày không hợp lệ"),
        (["2026-12-05"], "chưa tới"),
    ):
        with pytest.raises(AdminArgError, match=msg):
            parse_lailo_args(bad, t)
