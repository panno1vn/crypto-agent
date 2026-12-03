"""
trader/keys.py

Nạp key Ed25519 của ví testnet và tạo client Binance CHỈ trỏ vào Demo Trading.

Vì sao Ed25519: trang "API Key Types" của Binance (sửa lần cuối 3/12/2026) ghi
"HMAC keys are deprecated", khuyên Ed25519. Private key sinh trên máy Pan bằng
openssl và không rời máy; Binance chỉ giữ public key.

Hai bẫy im lặng của python-binance 1.0.37 mà module này chặn:
  1. `_init_private_key` đoán loại key theo ĐỘ DÀI chuỗi (> 120 → RSA). PEM
     Ed25519 dài đúng 119 ký tự. Chuỗi dài hơn 120 (CRLF: 122; thêm ≥ 2 dòng
     trống cuối file: ≥ 121) → "ValueError: RSA key format is not supported",
     thông báo đánh lạc hướng. `read_text()` đã đổi CRLF → LF (universal
     newlines); ở đây `strip()` bỏ dòng trống thừa, đổi CRLF cho chuỗi không đi
     qua file, và assert `_is_rsa is False`.
  2. `Client(ping=True)` (mặc định) gọi mạng ngay khi khởi tạo. Ở đây luôn
     `ping=False`; kiểm kết nối là việc của preflight, có báo lỗi rõ.

Không có địa chỉ mainnet nào trong gói `trader/` (có test quét nguồn). Client
luôn `demo=True` và URL futures được assert là host demo trước khi dùng.
"""

from __future__ import annotations

import stat
from pathlib import Path

from binance.client import Client
from Crypto.PublicKey import ECC

# Trang chính thức USDⓈ-M Futures "General Info" (đọc 3/12/2026), mục Testnet:
# REST "https://demo-fapi.binance.com". Trùng FUTURES_DEMO_URL của python-binance.
DEMO_FAPI_PREFIX = "https://demo-fapi.binance.com/"
PEM_HEADER = "-----BEGIN PRIVATE KEY-----"


def _check_private_perms(path: Path) -> None:
    mode = path.stat().st_mode
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise PermissionError(
            f"{path}: nhóm/người khác đọc được (mode {stat.filemode(mode)}); "
            f"chạy: chmod 600 {path}"
        )


def load_private_key_pem(path: Path) -> str:
    """PEM PKCS#8 Ed25519, đã chuẩn hoá LF. Sai định dạng/quyền → raise."""
    path = Path(path).expanduser()
    _check_private_perms(path)
    text = path.read_text().replace("\r\n", "\n").strip() + "\n"
    if not text.startswith(PEM_HEADER):
        raise ValueError(
            f"{path}: không phải PEM PKCS#8 (cần dòng đầu {PEM_HEADER!r}; "
            "sinh bằng: openssl genpkey -algorithm ed25519)"
        )
    curve = ECC.import_key(text).curve
    if curve != "Ed25519":
        raise ValueError(f"{path}: key loại {curve}, cần Ed25519")
    return text


def load_api_key(path: Path) -> str:
    path = Path(path).expanduser()
    _check_private_perms(path)
    key = path.read_text().strip()
    if not key or any(c.isspace() for c in key):
        raise ValueError(f"{path}: API key rỗng hoặc chứa khoảng trắng")
    return key


def key_tail(api_key: str) -> str:
    """Thứ DUY NHẤT của key được phép in/log: 4 ký tự cuối."""
    return "…" + api_key[-4:]


def make_demo_client(api_key: str, private_key_pem: str) -> Client:
    client = Client(api_key=api_key, private_key=private_key_pem, demo=True, ping=False)
    if client._is_rsa:
        raise RuntimeError("python-binance đọc key thành RSA (xem bẫy 1 ở đầu file)")
    uri = client._create_futures_api_uri("time")
    if not uri.startswith(DEMO_FAPI_PREFIX):
        raise RuntimeError(f"client futures không trỏ vào demo: {uri}")
    return client
