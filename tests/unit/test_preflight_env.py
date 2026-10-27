"""
tests/unit/test_preflight_env.py

agent/preflight_env liệt kê HẾT nhóm env sai một lần (sự cố 2026-10-27:
container thiếu POSTGRES_PORT + LEDGER_PUBLISH sau khi merge nợ #18).
"""

import pytest

from agent import preflight_env

FULL = {
    "POSTGRES_USER": "u",
    "POSTGRES_PASSWORD": "p",
    "POSTGRES_HOST": "postgres",
    "POSTGRES_PORT": "5432",
    "POSTGRES_DB": "d",
    "LEDGER_PUBLISH": "none",
    "ALERT_CHANNEL": "log",
}


@pytest.fixture
def env(monkeypatch):
    for k, v in FULL.items():
        monkeypatch.setenv(k, v)
    return monkeypatch


def test_du_env_thi_ok(env, capsys):
    assert preflight_env.run_checks() == []
    assert preflight_env.main() == 0
    assert "OK (3 nhóm env)" in capsys.readouterr().out


def test_thieu_nhieu_nhom_thi_liet_ke_het(env, capsys):
    # đúng tình trạng container sáng 2026-10-27
    env.delenv("POSTGRES_PORT")
    env.delenv("LEDGER_PUBLISH")
    errors = preflight_env.run_checks()
    assert len(errors) == 2
    assert "POSTGRES_PORT" in errors[0] and "LEDGER_PUBLISH" in errors[1]
    assert preflight_env.main() == 1
    out = capsys.readouterr().out
    assert "2/3 nhóm env sai" in out
    assert "5432" not in out  # không in giá trị env


def test_kenh_canh_bao_telegram_thieu_token(env):
    env.setenv("ALERT_CHANNEL", "telegram")
    env.delenv("ALERT_BOT_TOKEN", raising=False)
    [err] = preflight_env.run_checks()
    assert "ALERT_BOT_TOKEN" in err
