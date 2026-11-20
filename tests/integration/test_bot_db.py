"""
tests/integration/test_bot_db.py

Bot Telegram trên Postgres THẬT (crypto_agent_test, cùng DSN với conftest.py)
+ Telegram API giả lập ở lớp HTTP (tests/telegram_fake.py). Kiểm:
- luồng /start → /dongy → /tinhieu: chưa đồng ý thì không trả tín hiệu;
  bảng giá lấy từ signal_log; chỉ sổ của BOT_STRATEGY_VERSION
- /theodoi bật/tắt; /ketqua có số âm
- vòng đẩy: lần đầu đặt mốc (không gửi lịch sử), chỉ gửi should_trade cho
  người đã đồng ý + theo dõi, lỗi một người không dừng vòng, người chặn bot bị
  tắt theo dõi, chạy lại không gửi trùng, tín hiệu cũ không đẩy.
- nhịp (bot_heartbeat): ghi mỗi vòng, đếm tin gửi lỗi (không tính chặn bot),
  vòng lỗi ghi tên lỗi mà không cập nhật last_ok_at.
"""

import asyncio
import time
from datetime import datetime, timedelta

import pytest_asyncio
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from telegram import Update

from bot import texts
from bot.app import build_application, make_sender
from bot.config import load_settings
from bot.push import CURSOR_NAME, PUSH_HEADER, push_loop, push_once
from conftest import integration_db_dsn
from data_pipeline.models import (
    BOT_HEARTBEAT_PUSH,
    Advisory,
    Base,
    BotHeartbeat,
    BotPushCursor,
    BotUser,
    SignalLog,
    SignalOutcome,
)
from tests.telegram_fake import FakeTelegram, command_update

VERSION = "v1.0-dev"
SHA = texts.disclaimer_sha256()
AS_OF = datetime(2026, 10, 27, 14, 0)
NOW = AS_OF + timedelta(minutes=36)
SETTINGS = load_settings(
    {
        "TELEGRAM_BOT_TOKEN": "123:fake",
        "BOT_STRATEGY_VERSION": VERSION,
        "POSTGRES_USER": "u",
        "POSTGRES_PASSWORD": "p",
        "POSTGRES_HOST": "h",
        "POSTGRES_PORT": "5432",
        "POSTGRES_DB": "d",
    }
)


@pytest_asyncio.fixture
async def sf():
    engine = create_async_engine(integration_db_dsn())
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


def _signal(**over) -> dict:
    row = {
        "as_of": AS_OF,
        "coin": "BTCUSDT",
        "strategy_version": VERSION,
        "strategy_hash": "a" * 64,
        "code_version": "src-test",
        "direction": "long",
        "confidence": 0.7123,
        "should_trade": True,
        "technical_score": 0.8,
        "sentiment_score": None,
        "news_score": None,
        "sentiment_available": False,
        "news_status": "no_data",
        "entry_price": 67234.56,
        "stop_loss": 66000.0,
        "take_profit": 69703.68,
        "rr_ratio": 2.0,
        "risk_level": "medium",
        # close (agent/ledger.log_signals ghi): bot hiển thị giá lúc tín hiệu (2026-11-19)
        "inputs": {
            "candle_open": {"1h": (AS_OF - timedelta(hours=1)).isoformat()},
            "close": 67234.56,
        },
        "created_ts": time.time(),
    }
    row.update(over)
    return row


NO_TRADE = dict(
    direction="neutral",
    should_trade=False,
    entry_price=None,
    stop_loss=None,
    take_profit=None,
    rr_ratio=None,
    risk_level=None,
)


