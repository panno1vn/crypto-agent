"""
tests/integration/test_channel_sync.py

2026-11-21 (D-2026-11-20d): catch-up Telegram theo danh sách kênh trong file,
mốc cho kênh mới, cảnh báo kênh lỗi theo đổi trạng thái. DB thật
(crypto_agent_test, schema dựng từ ORM); Telethon là biên mạng nên dùng
client GIẢ mô phỏng iter_messages (newest-first mặc định, reverse=True tăng
dần, min_id không gồm biên).
"""

from datetime import datetime, timezone
from types import SimpleNamespace

import asyncpg
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import create_async_engine

from agent.alerting import AlreadyAlerted
from conftest import integration_db_dsn
from data_pipeline.models import Base
from data_pipeline.telegram import historical_scraper
from data_pipeline.telegram.channel_sync import run_sync
from data_pipeline.telegram.historical_scraper import DatabaseWriter, TelegramMessage

TEXT = "BTC vượt kháng cự, thị trường đang rất sôi động hôm nay"


def _dsn() -> str:
    return integration_db_dsn(driver=None)


class FakeClient:
    """
    posts[channel] = {msg_id: text hoặc None (ảnh/sticker không chữ)}.
    errors[channel] = exception ném ra khi đọc kênh đó.
    """

    def __init__(self):
        self.posts: dict[str, dict[int, object]] = {}
        self.errors: dict[str, Exception] = {}

    def post(self, channel, ids, text=TEXT):
        self.posts.setdefault(channel, {}).update({i: text for i in ids})

    def iter_messages(self, channel, limit=None, **kw):
        async def gen():
            if channel in self.errors:
                raise self.errors[channel]
            ids = sorted(self.posts.get(channel, {}))
            if "min_id" in kw:
                ids = [i for i in ids if i > kw["min_id"]]
            ids = ids if kw.get("reverse") else list(reversed(ids))
            for i in ids[:limit]:
                yield SimpleNamespace(
                    id=i,
                    text=self.posts[channel][i],
                    views=1,
                    forwards=0,
                    date=datetime(2026, 11, 21, tzinfo=timezone.utc),
                )

        return gen()


class Alerts(list):
    def __call__(self, text):
        self.append(text)


@pytest.fixture(autouse=True)
def khong_ngu_that(monkeypatch):
    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(historical_scraper.asyncio, "sleep", no_sleep)


@pytest_asyncio.fixture
async def schema():
    engine = create_async_engine(integration_db_dsn())
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def _ids(channel) -> list[int]:
    conn = await asyncpg.connect(_dsn())
    try:
        rows = await conn.fetch(
            "SELECT id FROM telegram_messages WHERE channel_name = $1 ORDER BY id",
            channel,
        )
    finally:
        await conn.close()
    return [r["id"] for r in rows]


async def _state(channel):
    conn = await asyncpg.connect(_dsn())
    try:
        return await conn.fetchrow(
            "SELECT * FROM telegram_channel_state WHERE channel_name = $1", channel
        )
    finally:
        await conn.close()


async def test_kenh_moi_lay_moc_khong_keo_lich_su_roi_thu_tin_sau_moc(schema):
    client, alerts = FakeClient(), Alerts()
    client.post("kenh", range(1, 301))  # 300 tin lịch sử

    await run_sync(client, _dsn(), ["kenh"], alerts)
    assert await _ids("kenh") == [300]  # chỉ tin mốc
    st = await _state("kenh")
    assert st["baseline_msg_id"] == 300 and st["ok"] and st["baseline_at"]

    client.post("kenh", [301, 302])
    await run_sync(client, _dsn(), ["kenh"], alerts)
    assert await _ids("kenh") == [300, 301, 302]
    assert (await _state("kenh"))["baseline_msg_id"] == 300  # mốc không bị ghi đè
    assert alerts == []  # kênh mới chạy tốt: không báo


