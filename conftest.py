# conftest.py
"""
DSN của DB test — MỘT nguồn duy nhất (2026-11-20).

Trước đây DSN test nằm ở 3 chỗ: biến TEST_DATABASE_URL (đặt trong ~/.bashrc,
chép nguyên mật khẩu) và 2 hàm ghép tay trong test_sentiment_pipeline.py /
test_telegram_writer.py (mặc định im lặng localhost/5432). Đổi mật khẩu Postgres
29/10 chỉ sửa .env → TEST_DATABASE_URL giữ mật khẩu cũ → mọi integration test
dùng nó lỗi InvalidPasswordError (phát hiện 19/11). Giờ: lấy get_db_dsn() (5
biến POSTGRES_* bắt buộc, cùng nguồn với app) và CHỈ đổi tên DB.

Tính lúc gọi, không ở module level: unit test chạy được ở nơi không có .env
(cloud session). Fixture test chạy drop_all → tên DB PHẢI kết thúc "_test".
"""
import os
from typing import Optional

import pytest_asyncio
from dotenv import load_dotenv
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

load_dotenv()

from data_pipeline.models import (  # noqa: E402  Base thật, chứa TelegramChannel, OHLCV, TechnicalIndicator...
    Base,
)
from rag.config import get_db_dsn  # noqa: E402

TEST_DB_NAME = "crypto_agent_test"


def integration_db_dsn(driver: Optional[str] = "asyncpg") -> str:
    """
    DSN DB test từ cùng 5 biến POSTGRES_* của app, chỉ thay tên DB.
    driver="asyncpg" → postgresql+asyncpg://… ; None → postgresql://…
    (DatabaseWriter, run_ingestion nhận DSN thường). Không đặt tên test_* để
    pytest không thu nó làm test khi được import vào file test.
    """
    if os.environ.get("TEST_DATABASE_URL"):
        raise RuntimeError(
            "TEST_DATABASE_URL không còn dùng (2026-11-20): DSN test ghép từ "
            "POSTGRES_* trong .env. Xóa biến này khỏi môi trường (~/.bashrc)."
        )
    url = make_url(get_db_dsn()).set(
        drivername="postgresql" if driver is None else f"postgresql+{driver}",
        database=TEST_DB_NAME,
    )
    if not (url.database or "").endswith("_test"):
        raise RuntimeError(
            f"DB test phải kết thúc '_test' (drop_all): {url.database!r}"
        )
    return url.render_as_string(hide_password=False)


@pytest_asyncio.fixture
async def db_session():
    engine = create_async_engine(integration_db_dsn())

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()
