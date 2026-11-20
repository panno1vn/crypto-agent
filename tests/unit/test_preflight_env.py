"""
tests/unit/test_preflight_env.py

agent/preflight_env liệt kê HẾT nhóm env sai một lần (sự cố 2026-10-27:
container thiếu POSTGRES_PORT + LEDGER_PUBLISH sau khi merge nợ #18).
"""

import os
from pathlib import Path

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
    "LLM_PROVIDER": "ollama",
    "LLM_MODEL": "qwen2.5:3b",
    "OLLAMA_BASE_URL": "http://ollama:11434",
}


@pytest.fixture
def env(monkeypatch, tmp_path):
    for k, v in FULL.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("LEDGER_DIR", str(tmp_path))
    home = tmp_path / "airflow_home"
    home.mkdir()
    (home / preflight_env.TELEGRAM_SESSION_FILE).write_bytes(b"sqlite")
    monkeypatch.setenv("AIRFLOW_HOME", str(home))
    return monkeypatch


def test_du_env_thi_ok(env, capsys):
    assert preflight_env.run_checks() == []
    assert preflight_env.main() == 0
    assert "OK (7 nhóm env)" in capsys.readouterr().out


def test_thieu_nhieu_nhom_thi_liet_ke_het(env, capsys):
    # đúng tình trạng container sáng 2026-10-27
    env.delenv("POSTGRES_PORT")
    env.delenv("LEDGER_PUBLISH")
    errors = preflight_env.run_checks()
    assert len(errors) == 2
    assert "POSTGRES_PORT" in errors[0] and "LEDGER_PUBLISH" in errors[1]
    assert preflight_env.main() == 1
    out = capsys.readouterr().out
    assert "2/7 nhóm env sai" in out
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


# --- 2026-11-20: nhóm LLM (bộ deploy EC2: Bedrock qua IAM role) ---------------
_AWS_CRED_ENV = (
    "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE",
    "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "AWS_CONTAINER_CREDENTIALS_FULL_URI",
    "AWS_WEB_IDENTITY_TOKEN_FILE",
)  # fmt: skip


@pytest.fixture
def bedrock(env, tmp_path):
    # Cô lập khỏi credential thật của máy dev (.env được rag.config nạp lúc
    # import, ~/.aws) và không gọi IMDS (169.254.169.254) trong unit test.
    for k in _AWS_CRED_ENV:
        env.delenv(k, raising=False)
    env.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "khong_co"))
    env.setenv("AWS_CONFIG_FILE", str(tmp_path / "khong_co"))
    env.setenv("AWS_EC2_METADATA_DISABLED", "true")
    env.setenv("LLM_PROVIDER", "bedrock")
    env.setenv("LLM_MODEL", "apac.amazon.nova-lite-v1:0")
    env.setenv("AWS_REGION", "ap-southeast-1")
    env.delenv("OLLAMA_BASE_URL")  # bedrock không cần
    return env


def test_llm_bedrock_co_credential_thi_ok(bedrock, capsys):
    bedrock.setenv("AWS_ACCESS_KEY_ID", "AKIAPREFLIGHTTEST")
    bedrock.setenv("AWS_SECRET_ACCESS_KEY", "bi-mat-aws-456")
    assert preflight_env.run_checks() == []
    preflight_env.main()
    out = capsys.readouterr().out
    assert "bi-mat-aws-456" not in out and "AKIAPREFLIGHTTEST" not in out


def test_llm_bedrock_khong_co_credential(bedrock):
    # EC2 chưa gắn IAM role (hoặc IMDS hop limit 1 chặn container)
    [err] = preflight_env.run_checks()
    assert err.startswith("LLM") and "credential" in err


def test_llm_bedrock_thieu_region(bedrock):
    bedrock.setenv("AWS_ACCESS_KEY_ID", "AKIAPREFLIGHTTEST")
    bedrock.setenv("AWS_SECRET_ACCESS_KEY", "x")
    bedrock.delenv("AWS_REGION")
    [err] = preflight_env.run_checks()
    assert "AWS_REGION" in err


# --- 2026-11-20: file session Telegram -----------------------------------------
def _session(env) -> Path:
    return Path(os.environ["AIRFLOW_HOME"]) / preflight_env.TELEGRAM_SESSION_FILE


def test_session_bi_docker_tao_thanh_thu_muc(env):
    # đúng hành vi Docker khi file nguồn của bind mount không tồn tại
    p = _session(env)
    p.unlink()
    p.mkdir()
    [err] = preflight_env.run_checks()
    assert "là THƯ MỤC" in err


def test_session_thieu_hoac_rong(env):
    p = _session(env)
    p.write_bytes(b"")
    [err] = preflight_env.run_checks()
    assert "rỗng" in err
    p.unlink()
    [err] = preflight_env.run_checks()
    assert "không tồn tại" in err


def test_ten_session_khop_dag_telegram():
    dag = (Path(__file__).parents[2] / "dags" / "dag_telegram_realtime.py").read_text()
    name = preflight_env.TELEGRAM_SESSION_FILE.removesuffix(".session")
    assert f'TelegramClient("{name}"' in dag