async def add_signal(sf, with_advisory=True, message=None, **over) -> tuple[int, int]:
    async with sf() as s:
        sid = (
            await s.execute(
                insert(SignalLog).values(**_signal(**over)).returning(SignalLog.id)
            )
        ).scalar_one()
        aid = None
        if with_advisory:
            aid = (
                await s.execute(
                    insert(Advisory)
                    .values(
                        signal_id=sid,
                        message=message
                        or "Xu hướng tăng. Đây không phải lời khuyên đầu tư.",
                        explanation_status="ok",
                        model="qwen2.5:3b",
                        prompt_sha256="b" * 64,
                        news_ids=[],
                        llm_latency_s=1.0,
                        created_ts=time.time(),
                    )
                    .returning(Advisory.id)
                )
            ).scalar_one()
        await s.commit()
    return sid, aid


async def add_user(sf, uid, *, consent=True, sha=SHA, subscribed=True):
    async with sf() as s:
        s.add(
            BotUser(
                telegram_user_id=uid,
                consent_at=NOW if consent else None,
                consent_text_sha256=sha if consent else None,
                subscribed=subscribed,
                created_at=NOW,
                updated_at=NOW,
            )
        )
        await s.commit()


async def talk(sf, *messages: tuple[int, str]) -> list[tuple[int, str]]:
    fake = FakeTelegram()
    app = build_application(SETTINGS, sf, request=fake, updates_request=fake)
    async with app:
        for i, (uid, text) in enumerate(messages, start=1):
            await app.process_update(
                Update.de_json(command_update(i, uid, text), app.bot)
            )
    return fake.sent()


# --------------------------------------------------------------------------
# Lệnh
# --------------------------------------------------------------------------


async def test_chua_dong_y_thi_khong_tra_tin_hieu(sf):
    await add_signal(sf)
    sent = await talk(
        sf, (7, "/tinhieu btc"), (7, "/dongy"), (7, "/theodoi"), (7, "/ketqua")
    )
    assert [t for _, t in sent[:3]] == [
        texts.NEED_CONSENT,
        texts.NEED_START,  # chưa /start → chưa được hiển thị điều khoản
        texts.NEED_CONSENT,
    ]
    # /ketqua công khai (Pan chốt 2026-10-27): người chưa đồng ý vẫn xem được
    assert "Chưa có tín hiệu nào" in sent[3][1]


async def test_start_dongy_ghi_hash_dieu_khoan_roi_tra_bang_gia_tu_so(sf):
    await add_signal(sf, message="Giá vào 70000. Đây không phải lời khuyên đầu tư.")
    await add_signal(sf, as_of=AS_OF - timedelta(hours=1), entry_price=1.0,
                     stop_loss=0.9, take_profit=1.2)  # fmt: skip
    await add_signal(sf, strategy_version="v9.9", as_of=AS_OF + timedelta(hours=1))
    sent = await talk(sf, (7, "/start"), (7, "/dongy"), (7, "/tinhieu BTC"))
    assert sent[0][1] == texts.INTRO + "\n\n" + texts.DISCLAIMER
    assert sent[1][1] == texts.CONSENT_OK
    detail = sent[2][1]
    # mốc mới nhất CỦA ĐÚNG version (bỏ v9.9 dù mới hơn), giá từ sổ
    assert "14:00 27/10/2026 UTC" in detail and VERSION in detail
    assert "Vào lệnh:  67,234.56" in detail and "Chốt lời:  69,703.68" in detail
    async with sf() as s:
        u = await s.get(BotUser, 7)
    assert u.consent_text_sha256 == SHA and u.consent_at is not None
    assert u.subscribed is False


async def test_tinhieu_khong_coin_tom_tat_va_coin_sai(sf):
    await add_user(sf, 7)
    await add_signal(sf)
    await add_signal(sf, coin="ETHUSDT", **NO_TRADE)
    sent = await talk(sf, (7, "/tinhieu"), (7, "/tinhieu doge"), (7, "/tinhieu sol"))
    summary = sent[0][1]
    assert summary.index("BTC 14:00") < summary.index("ETH 14:00")
    assert "Bot chỉ theo dõi" in sent[1][1]
    assert sent[2][1] == f"Chưa có tín hiệu SOLUSDT trong sổ chiến lược {VERSION}."


