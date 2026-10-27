"""
tests/unit/test_preflight_env.py

agent/preflight_env liệt kê HẾT nhóm env sai một lần (sự cố 2026-10-27:
container thiếu POSTGRES_PORT + LEDGER_PUBLISH sau khi merge nợ #18).
"""

import os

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
    "HEARTBEAT_URL": "https://hc-ping.com/00000000-0000-0000-0000-000000000000",
}


@pytest.fixture
def env(monkeypatch, tmp_path):
    for k, v in FULL.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("LEDGER_DIR", str(tmp_path))
    return monkeypatch


def test_du_env_thi_ok(env, capsys):
    assert preflight_env.run_checks() == []
    assert preflight_env.main() == 0
    assert "OK (5 nhóm env)" in capsys.readouterr().out


def test_thieu_nhieu_nhom_thi_liet_ke_het(env, capsys):
    # đúng tình trạng container sáng 2026-10-27
    env.delenv("POSTGRES_PORT")
    env.delenv("LEDGER_PUBLISH")
    errors = preflight_env.run_checks()
    assert len(errors) == 2
    assert "POSTGRES_PORT" in errors[0] and "LEDGER_PUBLISH" in errors[1]
    assert preflight_env.main() == 1
    out = capsys.readouterr().out
    assert "2/5 nhóm env sai" in out
    assert "5432" not in out  # không in giá trị env


def test_kenh_canh_bao_telegram_thieu_token(env):
    env.setenv("ALERT_CHANNEL", "telegram")
    env.delenv("ALERT_BOT_TOKEN", raising=False)
    [err] = preflight_env.run_checks()
    assert "ALERT_BOT_TOKEN" in err


@pytest.mark.skipif(os.getuid() == 0, reason="root bỏ qua quyền thư mục")
def test_ledger_dir_khong_ghi_duoc(env, tmp_path):
    # đúng sự cố 2026-10-27: thư mục tồn tại nhưng uid chạy không ghi được
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o555)
    env.setenv("LEDGER_DIR", str(ro))
    try:
        [err] = preflight_env.run_checks()
    finally:
        ro.chmod(0o755)
    assert "không ghi được" in err


def test_ledger_dir_thieu(env):
    env.delenv("LEDGER_DIR")
    [err] = preflight_env.run_checks()
    assert "Thiếu env LEDGER_DIR" in err


def test_heartbeat_thieu_hoac_khong_https(env, capsys):
    env.delenv("HEARTBEAT_URL")
    [err] = preflight_env.run_checks()
    assert "Thiếu env HEARTBEAT_URL" in err
    env.setenv("HEARTBEAT_URL", "http://hc-ping.com/bi-mat-123")
    [err] = preflight_env.run_checks()
    assert "https://" in err
    preflight_env.main()
    assert "bi-mat-123" not in capsys.readouterr().out  # không in URL (bí mật)
