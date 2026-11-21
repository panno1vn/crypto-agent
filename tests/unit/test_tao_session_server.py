"""
tests/unit/test_tao_session_server.py

scripts/manual/tao_session_server.py (2026-11-21): tạo session Telegram cho
tài khoản server trên EC2. Chỉ test nhánh KHÔNG cần mạng: thiếu env thì dừng
trước khi kết nối; không ghi đè session có sẵn (file session = quyền đăng nhập,
ghi đè nhầm là mất phiên đang chạy của server).
"""

import asyncio

import pytest

from scripts.manual import tao_session_server as t


def test_thieu_env_dung_truoc_khi_ket_noi(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEGRAM_API_ID", raising=False)
    monkeypatch.setenv("TELEGRAM_API_HASH", "x")
    with pytest.raises(SystemExit, match="TELEGRAM_API_ID"):
        asyncio.run(t.main(tmp_path / "s.session"))
    assert not (tmp_path / "s.session").exists()


def test_khong_ghi_de_session_co_san(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_API_ID", "1")
    monkeypatch.setenv("TELEGRAM_API_HASH", "x")
    old = tmp_path / "s.session"
    old.write_bytes(b"phien-dang-chay")
    with pytest.raises(SystemExit, match="không ghi đè"):
        asyncio.run(t.main(old))
    assert old.read_bytes() == b"phien-dang-chay"


def test_duoi_file_phai_la_session(tmp_path):
    with pytest.raises(SystemExit, match=".session"):
        asyncio.run(t.main(tmp_path / "s.txt"))
