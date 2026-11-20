"""
tests/unit/test_db_roles.py

Bất biến của ma trận quyền (agent/db_roles.py) không cần DB. Phần chạy trên
Postgres thật: tests/integration/test_db_roles.py.
"""

import base64
import hashlib
import hmac

import pytest

from agent import db_roles
from data_pipeline.models import Base

GOOD = {"app": "a" * 64, "bot": "b" * 64, "airflow": "c" * 64}


def test_matrix_phu_dung_moi_bang_cua_models():
    # Model mới mà quên MATRIX → đỏ ở đây (apply cũng raise trên DB thật).
    assert set(db_roles.MATRIX) == set(Base.metadata.tables)


def test_so_chi_them_khong_role_nao_duoc_sua_xoa():
    for table in db_roles.LEDGER_TABLES:
        app, bot = db_roles.MATRIX[table]
        assert app <= {"SELECT", "INSERT"}, table
        assert bot <= {"SELECT"}, table
    for table, (app, bot) in db_roles.MATRIX.items():
        assert not (app | bot) & {"DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"}, table


def test_quyen_trong_matrix_deu_la_ten_quyen_that():
    for app, bot in db_roles.MATRIX.values():
        assert (app | bot) <= set(db_roles.TABLE_PRIVS)


def test_ten_role_prod():
    assert db_roles.PROD_ROLES == db_roles.RoleNames(
        app="crypto_app", bot="bot_rw", airflow="airflow_meta"
    )


@pytest.mark.parametrize(
    "kind,value",
    [
        ("app", ""),
        ("bot", "ngan"),
        ("airflow", "x" * 40 + "@:/"),  # ký tự làm hỏng DSN dạng URL
    ],
)
def test_mat_khau_sai_dang_bao_ten_bien_khong_in_gia_tri(kind, value):
    pw = {**GOOD, kind: value}
    with pytest.raises(RuntimeError) as e:
        db_roles.validate_passwords(pw)
    assert db_roles.PASSWORD_ENV[kind] in str(e.value)
    if value:
        assert value not in str(e.value)


def test_mat_khau_trung_nhau_bi_tu_choi():
    with pytest.raises(RuntimeError, match="KHÁC nhau"):
        db_roles.validate_passwords({**GOOD, "bot": GOOD["app"]})


def test_mat_khau_doc_tu_env(monkeypatch):
    for kind, var in db_roles.PASSWORD_ENV.items():
        monkeypatch.setenv(var, GOOD[kind])
    assert db_roles.passwords_from_env() == GOOD
    monkeypatch.delenv("BOT_DB_PASSWORD")
    with pytest.raises(RuntimeError, match="BOT_DB_PASSWORD"):
        db_roles.passwords_from_env()


def test_scram_khop_vector_rfc7677():
    # RFC 7677 §3: user "user", mật khẩu "pencil". ServerSignature tính từ
    # ServerKey trong verifier phải khớp giá trị RFC → khóa dẫn xuất đúng.
    salt = base64.b64decode("W22ZaJ0SNY7soEsUEjb6gQ==")
    verifier = db_roles.scram_sha256("pencil", salt=salt, iterations=4096)
    head, keys = verifier.split("$", 1)[1].split("$")
    assert head == "4096:W22ZaJ0SNY7soEsUEjb6gQ=="
    _, server_key = (base64.b64decode(k) for k in keys.split(":"))
    nonce = "rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0"
    auth = (
        "n=user,r=rOprNGfwEbeRWgbNEkqO,"
        f"r={nonce},s=W22ZaJ0SNY7soEsUEjb6gQ==,i=4096,"
        f"c=biws,r={nonce}"
    )
    sig = hmac.new(server_key, auth.encode(), hashlib.sha256).digest()
    assert (
        base64.b64encode(sig).decode() == "6rriTRBi23WpRR/wtup+mMhUZUn/dB5nLTJRsjl95G4="
    )


def test_scram_moi_lan_salt_khac():
    assert db_roles.scram_sha256("p" * 40) != db_roles.scram_sha256("p" * 40)


def test_ident_trich_dau_nhay_kep():
    assert db_roles._ident("crypto_app") == '"crypto_app"'
    assert db_roles._ident('a"b') == '"a""b"'


@pytest.mark.parametrize("argv", [[], ["xoa"], ["apply", "check"]])
def test_cli_sai_lenh(argv, capsys):
    assert db_roles.main(argv) == 2
    assert "apply|check" in capsys.readouterr().out
