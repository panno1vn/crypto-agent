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

GOOD = {"app": "a" * 64, "bot": "b" * 64, "trader": "d" * 64, "airflow": "c" * 64}


def test_matrix_phu_dung_moi_bang_cua_models():
    # Model mới mà quên MATRIX → đỏ ở đây (apply cũng raise trên DB thật).
    assert set(db_roles.MATRIX) == set(Base.metadata.tables)


def test_so_chi_them_khong_role_nao_duoc_sua_xoa():
    for table in db_roles.LEDGER_TABLES:
        app, bot, trader = db_roles.MATRIX[table]
        assert app <= {"SELECT", "INSERT"}, table
        assert bot <= {"SELECT"}, table
        assert trader <= {"SELECT"}, table
    for table, privs in db_roles.MATRIX.items():
        assert len(privs) == len(db_roles.DATA_KINDS), table
        allp = frozenset().union(*privs)
        assert not allp & {"DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"}, table


def test_quyen_trong_matrix_deu_la_ten_quyen_that():
    for privs in db_roles.MATRIX.values():
        assert frozenset().union(*privs) <= set(db_roles.TABLE_PRIVS)


def test_trader_chi_doc_tin_hieu_da_gui_khong_dung_phan_con_lai_cua_so():
    trader = {t: p[2] for t, p in db_roles.MATRIX.items()}
    assert {t for t in db_roles.LEDGER_TABLES if trader[t]} == {
        "signal_log",
        "advisories",
    }
    # nhật ký sự kiện trader: chỉ thêm (như sổ), không ai sửa
    assert all("UPDATE" not in p for p in db_roles.MATRIX["testnet_events"])
    # Airflow chưa có code đọc testnet_* → không quyền nào
    assert all(
        not db_roles.MATRIX[t][0] for t in db_roles.MATRIX if t.startswith("testnet_")
    )


def test_bot_khong_bao_gio_doc_duoc_cot_key_vi():
    assert (
        db_roles.MATRIX["testnet_wallets"][1] == db_roles.NONE
    )  # không quyền mức bảng
    cols = db_roles.COLUMN_MATRIX[("bot", "testnet_wallets")]
    seen = frozenset().union(*cols.values())
    assert not seen & {"api_key_enc", "private_key_enc"}
    assert cols["UPDATE"] == {"autotrade", "disabled_reason"}


def test_column_matrix_hop_le_voi_models_va_matrix():
    kinds = dict(zip(db_roles.DATA_KINDS, range(len(db_roles.DATA_KINDS))))
    for (kind, table), by_priv in db_roles.COLUMN_MATRIX.items():
        assert kind in kinds, kind
        model_cols = set(Base.metadata.tables[table].columns.keys())
        table_privs = db_roles.MATRIX[table][kinds[kind]]
        for priv, cols in by_priv.items():
            assert priv in db_roles.COL_PRIVS, priv
            assert cols and cols <= model_cols, (table, cols - model_cols)
            # quyền đã có ở mức bảng thì quyền cột thừa → dễ hiểu nhầm
            assert priv not in table_privs, (kind, table, priv)


def test_ten_role_prod():
    assert db_roles.PROD_ROLES == db_roles.RoleNames(
        app="crypto_app", bot="bot_rw", trader="trader_rw", airflow="airflow_meta"
    )
    assert db_roles.PROD_ROLES.data_roles() == ["crypto_app", "bot_rw", "trader_rw"]


@pytest.mark.parametrize(
    "kind,value",
    [
        ("app", ""),
        ("bot", "ngan"),
        ("trader", ""),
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
    with pytest.raises(RuntimeError, match="4 mật khẩu KHÁC nhau"):
        db_roles.validate_passwords({**GOOD, "trader": GOOD["bot"]})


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
