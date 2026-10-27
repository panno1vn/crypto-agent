"""bot/config.py: env bắt buộc → raise đúng tên biến; không lộ secret."""

import pytest

from bot.config import REQUIRED_ENV, BotConfigError, load_settings

FULL = {
    "TELEGRAM_BOT_TOKEN": "123:abc",
    "BOT_STRATEGY_VERSION": "v1.0-dev",
    "POSTGRES_USER": "admin",
    "POSTGRES_PASSWORD": "p@ss:/word",
    "POSTGRES_HOST": "postgres",
    "POSTGRES_PORT": "5432",
    "POSTGRES_DB": "crypto_agent",
}


def test_du_env_dung_dsn_asyncpg_va_escape_mat_khau():
    s = load_settings(FULL)
    assert s.strategy_version == "v1.0-dev"
    assert s.db_dsn == (
        "postgresql+asyncpg://admin:p%40ss%3A%2Fword@postgres:5432/crypto_agent"
    )


@pytest.mark.parametrize("name", REQUIRED_ENV)
def test_thieu_tung_bien_raise_dung_ten(name):
    env = {k: v for k, v in FULL.items() if k != name}
    with pytest.raises(BotConfigError, match=name):
        load_settings(env)


@pytest.mark.parametrize("name", REQUIRED_ENV)
def test_bien_rong_hoac_khoang_trang_coi_nhu_thieu(name):
    with pytest.raises(BotConfigError, match=name):
        load_settings({**FULL, name: "   "})


def test_bao_du_moi_bien_thieu_trong_mot_lan():
    with pytest.raises(BotConfigError) as e:
        load_settings({})
    for name in REQUIRED_ENV:
        assert name in str(e.value)


def test_port_khong_phai_so():
    with pytest.raises(BotConfigError, match="POSTGRES_PORT"):
        load_settings({**FULL, "POSTGRES_PORT": "54a"})


def test_repr_khong_lo_token_va_mat_khau():
    r = repr(load_settings(FULL))
    assert "123:abc" not in r and "p@ss" not in r and "p%40ss" not in r