async def test_dieu_khoan_doi_thi_phai_dong_y_lai(sf):
    await add_user(sf, 7, sha="0" * 64)
    await add_signal(sf)
    sent = await talk(sf, (7, "/tinhieu btc"))
    assert sent == [(7, texts.NEED_CONSENT)]


async def test_theodoi_bat_tat(sf):
    await add_user(sf, 7, subscribed=False)
    sent = await talk(sf, (7, "/theodoi"), (7, "/theodoi"))
    assert [t for _, t in sent] == [texts.SUBSCRIBED_ON, texts.SUBSCRIBED_OFF]
    async with sf() as s:
        assert (await s.get(BotUser, 7)).subscribed is False


async def test_ketqua_co_so_am_va_chi_version_cua_bot(sf):
    # user 7 KHÔNG có trong bot_users (chưa /start, chưa /dongy): /ketqua công khai
    sid, _ = await add_signal(sf)
    sid2, _ = await add_signal(sf, coin="ETHUSDT")
    other, _ = await add_signal(sf, strategy_version="v9.9")
    async with sf() as s:
        for signal_id, outcome, ret in ((sid, "sl", -2.04), (sid2, "expired", -0.5),
                                        (other, "tp", 50.0)):  # fmt: skip
            await s.execute(
                insert(SignalOutcome).values(
                    signal_id=signal_id,
                    evaluator_version="e2",
                    outcome=outcome,
                    exit_time=AS_OF + timedelta(hours=5),
                    exit_price=66000.0,
                    return_pct=ret,
                    bh_return_pct=-1.8,
                    bars_to_exit=20,
                    fwd_return_4h=-0.5,
                    fwd_return_24h=-1.0,
                    fwd_return_72h=-1.5,
                    evaluated_ts=time.time(),
                )
            )
        await s.commit()
    [(_, text)] = await talk(sf, (7, "/ketqua"))
    assert "có lệnh: 2" in text
    assert "-1.27%" in text  # (−2.04 − 0.5) / 2; lệnh v9.9 (+50 %) không lẫn vào
    assert "+50" not in text
    assert "cùng phí): TB -1.80%" in text


async def test_ketqua_chua_co_du_lieu(sf):
    await add_user(sf, 7)
    [(_, text)] = await talk(sf, (7, "/ketqua"))
    assert "Chưa có tín hiệu nào" in text


# --------------------------------------------------------------------------
# Đẩy tin
# --------------------------------------------------------------------------


async def push(sf, fake=None, now=NOW):
    fake = fake or FakeTelegram()
    app = build_application(SETTINGS, sf, request=fake, updates_request=fake)
    async with app:
        report = await push_once(
            sf,
            make_sender(app),
            strategy_version=VERSION,
            consent_sha256=SHA,
            now=now,
        )
    return report, fake


async def cursor(sf):
    async with sf() as s:
        return (await s.get(BotPushCursor, CURSOR_NAME)).last_advisory_id


async def test_lan_dau_dat_moc_khong_gui_lich_su(sf):
    await add_user(sf, 7)
    _, aid = await add_signal(sf)
    report, fake = await push(sf)
    assert report.cursor_initialized and fake.sent() == []
    assert await cursor(sf) == aid


