"""
Lệnh trader của bot (/vi_ds, /autotrade, /laiLo; file 19 §6, B9 bước 5) trên
Postgres THẬT + Telegram giả ở lớp HTTP (tests/telegram_fake.py).

Điều phải giữ:
  - Chỉ id trong TRADER_ALLOWED_TG_IDS, chỉ chat riêng. Người khác (hoặc Pan
    trong nhóm) nhận đúng câu gợi ý như lệnh lạ, DB không đổi.
  - /autotrade ghi event bật/tắt (mốc C1) qua đúng hàm của CLI; bật ví đang
    bật không ghi event mới; tắt không đóng vị thế.
  - Không tin nhắn nào chứa key (kể cả bản đã mã hoá).
  - Cả 3 lệnh chạy được bằng một role CHỈ có quyền theo CỘT trên
    testnet_wallets (không đọc được cột key) — đúng bộ quyền sẽ cấp cho
    bot_rw (= agent/db_roles.COLUMN_MATRIX từ 2026-12-05). Truy vấn mọi cột bị
    Postgres từ chối.
"""

import secrets
from datetime import date, timedelta, timezone

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from telegram import Update

from bot.app import COMMANDS_HINT, build_application
from bot.config import load_settings
from conftest import integration_db_dsn
from data_pipeline import models as M
from tests.integration import test_trader_store as ts
from tests.telegram_fake import FakeTelegram, command_update
from trader import stats as TS
from trader import store as S

PAN, LA = 7, 8
AS_OF = ts.AS_OF  # 2026-12-03 10:00 UTC
SETTINGS = load_settings(
    {
        "TELEGRAM_BOT_TOKEN": "123:fake",
        "BOT_STRATEGY_VERSION": "v1.0",
        "POSTGRES_USER": "u",
        "POSTGRES_PASSWORD": "p",
        "POSTGRES_HOST": "h",
        "POSTGRES_PORT": "5432",
        "POSTGRES_DB": "d",
        "ALERT_BOT_TOKEN": "456:alert",
        "ALERT_CHAT_ID": "-100123",
        "BOT_USAGE_HASH_KEY": "k" * 64,
        "TRADER_ALLOWED_TG_IDS": str(PAN),
    }
)


def _t(dt) -> float:
    return dt.replace(tzinfo=timezone.utc).timestamp()


@pytest.fixture
def sf(db_session):
    return async_sessionmaker(db_session.bind, expire_on_commit=False)


async def _send(sf, *texts, user=PAN, chat_type="private"):
    fake = FakeTelegram()
    app = build_application(SETTINGS, sf, request=fake, updates_request=fake)
    async with app:
        for i, t in enumerate(texts, 1):
            u = command_update(i, user, t)
            u["message"]["chat"]["type"] = chat_type
            await app.process_update(Update.de_json(u, app.bot))
    return [m for _, m in fake.sent()]


async def _events(db_session, kind):
    r = await db_session.execute(
        select(M.TraderEvent).where(M.TraderEvent.kind == kind)
    )
    return list(r.scalars())


async def _setup_opened(db_session):
    """Ví công khai bật (có event bật trước AS_OF) + 1 lệnh đang mở + 1 ảnh chụp."""
    wid, sig, _ = await ts._opened(db_session)
    await S.set_autotrade(
        db_session, wid, True, reason="test", trader_version="t1",
        ts=_t(AS_OF - timedelta(hours=1)),
    )  # fmt: skip
    from decimal import Decimal as D

    from trader.exchange import Balance

    await S.record_balance(
        db_session, wid, Balance(D("5000"), D("4500")), D("12.5"),
        ts=_t(AS_OF + timedelta(minutes=30)),
    )  # fmt: skip
    return wid, sig


@pytest.mark.asyncio
async def test_nguoi_la_va_chat_nhom_bi_tu_choi(db_session, sf):
    await ts._wallet(db_session)
    for user, chat in ((LA, "private"), (PAN, "group")):
        sent = await _send(
            sf, "/autotrade cong-khai tat", "/vi_ds", "/laiLo", user=user,
            chat_type=chat,
        )  # fmt: skip
        assert sent == [COMMANDS_HINT] * 3
    w = await S.wallet_brief(db_session, "cong-khai")
    assert w.autotrade is True
    assert await _events(db_session, S.EV_AUTOTRADE_OFF) == []


