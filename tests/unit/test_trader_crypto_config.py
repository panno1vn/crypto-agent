"""trader/crypto.py (Fernet) + trader/config.py (env bắt buộc, kiểm lúc khởi động)."""

import pytest
from cryptography.fernet import Fernet

from trader import config as CFG
from trader import crypto as CR

KEY = Fernet.generate_key().decode()


def test_ma_hoa_giai_ma_khu_hoi():
    f = CR.make_fernet(KEY)
    tok = CR.encrypt(f, "-----BEGIN PRIVATE KEY-----\nabc\n")
    assert "BEGIN" not in tok
    assert CR.decrypt(f, tok) == "-----BEGIN PRIVATE KEY-----\nabc\n"


def test_sai_khoa_chu_thi_raise_khong_tra_rong():
    tok = CR.encrypt(CR.make_fernet(KEY), "bi-mat")
    other = CR.make_fernet(Fernet.generate_key().decode())
    with pytest.raises(CR.KeyDecryptError):
        CR.decrypt(other, tok)


def test_khoa_chu_hong_khong_lo_gia_tri():
    with pytest.raises(ValueError) as ei:
        CR.make_fernet("khoa-ngan-sai-dinh-dang")
    assert "khoa-ngan" not in str(ei.value)


def test_khong_ma_hoa_chuoi_rong():
    with pytest.raises(ValueError):
        CR.encrypt(CR.make_fernet(KEY), "")


@pytest.fixture
def env_ok(monkeypatch):
    for k, v in {
        "BOT_STRATEGY_VERSION": "v1.0",
        "TRADER_KEY_ENC_KEY": KEY,
        "ALERT_CHANNEL": "log",
        "POSTGRES_USER": "u",
        "POSTGRES_PASSWORD": "p@ss",
        "POSTGRES_HOST": "h",
        "POSTGRES_PORT": "5432",
        "POSTGRES_DB": "d",
    }.items():
        monkeypatch.setenv(k, v)


def test_config_du_env(env_ok):
    s = CFG.load_settings()
    assert s.db_dsn.startswith("postgresql+asyncpg://u:")
    assert s.strategy_version == "v1.0"
    assert KEY not in repr(s) and "p@ss" not in repr(s)


@pytest.mark.parametrize("var", ["BOT_STRATEGY_VERSION", "TRADER_KEY_ENC_KEY"])
def test_config_thieu_env_neu_ten(env_ok, monkeypatch, var):
    monkeypatch.delenv(var)
    with pytest.raises(CFG.TraderConfigError, match=var):
        CFG.load_settings()


@pytest.mark.parametrize(
    "var,val,word",
    [
        ("TRADER_KEY_ENC_KEY", "sai", "Fernet"),
        ("ALERT_CHANNEL", "", "ALERT_CHANNEL"),
        ("POSTGRES_HOST", "", "POSTGRES_HOST"),
    ],
)
def test_config_sai_thi_dung_luc_khoi_dong(env_ok, monkeypatch, var, val, word):
    monkeypatch.setenv(var, val)
    with pytest.raises(CFG.TraderConfigError, match=word):
        CFG.load_settings()