async def test_tin_moc_khong_co_chu_van_giu_moc(schema):
    # Tin mới nhất là ảnh → không vào telegram_messages. Nếu mốc chỉ dựa MAX(id)
    # thì lượt sau lại lấy mốc → mất tin đăng giữa 2 lượt.
    client, alerts = FakeClient(), Alerts()
    client.post("kenh", range(1, 51))
    client.post("kenh", [51], text=None)

    await run_sync(client, _dsn(), ["kenh"], alerts)
    assert await _ids("kenh") == []
    assert (await _state("kenh"))["baseline_msg_id"] == 51

    client.post("kenh", [52, 53])
    await run_sync(client, _dsn(), ["kenh"], alerts)
    assert await _ids("kenh") == [52, 53]


async def test_kenh_rong_moc_0_sau_do_thu_tu_tin_dau(schema):
    client, alerts = FakeClient(), Alerts()
    await run_sync(client, _dsn(), ["kenh"], alerts)
    assert (await _state("kenh"))["baseline_msg_id"] == 0

    client.post("kenh", [1, 2])
    await run_sync(client, _dsn(), ["kenh"], alerts)
    assert await _ids("kenh") == [1, 2]


async def test_kenh_da_co_tin_trong_db_khong_lay_moc(schema):
    # DB local có lịch sử kênh cũ, chưa có dòng state → đi tiếp từ MAX(id).
    writer = DatabaseWriter(dsn=_dsn())
    await writer.connect()
    await writer.write(
        TelegramMessage(
            id=10,
            channel_name="kenh",
            message_text=TEXT,
            created_at=datetime(2026, 11, 1),
        )
    )
    await writer.flush_remaining()
    await writer.close()

    client, alerts = FakeClient(), Alerts()
    client.post("kenh", range(1, 14))
    await run_sync(client, _dsn(), ["kenh"], alerts)
    assert await _ids("kenh") == [10, 11, 12, 13]
    assert (await _state("kenh"))["baseline_msg_id"] is None


async def test_mot_kenh_loi_bao_mot_lan_kenh_khac_van_chay(schema):
    client, alerts = FakeClient(), Alerts()
    client.post("tot", [1])
    client.post("hong", [1])
    await run_sync(client, _dsn(), ["tot", "hong"], alerts)  # lượt mốc

    client.errors["hong"] = RuntimeError("UsernameInvalidError giả")
    client.post("tot", [2])
    await run_sync(client, _dsn(), ["tot", "hong"], alerts)  # không raise
    assert await _ids("tot") == [1, 2]
    assert len(alerts) == 1 and "🔴 hong" in alerts[0]
    st = await _state("hong")
    assert not st["ok"] and "UsernameInvalidError" in st["detail"]
    since_loi = st["since"]

    client.post("tot", [3])
    await run_sync(client, _dsn(), ["tot", "hong"], alerts)  # vẫn lỗi
    assert len(alerts) == 1  # không báo lặp mỗi 15 phút
    assert (await _state("hong"))["since"] == since_loi
    assert await _ids("tot") == [1, 2, 3]

    del client.errors["hong"]
    client.post("hong", [2])
    await run_sync(client, _dsn(), ["tot", "hong"], alerts)
    assert len(alerts) == 2 and "✅ hong chạy lại" in alerts[1]
    assert await _ids("hong") == [1, 2]


async def test_moi_kenh_loi_thi_do_nhung_khong_bao_lap(schema):
    client, alerts = FakeClient(), Alerts()
    for ch in ("a", "b"):
        client.post(ch, [1])
        client.errors[ch] = ConnectionError("mạng hỏng")

    with pytest.raises(AlreadyAlerted, match="cả 2 kênh lỗi"):
        await run_sync(client, _dsn(), ["a", "b"], alerts)
    assert len(alerts) == 1 and "🔴 a" in alerts[0] and "🔴 b" in alerts[0]

    with pytest.raises(AlreadyAlerted):
        await run_sync(client, _dsn(), ["a", "b"], alerts)
    assert len(alerts) == 1
