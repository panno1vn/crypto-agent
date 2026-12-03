"""trader/vi.py (CLI ví) trên Postgres thật. Lệnh kiểm key trên sàn được thay bằng
hàm giả (cần mạng + key thật); key Ed25519 sinh trong tmp_path."""

from datetime import datetime

import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from data_pipeline import models as M
from trader import crypto as CR
from trader import store as S
from trader import vi as V

API_KEY = "A" * 60 + "ZD6J"
T = datetime(2026, 12, 4, 1, 0).timestamp()


@pytest.fixture
def sf(db_session):
    return async_sessionmaker(db_session.bind, expire_on_commit=False)


@pytest.fixture
def fernet():
    return CR.make_fernet(Fernet.generate_key().decode())


@pytest.fixture
def key_files(tmp_path):
    pem = (
        ed25519.Ed25519PrivateKey.generate()
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode()
    )
    a = tmp_path / "api_key"
    a.write_text(API_KEY + "\n")
    p = tmp_path / "private.pem"
    p.write_text(pem)
    a.chmod(0o600)
    p.chmod(0o600)
    return a, p, pem


async def _them(sf, fernet, key_files, check=lambda k, p: "số dư 5000", **kw):
    a, p, _ = key_files
    return await V.them(
        sf, fernet, name=kw.get("name", "cong-khai"), api_key_file=a,
        private_key_file=p, is_public=kw.get("is_public", True), check=check, now_ts=T,
    )  # fmt: skip


@pytest.mark.asyncio
async def test_them_vi_ma_hoa_va_tat_san(db_session, sf, fernet, key_files):
    seen = []
    msg = await _them(sf, fernet, key_files, check=lambda k, p: seen.append(k) or "ok")
    assert seen == [API_KEY]  # đã kiểm bằng key thật trước khi ghi
    assert "…ZD6J" in msg and API_KEY not in msg
    w = (await db_session.execute(select(M.TraderWallet))).scalar_one()
    assert w.autotrade is False and w.is_public is True and w.key_tail == "…ZD6J"
    assert API_KEY not in w.api_key_enc and "PRIVATE KEY" not in w.private_key_enc
    assert CR.decrypt(fernet, w.api_key_enc) == API_KEY
    assert CR.decrypt(fernet, w.private_key_enc) == key_files[2]


@pytest.mark.asyncio
async def test_key_bi_san_tu_choi_thi_khong_ghi(db_session, sf, fernet, key_files):
    def bad(k, p):
        raise RuntimeError("Binance -2015 Invalid API-key")

    with pytest.raises(RuntimeError, match="-2015"):
        await _them(sf, fernet, key_files, check=bad)
    n = (
        await db_session.execute(select(func.count()).select_from(M.TraderWallet))
    ).scalar_one()
    assert n == 0


@pytest.mark.asyncio
async def test_file_key_ai_cung_doc_duoc_thi_tu_choi(sf, fernet, key_files):
    key_files[1].chmod(0o644)
    with pytest.raises(PermissionError, match="chmod 600"):
        await _them(sf, fernet, key_files)


@pytest.mark.asyncio
async def test_bat_tat_ghi_event_moc_c1(db_session, sf, fernet, key_files):
    await _them(sf, fernet, key_files)
    assert "BẬT" in await V.bat_tat(sf, name="cong-khai", on=True, reason="cli bat")
    w = (await db_session.execute(select(M.TraderWallet))).scalar_one()
    since = await S.autotrade_since(db_session, w.id)

    # bật lần 2 KHÔNG dời mốc C1 (nếu dời, tín hiệu giữa 2 lần bật bị bỏ sót)
    assert "đã bật sẵn" in await V.bat_tat(sf, name="cong-khai", on=True, reason="x")
    assert await S.autotrade_since(db_session, w.id) == since

    await V.bat_tat(sf, name="cong-khai", on=False, reason="bảo trì")
    await db_session.refresh(w)
    assert w.autotrade is False and w.disabled_reason == "bảo trì"
    kinds = (
        (
            await db_session.execute(
                select(M.TraderEvent.kind).order_by(M.TraderEvent.id)
            )
        )
        .scalars()
        .all()
    )
    assert kinds == ["autotrade_on", "autotrade_off"]


@pytest.mark.asyncio
async def test_ten_vi_khong_ton_tai(sf):
    with pytest.raises(LookupError, match="khong-co"):
        await V.bat_tat(sf, name="khong-co", on=True, reason="x")


@pytest.mark.asyncio
async def test_danh_sach_khong_lo_key(sf, fernet, key_files):
    await _them(sf, fernet, key_files)
    (line,) = await V.danh_sach(sf)
    assert "cong-khai" in line and "…ZD6J" in line and API_KEY not in line
