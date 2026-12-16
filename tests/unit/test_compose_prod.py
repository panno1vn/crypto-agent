"""
tests/unit/test_compose_prod.py

docker-compose.prod.yml đứng riêng (không override dev) → cấu hình bị lặp, dễ
trôi lệch. Các bất biến dưới đây là lý do file prod tồn tại (2026-11-20).
Đọc YAML thô (không nội suy env) → không cần .env, không cần Docker.
"""

import re
from pathlib import Path

import pytest
import yaml

from agent.db_roles import AIRFLOW_DB, PASSWORD_ENV, PROD_ROLES

ROOT = Path(__file__).parents[2]
PROD_RAW = (ROOT / "docker-compose.prod.yml").read_text()
PROD = yaml.safe_load(PROD_RAW)
DEV = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
DEV_BOT = yaml.safe_load((ROOT / "docker-compose.bot.yml").read_text())

SVC = PROD["services"]


def _targets(service: dict) -> set[str]:
    return {v.split(":")[1] for v in service["volumes"]}


def test_service_prod_khong_mlflow_ollama():
    assert set(SVC) == {
        "postgres",
        "migrate",
        "airflow",
        "chroma",
        "bot",
        "trader",
        "publisher",
    }


def test_moi_bien_env_deu_bat_buoc():
    # luật 2: không `${X:-mặc định}`, không `${X}` trần (thiếu → chuỗi rỗng im lặng)
    code = "\n".join(
        ln for ln in PROD_RAW.splitlines() if not ln.lstrip().startswith("#")
    )
    refs = re.findall(r"\$\{[^}]*\}", code)
    assert refs, "phải có biến env"
    bad = [r for r in refs if not re.fullmatch(r"\$\{[A-Z0-9_]+:\?[^}]+\}", r)]
    assert bad == []


@pytest.mark.parametrize("name", sorted(SVC))
def test_cong_chi_bind_127(name):
    for p in SVC[name].get("ports", []):
        assert str(p).startswith("127.0.0.1:"), f"{name}: {p}"


@pytest.mark.parametrize("name", sorted(n for n, s in SVC.items() if "image" in s))
def test_image_ghim_digest(name):
    assert re.search(r"@sha256:[0-9a-f]{64}$", SVC[name]["image"])


@pytest.mark.parametrize("name", sorted(SVC))
def test_moi_service_xoay_vong_log(name):
    opts = SVC[name]["logging"]["options"]
    assert opts["max-size"] and opts["max-file"]


