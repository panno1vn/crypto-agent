"""trader/keys.py: không gọi mạng (ping=False); key Ed25519 sinh trong tmp_path."""

import re
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519

from trader import keys as K

TRADER_DIR = Path(__file__).resolve().parents[2] / "trader"


def _write(path: Path, data: str, mode=0o600) -> Path:
    path.write_text(data)
    path.chmod(mode)
    return path


def _pem(priv) -> str:
    return priv.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


@pytest.fixture
def ed_pem():
    return _pem(ed25519.Ed25519PrivateKey.generate())


def test_nap_key_ed25519_va_tao_client_demo(tmp_path, ed_pem):
    pem = K.load_private_key_pem(_write(tmp_path / "k.pem", ed_pem))
    c = K.make_demo_client("A" * 64, pem)
    assert c._is_rsa is False
    assert c._create_futures_api_uri("order").startswith(K.DEMO_FAPI_PREFIX)
    # ký được (không mạng)
    assert c._generate_signature({"timestamp": "1"})


def test_bay_thu_vien_pem_crlf_bi_doc_thanh_rsa(ed_pem):
    # Bẫy có thật trong python-binance 1.0.37: đoán loại key theo len > 120.
    # Nếu nâng thư viện mà test này đỏ → bẫy đã được sửa, xem lại keys.py.
    from binance.client import Client

    crlf = ed_pem.replace("\n", "\r\n")
    assert len(ed_pem) == 119 and len(crlf) == 122
    with pytest.raises(ValueError, match="RSA"):
        Client(api_key="A" * 64, private_key=crlf, demo=True, ping=False)


def test_pem_crlf_van_la_ed25519(tmp_path, ed_pem):
    crlf = ed_pem.replace("\n", "\r\n")
    pem = K.load_private_key_pem(_write(tmp_path / "k.pem", crlf))
    assert K.make_demo_client("A" * 64, pem)._is_rsa is False


def test_dong_trong_thua_cuoi_file_van_la_ed25519(tmp_path, ed_pem):
    # read_text() đã đổi CRLF → LF; ca còn lại làm chuỗi > 120 là dòng trống thừa
    p = _write(tmp_path / "k.pem", ed_pem + "\n\n\n")
    assert len(p.read_text()) > 120
    assert K.make_demo_client("A" * 64, K.load_private_key_pem(p))._is_rsa is False


def test_quyen_file_rong_bi_tu_choi(tmp_path, ed_pem):
    p = _write(tmp_path / "k.pem", ed_pem, mode=0o644)
    with pytest.raises(PermissionError, match="chmod 600"):
        K.load_private_key_pem(p)


def test_khong_phai_pem_bi_tu_choi(tmp_path):
    with pytest.raises(ValueError, match="PKCS#8"):
        K.load_private_key_pem(_write(tmp_path / "k.pem", "abc123secret"))


def test_key_ec_khac_ed25519_bi_tu_choi(tmp_path):
    pem = _pem(ec.generate_private_key(ec.SECP256R1()))
    with pytest.raises(ValueError, match="Ed25519"):
        K.load_private_key_pem(_write(tmp_path / "k.pem", pem))


def test_api_key_rong_hoac_co_khoang_trang(tmp_path):
    with pytest.raises(ValueError):
        K.load_api_key(_write(tmp_path / "a", "\n"))
    with pytest.raises(ValueError):
        K.load_api_key(_write(tmp_path / "b", "ab cd"))
    assert K.load_api_key(_write(tmp_path / "c", "abcd1234\n")) == "abcd1234"


def test_key_tail_chi_4_ky_tu():
    assert K.key_tail("A" * 60 + "WXYZ") == "…WXYZ"


def test_goi_trader_khong_co_url_mainnet():
    # host mainnet futures/spot; host demo-* thì được phép
    pat = re.compile(r"(?<!demo-)\b(fapi|dapi|api)\.binance\.com|fstream\.binance")
    hits = [
        f"{p.name}:{i}"
        for p in TRADER_DIR.rglob("*.py")
        for i, line in enumerate(p.read_text().splitlines(), 1)
        if pat.search(line)
    ]
    assert hits == []


def test_quet_mainnet_bat_duoc_url_that():
    pat = re.compile(r"(?<!demo-)\b(fapi|dapi|api)\.binance\.com|fstream\.binance")
    assert pat.search("https://fapi.binance.com/fapi")
    assert not pat.search("https://demo-fapi.binance.com/fapi")
