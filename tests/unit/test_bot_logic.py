"""bot/logic.py: consent theo hash điều khoản, theo dõi, chọn coin."""

from datetime import datetime
from types import SimpleNamespace

import pytest

from bot import texts
from bot.logic import CoinArgError, can_receive_push, has_consent, parse_coin_arg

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