def test_llm_co_dinh_nova_lite_khong_key_trong_env():
    env = SVC["airflow"]["environment"]
    # D-2026-11-20a + D-2026-10-30a
    assert env["LLM_PROVIDER"] == "bedrock"
    assert env["LLM_MODEL"] == "apac.amazon.nova-lite-v1:0"
    assert env["AWS_REGION"] == "ap-southeast-1"
    for s in SVC.values():
        keys = set(s.get("environment", {}))
        assert not keys & {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"}  # IAM role


def test_canh_bao_bat_buoc_telegram_va_fernet():
    env = SVC["airflow"]["environment"]
    assert env["ALERT_CHANNEL"] == "telegram"
    assert env["AIRFLOW__CORE__FERNET_KEY"].startswith("${AIRFLOW_FERNET_KEY:?")


def test_env_airflow_khong_troi_lech_voi_dev():
    # Thêm biến vào dev mà quên prod → đỏ ở đây, không đỏ lúc 3 giờ sáng trên EC2.
    dev = set(DEV["services"]["airflow"]["environment"])
    prod = set(SVC["airflow"]["environment"])
    assert dev - prod == {"OLLAMA_BASE_URL"}  # prod dùng Bedrock
    assert prod - dev == {"AWS_REGION"}


def test_env_bot_khong_troi_lech_voi_dev():
    assert set(DEV_BOT["services"]["bot"]["environment"]) == set(
        SVC["bot"]["environment"]
    )
    # prod: bot đọc đúng version Airflow đang ghi
    assert SVC["bot"]["environment"]["BOT_STRATEGY_VERSION"].startswith(
        "${STRATEGY_VERSION:?"
    )


def test_mount_airflow_dev_deu_co_o_prod():
    dev = _targets(DEV["services"]["airflow"])
    prod = _targets(SVC["airflow"])
    assert dev <= prod, dev - prod
    # migrations/alembic.ini chỉ mount vào migrate (crypto_app không có DDL)
    assert prod - dev == {"/run/secrets/ledger"}


def test_khoa_ledger_nam_trong_thu_muc_mount_chi_doc():
    env = SVC["airflow"]["environment"]
    for k in ("LEDGER_SSH_KEY", "LEDGER_SSH_KNOWN_HOSTS"):
        assert env[k].startswith("/run/secrets/ledger/")
    assert "./secrets/ledger:/run/secrets/ledger:ro" in SVC["airflow"]["volumes"]
    gitignore = (ROOT / ".gitignore").read_text().splitlines()
    assert "/secrets/" in gitignore  # luật 4


# --------------------------------------------------------------------------
# Role DB tách (bộ deploy phần 2, agent/db_roles.py)
# --------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(SVC))
def test_mat_khau_superuser_chi_o_postgres_va_migrate(name):
    # Gồm cả SQL_ALCHEMY_CONN: mật khẩu superuser trong env airflow = DAG nào
    # cũng đọc được os.environ rồi tắt trigger sổ.
    text = yaml.safe_dump(SVC[name])
    has = "${POSTGRES_PASSWORD" in text or "${POSTGRES_USER" in text
    assert has == (name in {"postgres", "migrate"})


def test_airflow_bot_dung_role_cua_db_roles():
    af, bot = SVC["airflow"]["environment"], SVC["bot"]["environment"]
    assert af["POSTGRES_USER"] == PROD_ROLES.app
    assert af["POSTGRES_PASSWORD"].startswith("${APP_DB_PASSWORD:?")
    assert bot["POSTGRES_USER"] == PROD_ROLES.bot
    assert bot["POSTGRES_PASSWORD"].startswith("${BOT_DB_PASSWORD:?")
    conn = af["AIRFLOW__DATABASE__SQL_ALCHEMY_CONN"]
    assert conn.startswith(
        f"postgresql+psycopg2://{PROD_ROLES.airflow}:${{AIRFLOW_DB_PASSWORD:?"
    )
    assert conn.endswith(f"@postgres:5432/{AIRFLOW_DB}")
    dbs = SVC["postgres"]["environment"]["POSTGRES_MULTIPLE_DATABASES"]
    assert dbs.split(",")[-1] == AIRFLOW_DB  # init-multi-db.sh tạo


def test_migrate_chay_alembic_roi_cap_quyen_truoc_airflow_bot():
    m = SVC["migrate"]
    assert m["command"][-1] == "alembic upgrade head && python -m agent.db_roles apply"
    assert m["restart"] == "no"
    assert set(PASSWORD_ENV.values()) <= set(m["environment"])
    assert all(v.endswith(":ro") for v in m["volumes"])
    for name in ("airflow", "bot", "trader", "publisher"):
        dep = SVC[name]["depends_on"]["migrate"]
        assert dep["condition"] == "service_completed_successfully", name


# --------------------------------------------------------------------------
# Trader testnet B9 (D-2026-12-05a, Dockerfile.trader)
# --------------------------------------------------------------------------


def test_trader_dung_role_rieng_khong_cong_khong_volume():
    tr = SVC["trader"]
    env = tr["environment"]
    assert tr["build"]["dockerfile"] == "Dockerfile.trader"
    assert env["POSTGRES_USER"] == PROD_ROLES.trader
    assert env["POSTGRES_PASSWORD"].startswith("${TRADER_DB_PASSWORD:?")
    # key ví nằm trong DB (mã hoá); không mount gì, không mở cổng
    assert "ports" not in tr and "volumes" not in tr
    assert tr["restart"] == "always"


def test_trader_cung_version_voi_bot_va_airflow():
    # trader/config.py: trade đúng tín hiệu người dùng được gửi → cùng biến SSM
    env = SVC["trader"]["environment"]
    assert (
        env["BOT_STRATEGY_VERSION"] == SVC["bot"]["environment"]["BOT_STRATEGY_VERSION"]
    )
    assert env["BOT_STRATEGY_VERSION"].startswith("${STRATEGY_VERSION:?")
    assert SVC["airflow"]["environment"]["STRATEGY_VERSION"].startswith(
        "${STRATEGY_VERSION:?"
    )


def test_trader_du_env_bat_buoc_cua_trader_config():
    from rag.config import DB_ENV_VARS
    from trader.config import REQUIRED_ENV

    env = SVC["trader"]["environment"]
    assert set(REQUIRED_ENV) | set(DB_ENV_VARS) <= set(env)
    assert env["ALERT_CHANNEL"] == "telegram"  # không có lựa chọn "log" ở prod
    assert {"ALERT_BOT_TOKEN", "ALERT_CHAT_ID"} <= set(env)


# --------------------------------------------------------------------------
# Publisher trang trader công khai (2026-12-16, file 19 D5: S3 + CloudFront)
# --------------------------------------------------------------------------


def test_publisher_khong_giu_secret_ngoai_mat_khau_db():
    # Chỉ đọc DB rồi đẩy S3: không key giải mã ví, không token bot, không mở
    # cổng, không mount. Credential S3 đến từ IAM role EC2, không nằm trong env.
    pub = SVC["publisher"]
    env = pub["environment"]
    assert pub["build"]["dockerfile"] == "Dockerfile.trader"
    assert "ports" not in pub and "volumes" not in pub
    assert pub["restart"] == "always"
    secret_env = {k for k, v in env.items() if str(v).startswith("${")} - {
        "BOT_STRATEGY_VERSION",
        "POSTGRES_DB",
    }
    assert secret_env == {"POSTGRES_PASSWORD"}
    assert env["POSTGRES_USER"] == PROD_ROLES.trader
    assert env["POSTGRES_PASSWORD"].startswith("${TRADER_DB_PASSWORD:?")
    assert not any(k.startswith("AWS_") and k != "AWS_DEFAULT_REGION" for k in env)
    assert env["AWS_DEFAULT_REGION"] == "ap-southeast-1"


def test_publisher_cung_version_va_bat_buoc_s3_uri():
    pub = SVC["publisher"]
    assert (
        pub["environment"]["BOT_STRATEGY_VERSION"]
        == SVC["trader"]["environment"]["BOT_STRATEGY_VERSION"]
    )
    cmd = pub["command"]
    assert cmd[:3] == ["python", "-m", "trader.publish"]
    assert "--loop" in cmd
    # thiếu STATUS_S3_URI → compose dừng, không chạy publisher chỉ ghi local
    assert cmd[cmd.index("--s3") + 1].startswith("${STATUS_S3_URI:?")
    assert float(cmd[cmd.index("--interval") + 1]) >= 5