async def test_day_dung_nguoi_loi_mot_nguoi_khong_dung_vong(sf):
    await add_user(sf, 1)  # nhận
    await add_user(sf, 2)  # chặn bot → tắt theo dõi
    await add_user(sf, 3)  # lỗi khác → bỏ qua, vẫn gửi người sau
    await add_user(sf, 4)  # nhận
    await add_user(sf, 5, subscribed=False)
    await add_user(sf, 6, consent=False, subscribed=True)
    await add_user(sf, 8, sha="0" * 64)  # đồng ý điều khoản cũ
    await push(sf)  # đặt mốc = 0
    _, a_trade = await add_signal(sf)
    _, a_none = await add_signal(sf, coin="ETHUSDT", **NO_TRADE)
    _, a_other = await add_signal(sf, coin="SOLUSDT", strategy_version="v9.9")
    fake = FakeTelegram()
    fake.forbidden_chats.add(2)
    fake.broken_chats.add(3)
    report, fake = await push(sf, fake)
    assert [c for c, _ in fake.sent()] == [1, 4]
    text = fake.sent()[0][1]
    assert text.startswith(PUSH_HEADER) and "Vào lệnh:  67,234.56" in text
    assert report.pushed_advisories == [a_trade]
    assert report.blocked == [2] and report.failed == 1
    assert await cursor(sf) == a_none  # v9.9 không thuộc sổ của bot
    async with sf() as s:
        assert (await s.get(BotUser, 2)).subscribed is False
        assert (await s.get(BotUser, 1)).subscribed is True
    # chạy lại: không gửi trùng
    report2, fake2 = await push(sf)
    assert fake2.sent() == [] and report2.advisories_seen == 0
    assert a_other > a_none


async def test_tin_hieu_cu_khong_day_nhung_moc_van_tien(sf):
    await add_user(sf, 1)
    await push(sf)
    _, aid = await add_signal(sf)
    report, fake = await push(sf, now=AS_OF + timedelta(hours=5))
    assert fake.sent() == [] and report.skipped_stale == [aid]
    assert await cursor(sf) == aid


async def test_khong_co_advisory_moi_thi_khong_lam_gi(sf):
    await push(sf)
    report, fake = await push(sf)
    assert report.advisories_seen == 0 and fake.sent() == []
    async with sf() as s:
        rows = (await s.execute(select(BotPushCursor))).scalars().all()
    assert len(rows) == 1


# --------------------------------------------------------------------------
# Nhịp (bot_heartbeat) cho dag_monitor
# --------------------------------------------------------------------------


async def loop(sf, fake, *, cycles, now=NOW):
    app = build_application(SETTINGS, sf, request=fake, updates_request=fake)
    async with app:
        await push_loop(
            sf,
            make_sender(app),
            strategy_version=VERSION,
            consent_sha256=SHA,
            stop=asyncio.Event(),
            interval_s=0,
            clock=lambda: now,
            max_cycles=cycles,
        )


async def heartbeat(sf):
    async with sf() as s:
        return await s.get(BotHeartbeat, BOT_HEARTBEAT_PUSH)


async def test_nhip_ghi_moi_vong_va_dem_tin_gui_loi(sf):
    await add_user(sf, 1)  # nhận
    await add_user(sf, 2)  # chặn bot → KHÔNG tính là gửi lỗi
    await add_user(sf, 3)  # lỗi khác → tính
    await loop(sf, FakeTelegram(), cycles=1)  # đặt mốc
    hb = await heartbeat(sf)
    assert hb.started_at == hb.beat_at == hb.last_ok_at == NOW
    assert hb.failed_sends == 0 and hb.last_failed_at is None
    await add_signal(sf)
    fake = FakeTelegram()
    fake.forbidden_chats.add(2)
    fake.broken_chats.add(3)
    later = NOW + timedelta(minutes=1)
    await loop(sf, fake, cycles=1, now=later)
    hb = await heartbeat(sf)
    assert [c for c, _ in fake.sent()] == [1]
    assert hb.failed_sends == 1 and hb.last_failed_at == later
    assert hb.beat_at == hb.last_ok_at == later and hb.last_error is None


async def test_nhip_vong_loi_ghi_ten_loi_khong_cap_nhat_last_ok(sf):
    await add_user(sf, 1)
    await loop(sf, FakeTelegram(), cycles=1)  # đặt mốc, vòng ok
    await add_signal(sf, inputs={})  # sổ thiếu watermark → format_signal raise
    later = NOW + timedelta(minutes=2)
    await loop(sf, FakeTelegram(), cycles=2, now=later)
    hb = await heartbeat(sf)
    assert hb.beat_at == later and hb.last_ok_at == NOW
    assert hb.last_error == "ValueError" and hb.failed_sends == 0