@pytest.mark.asyncio
async def test_autotrade_tat_bat_ghi_event_moc_c1(db_session, sf):
    await ts._wallet(db_session)
    sent = await _send(
        sf,
        "/autotrade cong-khai tat bảo trì",
        "/autotrade cong-khai bat",
        "/autotrade cong-khai bat",
        "/autotrade khong-co bat",
        "/autotrade cong-khai",
    )
    assert "TẮT" in sent[0] and "KHÔNG bị đóng" in sent[0]
    assert "BẬT" in sent[1] and "từ lúc này" in sent[1]
    assert "đã bật sẵn" in sent[2]
    assert "không có ví tên 'khong-co'" in sent[3]
    assert sent[4].startswith("Cú pháp: /autotrade")
    (off,) = await _events(db_session, S.EV_AUTOTRADE_OFF)
    assert off.data == {"reason": "telegram /autotrade tat: bảo trì"}
    assert off.trader_version == "t1" and off.signal_id is None
    assert len(await _events(db_session, S.EV_AUTOTRADE_ON)) == 1  # bật 2 lần → 1 event
    w = await S.wallet_brief(db_session, "cong-khai")
    assert w.autotrade is True and w.disabled_reason is None


@pytest.mark.asyncio
async def test_vi_ds_va_lailo_khong_lo_key(db_session, sf):
    await _setup_opened(db_session)
    sent = await _send(sf, "/vi_ds", f"/laiLo cong-khai {AS_OF.date()}", "/laiLo")
    ds, day, today = sent
    assert "cong-khai (key ZD6J, CÔNG KHAI): auto-trade BẬT; 1 vị thế đang mở" in ds
    assert "số dư ví 5,000.00 USDT" in ds
    assert f"ngày {AS_OF.date()} UTC" in day
    assert "• Vào lệnh 1 · bỏ qua 0" in day and "đang mở 1" in day
    assert "C1: tín hiệu gửi người dùng lúc ví bật 1, có quyết định 1 ✓" in day
    assert "5,000.00 → 5,000.00 USDT (+0.00)" in day
    assert today.startswith("Ví cong-khai, ngày ") and "(ngày chưa hết)" in today
    for m in sent:
        assert "gAAAA" not in m  # token Fernet của key


@pytest.mark.asyncio
async def test_lailo_ten_sai_va_ngay_chua_toi(db_session, sf):
    await ts._wallet(db_session)
    future = date.today() + timedelta(days=2)
    sent = await _send(sf, "/laiLo khong-co", f"/laiLo {future}")
    assert sent[0] == "không có ví tên 'khong-co'"
    assert "chưa tới" in sent[1]


# ------------------------------------------------ quyền theo cột (bot_rw ở deploy)

COLS = "id, name, key_tail, is_public, autotrade, disabled_reason"


@pytest_asyncio.fixture
async def role_sf(db_session):
    """sessionmaker chạy bằng role CHỈ có quyền dự kiến cho bot_rw (lệnh trader)."""
    role = f"bot_trader_cols_test_{secrets.token_hex(3)}"
    admin = db_session.bind
    async with admin.begin() as c:
        for sql in (
            f"CREATE ROLE {role} NOLOGIN",
            f"GRANT USAGE ON SCHEMA public TO {role}",
            f"GRANT SELECT ({COLS}), UPDATE (autotrade, disabled_reason) "
            f"ON testnet_wallets TO {role}",
            f"GRANT SELECT ON testnet_trades, testnet_balance_snapshots, "
            f"signal_log, advisories TO {role}",
            f"GRANT SELECT, INSERT ON testnet_events TO {role}",
            f"GRANT USAGE ON SEQUENCE testnet_events_id_seq TO {role}",
        ):
            await c.execute(text(sql))
    eng = create_async_engine(
        integration_db_dsn(),
        poolclass=NullPool,
        connect_args={"server_settings": {"role": role}},
    )
    try:
        yield async_sessionmaker(eng, expire_on_commit=False)
    finally:
        await eng.dispose()
        async with admin.begin() as c:
            await c.execute(text(f"DROP OWNED BY {role}"))
            await c.execute(text(f"DROP ROLE {role}"))


@pytest.mark.asyncio
async def test_ba_lenh_chay_bang_quyen_theo_cot(db_session, role_sf):
    await _setup_opened(db_session)
    async with role_sf() as s:
        assert (
            (await s.execute(text("SELECT current_user")))
            .scalar_one()
            .startswith("bot_trader_cols_test_")
        )
        (ov,) = await TS.wallet_overview(s)
        assert ov.live == 1
        msg = await S.toggle_autotrade(
            s, "cong-khai", False, reason="telegram", trader_version="t1"
        )
        assert "TẮT" in msg
        ds = await TS.collect_day(
            s, wallet_name=None, strategy_version="v1.0", day=AS_OF.date(),
            now_ts=_t(AS_OF + timedelta(hours=2)),
        )  # fmt: skip
        assert ds.entered == 1
    # cùng role: đọc mọi cột (gồm key mã hoá) bị từ chối
    async with role_sf() as s:
        with pytest.raises(DBAPIError, match="permission denied"):
            await s.execute(select(M.TraderWallet))
