"""Chuỗi migration (alembic) phải sinh ra ĐÚNG schema của data_pipeline/models.py.

Vì sao cần: DB test tạo bảng bằng Base.metadata.create_all (conftest.py), còn
server tạo bảng bằng `alembic upgrade head`. Hai đường lệch nhau thì test xanh
trên schema mà prod không có (vd quên trigger append-only trong migration).
Đo 3/12/2026 trước khi viết test: 0 khác biệt trên mọi bảng → khẳng định giữ 0.

Chạy trên DB riêng `crypto_agent_migration_test` (tạo mới, xoá khi xong).
"""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import asyncpg
import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from data_pipeline.models import Base
from rag.config import get_db_dsn

REPO = Path(__file__).resolve().parents[2]
DB = "crypto_agent_migration_test"


def _url(database: str, driver: str):
    return make_url(get_db_dsn()).set(drivername=driver, database=database)


async def _admin(sql: str) -> None:
    c = await asyncpg.connect(
        _url("postgres", "postgresql").render_as_string(hide_password=False)
    )
    try:
        await c.execute(sql)
    finally:
        await c.close()


def _alembic(*args: str) -> None:
    env = {**os.environ, "POSTGRES_DB": DB}  # env.py đọc DSN qua get_db_dsn()
    r = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr[-2000:]


def _diff_and_triggers() -> tuple[list, set]:
    def work(conn):
        mc = MigrationContext.configure(conn, opts={"compare_type": True})
        diff = compare_metadata(mc, Base.metadata)
        trig = {
            r[0]
            for r in conn.execute(
                text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal")
            )
        }
        return diff, trig

    async def run():
        eng = create_async_engine(
            _url(DB, "postgresql+asyncpg").render_as_string(hide_password=False)
        )
        try:
            async with eng.connect() as conn:
                return await conn.run_sync(work)
        finally:
            await eng.dispose()

    return asyncio.run(run())


@pytest.fixture
def db_trong():
    assert DB.endswith("_test")
    asyncio.run(_admin(f'DROP DATABASE IF EXISTS "{DB}"'))
    asyncio.run(_admin(f'CREATE DATABASE "{DB}"'))
    yield
    asyncio.run(_admin(f'DROP DATABASE IF EXISTS "{DB}"'))


def _trigger_mong_doi() -> set:
    from data_pipeline import models as M

    tables = [t.name for t in M.APPEND_ONLY_TABLES + M.TESTNET_APPEND_ONLY_TABLES]
    return {f"{t}_{s}" for t in tables for s in ("no_update_delete", "no_truncate")}


def test_upgrade_head_khop_model_va_du_trigger(db_trong):
    _alembic("upgrade", "head")
    diff, trig = _diff_and_triggers()
    assert diff == []
    # compare_metadata không so trigger: kiểm riêng mọi bảng append-only
    assert _trigger_mong_doi() <= trig


def test_downgrade_roi_upgrade_lai_van_khop(db_trong):
    _alembic("upgrade", "head")
    _alembic("downgrade", "-1")
    _alembic("upgrade", "head")
    diff, trig = _diff_and_triggers()
    assert diff == [] and _trigger_mong_doi() <= trig
