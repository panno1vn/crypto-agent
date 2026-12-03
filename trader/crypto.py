"""
trader/crypto.py

Mã hoá key ví testnet lưu trong DB (thiết kế file 19 §7): Fernet (AES-128-CBC +
HMAC-SHA256, thư viện `cryptography` đã có trong requirements). Khoá chủ lấy từ
env bắt buộc TRADER_KEY_ENC_KEY (trader/config.py), tạo bằng:

    python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

Không log, không đưa giá trị key/khoá vào message lỗi. Giải mã sai khoá →
KeyDecryptError (không trả chuỗi rỗng, không bỏ qua ví một cách im lặng).
"""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken


class KeyDecryptError(RuntimeError):
    """Token không giải mã được bằng khoá chủ hiện tại (đổi khoá? DB hỏng?)."""


def make_fernet(master_key: str) -> Fernet:
    try:
        return Fernet(master_key.encode())
    except (ValueError, TypeError):
        # message gốc của cryptography không chứa khoá, nhưng không dựa vào đó
        raise ValueError(
            "TRADER_KEY_ENC_KEY không phải khoá Fernet (32 byte base64 urlsafe)"
        ) from None


def encrypt(f: Fernet, plaintext: str) -> str:
    if not plaintext:
        raise ValueError("không mã hoá chuỗi rỗng")
    return f.encrypt(plaintext.encode()).decode()


def decrypt(f: Fernet, token: str) -> str:
    try:
        return f.decrypt(token.encode()).decode()
    except InvalidToken:
        raise KeyDecryptError(
            "không giải mã được key ví bằng TRADER_KEY_ENC_KEY hiện tại"
        ) from None
