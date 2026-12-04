"""
bot/app.py nối với python-telegram-bot THẬT; chỉ lớp HTTP là giả
(tests/telegram_fake.py). Các lệnh cần DB nằm ở
tests/integration/test_bot_db.py.
"""

import asyncio

import pytest
from telegram import Update

from bot import texts
from bot.app import (
    COMMANDS_HINT,
    ERROR_REPLY,
    build_application,
    initialize_or_raise,
    make_alert_bot,
    make_forwarder,
    make_sender,
)
from bot.config import BotConfigError, load_settings
from bot.push import UserBlocked, push_loop
from tests.telegram_fake import FakeTelegram, command_update

SETTINGS = load_settings(
    {
        "TELEGRAM_BOT_TOKEN": "123:fake",
        "BOT_STRATEGY_VERSION": "v1.0-dev",
        "POSTGRES_USER": "u",
        "POSTGRES_PASSWORD": "p",
        "POSTGRES_HOST": "h",
        "POSTGRES_PORT": "5432",
        "POSTGRES_DB": "d",
        "ALERT_BOT_TOKEN": "456:alert",
        "ALERT_CHAT_ID": "-100123",
        "BOT_USAGE_HASH_KEY": "kkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkk",
        "TRADER_ALLOWED_TG_IDS": "7",
    }
)


def db_down():
    raise ConnectionRefusedError("Postgres không chạy (giả lập)")


async def run_updates(app, fake, *updates):
    async with app:
        for u in updates:
            await app.process_update(Update.de_json(u, app.bot))
    return fake.sent()


async def test_cachhoatdong_khong_can_db(caplog):
    fake = FakeTelegram()
    app = build_application(SETTINGS, db_down, request=fake, updates_request=fake)
    sent = await run_updates(app, fake, command_update(1, 7, "/cachhoatdong"))
    assert sent == [(7, texts.HOW_IT_WORKS)]
    # đếm lượt (D) cần DB: lỗi phải vào log, nhưng không làm hỏng lệnh
    assert any("không ghi được lượt dùng lệnh 'cachhoatdong'" in r.message
               for r in caplog.records)  # fmt: skip


async def test_tin_nhan_thuong_tra_danh_sach_lenh():
    fake = FakeTelegram()
    app = build_application(SETTINGS, db_down, request=fake, updates_request=fake)
    sent = await run_updates(app, fake, command_update(1, 7, "chào bot"))
    assert sent == [(7, COMMANDS_HINT)]


async def test_loi_db_thi_bao_nguoi_dung_va_khong_nuot_loi(caplog):
    fake = FakeTelegram()
    app = build_application(SETTINGS, db_down, request=fake, updates_request=fake)
    sent = await run_updates(app, fake, command_update(1, 7, "/tinhieu btc"))
    assert sent == [(7, ERROR_REPLY)]
    assert any("handler lỗi" in r.message for r in caplog.records)


async def test_sender_doi_forbidden_thanh_userblocked():
    fake = FakeTelegram()
    fake.forbidden_chats.add(8)
    app = build_application(SETTINGS, db_down, request=fake, updates_request=fake)
    async with app:
        send = make_sender(app)
        await send(7, "xin chào")
        with pytest.raises(UserBlocked):
            await send(8, "xin chào")
    assert fake.sent() == [(7, "xin chào")]


async def test_vong_day_tin_loi_mot_vong_van_chay_tiep(caplog):
    async def never(uid, text):
        raise AssertionError("không được gửi khi DB lỗi")

    stop = asyncio.Event()
    await push_loop(
        db_down,
        never,
        strategy_version="v1.0-dev",
        consent_sha256="x",
        forward=lambda text: never(0, text),
        stop=stop,
        interval_s=0,
        max_cycles=3,
    )
    errors = [r for r in caplog.records if "vòng đẩy tin lỗi" in r.message]
    assert len(errors) == 3
    # bước chuyển góp ý chạy riêng, cũng lỗi riêng, không chặn vòng
    fwd = [r for r in caplog.records if "vòng chuyển góp ý lỗi" in r.message]
    assert len(fwd) == 3


async def test_vong_day_tin_dung_khi_stop():
    stop = asyncio.Event()
    stop.set()
    await asyncio.wait_for(
        push_loop(
            db_down,
            None,
            strategy_version="v",
            consent_sha256="x",
            forward=None,
            stop=stop,
        ),
        timeout=1,
    )


class RejectToken(FakeTelegram):
    """getMe trả 401 như Telegram thật khi token sai."""

    async def do_request(self, url, method, request_data=None, **kw):
        if url.endswith("/getMe"):
            return self._err(401, "Unauthorized")
        return await super().do_request(url, method, request_data, **kw)


async def test_token_sai_bao_ten_bien_khong_lo_token():
    # PTB gốc: InvalidToken("The token `<token>` was rejected...") → docker logs
    bot = make_alert_bot(SETTINGS, request=RejectToken())
    with pytest.raises(BotConfigError) as e:
        await initialize_or_raise(bot, "ALERT_BOT_TOKEN")
    assert "ALERT_BOT_TOKEN" in str(e.value)
    assert "456:alert" not in str(e.value)
    assert e.value.__cause__ is None and e.value.__suppress_context__


async def test_token_sai_bot_chinh_cung_khong_lo_token():
    fake = RejectToken()
    app = build_application(SETTINGS, db_down, request=fake, updates_request=fake)
    with pytest.raises(BotConfigError) as e:
        await initialize_or_raise(app, "TELEGRAM_BOT_TOKEN")
    assert "123:fake" not in str(e.value)


async def test_chuyen_gop_y_gui_vao_chat_canh_bao():
    fake = FakeTelegram()
    bot = make_alert_bot(SETTINGS, request=fake)
    async with bot:
        await make_forwarder(bot, SETTINGS.alert_chat_id)("💬 góp ý")
    assert fake.sent() == [(-100123, "💬 góp ý")]
