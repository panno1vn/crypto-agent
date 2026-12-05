"""
tests/integration/test_db_roles.py

Lớp 2 của sổ (agent/db_roles.py) trên Postgres THẬT (crypto_agent_test):
- apply() cấp đúng MATRIX, check() rỗng, chạy lại ra cùng ACL;
- code GHI THẬT của từng DAG, của bot và của trader chạy được bằng role hạn
  chế — ma trận được ĐO bằng chính code app, không chỉ suy từ grep;
- quyền THEO CỘT (bot trên testnet_wallets): đọc/bật tắt được, cột key bị chặn;
  2 tính chất Postgres thiết kế dựa vào được kiểm ở đây, không suy từ tài liệu;
- role app bị chặn ở bước kiểm quyền ("permission denied"), không phải ở
  trigger. Trigger raise CÙNG SQLSTATE 42501 (insufficient_privilege) → phân
  biệt hai lớp bằng câu thông báo, không bằng loại exception.

Role là đối tượng CẤP CLUSTER (dùng chung mọi DB): tên *_test để không đụng
role prod nếu cluster dev sau này cũng có crypto_app. Teardown xóa sạch.
"""

import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import asyncpg
import pytest
import pytest_asyncio
from sqlalchemy import insert, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from agent import db_roles
from agent.evaluator import evaluate_due
from agent.ledger import insert_advisory_row, insert_signal_rows
from agent.ledger_export import export_through
from agent.monitor import (
    CheckResult,
    check_advisories,
    check_bot,
    check_evaluator,
    check_ledger,
    check_ohlcv,
    check_sentiment_backlog,
    check_signal_log,
    check_telegram,
    save_and_diff,
)
from bot import db as bot_db
from conftest import TEST_DB_NAME, integration_db_dsn
from data_pipeline import models as M
from data_pipeline.binance import ohlcv_pipeline
from data_pipeline.models import OHLCV, Base, SignalLog
from data_pipeline.telegram.historical_scraper import DatabaseWriter, TelegramMessage
from nlp.schemas import SentimentResult
from nlp.sentiment_pipeline import process_unprocessed_messages
from technical_analysis.indicator_pipeline import calculate_and_save_indicators
from tests.integration import test_trader_run as tr
from tests.integration.test_evaluator_db import DUE
from tests.integration.test_evaluator_db import _ohlcv as eval_ohlcv
from tests.integration.test_evaluator_db import _signal as eval_signal
from tests.integration.test_indicator_pipeline import make_fake_ohlcv
from tests.integration.test_signal_ledger import _signal as ledger_signal
from trader import stats as trader_stats
from trader import store as trader_store

NAMES = db_roles.RoleNames(
    app="crypto_app_test",
    bot="bot_rw_test",
    trader="trader_rw_test",
    airflow="airflow_meta_test",
)
AIRFLOW_DB = "crypto_agent_airflow_test"
NOW = datetime(2026, 11, 20, 12, 0)


def _role_dsn(owner, pw, kind, driver=None, database=None) -> str:
    url = make_url(owner).set(
        drivername="postgresql" if driver is None else f"postgresql+{driver}",
        username=getattr(NAMES, kind),
        password=pw[kind],
    )
    if database:
        url = url.set(database=database)
    return url.render_as_string(hide_password=False)


@dataclass
class Ctx:
    owner: str  # DSN superuser (postgresql://)
    pw: dict[str, str]
    app_engine: AsyncEngine
    bot_engine: AsyncEngine
    trader_engine: AsyncEngine

    def dsn(self, kind: str, database: str | None = None) -> str:
        return _role_dsn(self.owner, self.pw, kind, database=database)

    def factory(self, engine: AsyncEngine):
        return async_sessionmaker(engine, expire_on_commit=False)


async def _admin(sql: str, database: str | None = None) -> None:
    conn = await asyncpg.connect(integration_db_dsn(None), database=database)
    try:
        await conn.execute(sql)
    finally:
        await conn.close()


async def _drop_roles() -> None:
    conn = await asyncpg.connect(integration_db_dsn(None))
    try:
        await conn.execute(f"DROP DATABASE IF EXISTS {AIRFLOW_DB} WITH (FORCE)")
        for _, role in NAMES.items():
            if await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", role):
                await conn.execute(f"DROP OWNED BY {role}")  # quyền ở DB này + DB-level
                await conn.execute(f"DROP ROLE {role}")
        await conn.execute(
            f"GRANT CONNECT, TEMPORARY ON DATABASE {TEST_DB_NAME} TO PUBLIC"
        )
    finally:
        await conn.close()


@pytest_asyncio.fixture
async def ctx():
    owner = integration_db_dsn(None)
    pw = {k: secrets.token_hex(32) for k in db_roles.PASSWORD_ENV}
    owner_engine = create_async_engine(integration_db_dsn())
    async with owner_engine.begin() as c:
        await c.run_sync(Base.metadata.create_all)
    await _drop_roles()  # lượt trước chết giữa chừng
    await _admin(f"CREATE DATABASE {AIRFLOW_DB}")
    await db_roles.apply(owner, pw, names=NAMES, airflow_db=AIRFLOW_DB)
    c = Ctx(
        owner,
        pw,
        create_async_engine(_role_dsn(owner, pw, "app", "asyncpg")),
        create_async_engine(_role_dsn(owner, pw, "bot", "asyncpg")),
        create_async_engine(_role_dsn(owner, pw, "trader", "asyncpg")),
    )
    try:
        yield c
    finally:
        await c.app_engine.dispose()
        await c.bot_engine.dispose()
        await c.trader_engine.dispose()
        async with owner_engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await owner_engine.dispose()
        await _drop_roles()


async def _denied(dsn: str, sql: str) -> str:
    conn = await asyncpg.connect(dsn)
    try:
        with pytest.raises(asyncpg.PostgresError) as e:
            await conn.execute(sql)
        return str(e.value)
    finally:
        await conn.close()


# --------------------------------------------------------------------------
# apply / check
# --------------------------------------------------------------------------


async def _acl_snapshot() -> list:
    conn = await asyncpg.connect(integration_db_dsn(None))
    try:
        return [
            tuple(r)
            for r in await conn.fetch(
                "SELECT c.relname, c.relacl::text FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' ORDER BY 1"
            )
        ]
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_apply_xong_check_rong_chay_lai_cung_acl(ctx):
    assert await db_roles.check(ctx.owner, names=NAMES, airflow_db=AIRFLOW_DB) == []
    before = await _acl_snapshot()
    await db_roles.apply(ctx.owner, ctx.pw, names=NAMES, airflow_db=AIRFLOW_DB)
    assert await _acl_snapshot() == before
    assert await db_roles.check(ctx.owner, names=NAMES, airflow_db=AIRFLOW_DB) == []


@pytest.mark.asyncio
async def test_check_bat_troi_lech_apply_keo_ve(ctx):
    await _admin(f"GRANT UPDATE ON signal_log TO {NAMES.app}")
    await _admin(f"GRANT pg_write_all_data TO {NAMES.bot}")
    await _admin(f"ALTER ROLE {NAMES.app} CREATEDB")
    await _admin(f"GRANT CONNECT ON DATABASE {TEST_DB_NAME} TO PUBLIC")
    errors = "\n".join(
        await db_roles.check(ctx.owner, names=NAMES, airflow_db=AIRFLOW_DB)
    )
    assert f"{NAMES.app} CÓ UPDATE trên bảng signal_log" in errors
    assert f"{NAMES.bot} là thành viên role pg_write_all_data" in errors
    assert "rolcreatedb" in errors
    assert f"{NAMES.airflow} CÓ CONNECT trên database {TEST_DB_NAME}" in errors

    await db_roles.apply(ctx.owner, ctx.pw, names=NAMES, airflow_db=AIRFLOW_DB)
    assert await db_roles.check(ctx.owner, names=NAMES, airflow_db=AIRFLOW_DB) == []


async def _fetchval(sql: str, *args):
    conn = await asyncpg.connect(integration_db_dsn(None))
    try:
        return await conn.fetchval(sql, *args)
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_chi_quyen_cot_thi_has_table_privilege_sai(ctx):
    # Tính chất 1 thiết kế dựa vào: check() so mức BẢNG bằng has_table_privilege;
    # nếu hàm này ĐÚNG khi chỉ có quyền cột thì check báo bot "CÓ SELECT" sai.
    bot = NAMES.bot
    assert (
        await _fetchval(
            "SELECT has_table_privilege($1, 'testnet_wallets', 'SELECT')", bot
        )
        is False
    )
    assert (
        await _fetchval(
            "SELECT has_any_column_privilege($1, 'testnet_wallets', 'SELECT')", bot
        )
        is True
    )
    for col, exp in (("name", True), ("autotrade", True), ("api_key_enc", False),
                     ("private_key_enc", False)):  # fmt: skip
        assert (
            await _fetchval(
                "SELECT has_column_privilege($1, 'testnet_wallets', $2, 'SELECT')",
                bot,
                col,
            )
            is exp
        ), col


@pytest.mark.asyncio
async def test_quyen_cot_cap_tay_bi_check_bat_va_apply_thu_hoi(ctx):
    # Tính chất 2: REVOKE ALL ON ALL TABLES thu hồi cả quyền cột → apply đưa
    # về đúng ma trận dù ai đó cấp tay quyền đọc cột key.
    await _admin(f"GRANT SELECT (api_key_enc) ON testnet_wallets TO {NAMES.bot}")
    await _admin(f"GRANT UPDATE (kind) ON testnet_events TO {NAMES.trader}")
    await _admin(f"REVOKE UPDATE (autotrade) ON testnet_wallets FROM {NAMES.bot}")
    errors = "\n".join(
        await db_roles.check(ctx.owner, names=NAMES, airflow_db=AIRFLOW_DB)
    )
    assert f"{NAMES.bot} CÓ SELECT trên cột testnet_wallets.api_key_enc" in errors
    assert f"{NAMES.trader} CÓ UPDATE trên cột testnet_events.kind" in errors
    assert f"{NAMES.bot} THIẾU UPDATE trên cột testnet_wallets.autotrade" in errors

    await db_roles.apply(ctx.owner, ctx.pw, names=NAMES, airflow_db=AIRFLOW_DB)
    assert await db_roles.check(ctx.owner, names=NAMES, airflow_db=AIRFLOW_DB) == []
    assert (
        await _fetchval(
            "SELECT has_column_privilege($1, 'testnet_wallets', 'api_key_enc', 'SELECT')",
            NAMES.bot,
        )
        is False
    )


@pytest.mark.asyncio
async def test_bang_ngoai_matrix_thi_dung_truoc_khi_doi_gi(ctx):
    await _admin(f"GRANT UPDATE ON signal_log TO {NAMES.app}")  # dấu vết
    await _admin("CREATE TABLE bang_moi_chua_cap_quyen (i int)")
    try:
        with pytest.raises(RuntimeError, match="bang_moi_chua_cap_quyen"):
            await db_roles.apply(ctx.owner, ctx.pw, names=NAMES, airflow_db=AIRFLOW_DB)
        errors = await db_roles.check(ctx.owner, names=NAMES, airflow_db=AIRFLOW_DB)
        assert f"{NAMES.app} CÓ UPDATE trên bảng signal_log" in errors  # chưa bị đụng
    finally:
        await _admin("DROP TABLE bang_moi_chua_cap_quyen")


@pytest.mark.asyncio
async def test_airflow_db_co_bang_cua_role_khac_thi_dung(ctx):
    await _admin("CREATE TABLE cua_superuser (i int)", database=AIRFLOW_DB)
    with pytest.raises(RuntimeError, match="1 object không thuộc airflow_meta_test"):
        await db_roles.apply(ctx.owner, ctx.pw, names=NAMES, airflow_db=AIRFLOW_DB)


@pytest.mark.asyncio
async def test_apply_bang_role_khong_phai_superuser_bi_tu_choi(ctx):
    with pytest.raises(RuntimeError, match="phải chạy bằng superuser"):
        await db_roles.apply(ctx.dsn("app"), ctx.pw, names=NAMES, airflow_db=AIRFLOW_DB)


# --------------------------------------------------------------------------
# Code GHI THẬT chạy được bằng role hạn chế
# --------------------------------------------------------------------------


class _StubAnalyzer:
    def analyze(self, text: str) -> SentimentResult:
        return SentimentResult(
            label="positive",
            score=0.5,
            confidence=0.5,
            language="vi",
            model_used="stub",
        )


@pytest.mark.asyncio
async def test_app_telegram_ghi_tin_roi_sentiment_cap_nhat(ctx):
    writer = DatabaseWriter(dsn=ctx.dsn("app"), batch_size=10)
    await writer.connect()
    try:
        await writer.write(
            TelegramMessage(
                id=1,
                channel_name="kenh_test",
                message_text="BTC tăng mạnh hôm nay, tin tốt cho thị trường.",
                created_at=datetime(2026, 11, 20, 0, 0),
            )
        )
        await writer.flush_remaining()
    finally:
        await writer.close()
    n = await process_unprocessed_messages(
        ctx.factory(ctx.app_engine), analyzer=_StubAnalyzer(), batch_size=10
    )
    assert n == 1


@pytest.mark.asyncio
async def test_app_ohlcv_chi_them_va_indicator_upsert(ctx, monkeypatch):
    monkeypatch.setattr(ohlcv_pipeline, "_engine_cache", ctx.app_engine)
    rows = [ohlcv_pipeline.OHLCV(**r) for r in make_fake_ohlcv()]
    await ohlcv_pipeline.bulk_insert_ohlcv(rows)
    await ohlcv_pipeline.bulk_insert_ohlcv(rows)  # ON CONFLICT DO NOTHING
    async with ctx.factory(ctx.app_engine)() as s:
        await calculate_and_save_indicators(s, "BTCUSDT", "1h")
        await calculate_and_save_indicators(s, "BTCUSDT", "1h")  # DO UPDATE


@pytest.mark.asyncio
async def test_app_so_tin_hieu_advisory_evaluator_ledger(ctx, tmp_path):
    f = ctx.factory(ctx.app_engine)
    async with f() as s:
        (sid,) = await insert_signal_rows(s, [ledger_signal()])
        await insert_advisory_row(
            s,
            {
                "signal_id": sid,
                "message": "Xu hướng giảm. Đây không phải lời khuyên đầu tư.",
                "explanation_status": "ok",
                "model": "stub",
                "prompt_sha256": "b" * 64,
                "news_ids": [],
                "llm_latency_s": 1.0,
                "created_ts": time.time(),
            },
        )
        await s.commit()
        await s.execute(insert(OHLCV), eval_ohlcv("BTCUSDT") + eval_ohlcv("ETHUSDT"))
        await s.execute(
            insert(SignalLog),
            [eval_signal("BTCUSDT", True), eval_signal("ETHUSDT", False)],
        )
        await s.commit()
    assert await evaluate_due(f, DUE) == 2  # INSERT signal_outcomes
    today = datetime.now(timezone.utc).date()
    assert await export_through(f, tmp_path, today)  # INSERT ledger_days


@pytest.mark.asyncio
async def test_app_monitor_doc_moi_check_va_luu_trang_thai(ctx):
    async with ctx.factory(ctx.app_engine)() as s:
        coins = ("BTCUSDT",)
        await check_ohlcv(s, NOW, coins)
        await check_telegram(s, NOW)
        await check_sentiment_backlog(s, NOW)
        await check_signal_log(s, NOW, "v1.0", coins)
        await check_advisories(s, NOW)
        await check_evaluator(s, NOW)
        await check_ledger(s, NOW)
        await check_bot(s, NOW)  # SELECT bot_heartbeat
        await save_and_diff(s, [CheckResult("x", True, "a")], NOW)  # INSERT
        changed = await save_and_diff(
            s, [CheckResult("x", False, "b")], NOW + timedelta(minutes=1)
        )  # UPDATE
    assert [c.name for c in changed] == ["x"]


@pytest.mark.asyncio
async def test_bot_doc_so_ghi_bang_bot(ctx):
    async with ctx.factory(ctx.app_engine)() as s:  # dữ liệu sổ do app ghi
        await insert_signal_rows(s, [ledger_signal()])
        await s.commit()
    async with ctx.factory(ctx.bot_engine)() as s:
        await bot_db.check_schema(s)
        await bot_db.ensure_user(s, 42, NOW)
        assert await bot_db.record_consent(s, 42, "c" * 64, NOW)
        await bot_db.set_subscribed(s, 42, True, NOW)
        await bot_db.init_cursor(s, "push", 0, NOW)
        await s.commit()
        await bot_db.set_cursor(s, "push", 1, NOW)
        for _ in range(2):  # lần 1 INSERT, lần 2 UPDATE
            await bot_db.record_heartbeat(
                s, "push", started_at=NOW, now=NOW, error=None, failed=1
            )
            await s.commit()
        assert await bot_db.latest_signal(s, "BTCUSDT", "v1.0") is not None
        assert len(await bot_db.latest_signals(s, ("BTCUSDT",), "v1.0")) == 1
        await bot_db.outcome_rows(s, "v1.0")
        await bot_db.advisories_after(s, 0, "v1.0", 10)
        assert await bot_db.push_recipients(s, "c" * 64) == [42]
        await bot_db.max_advisory_id(s)


@pytest.mark.asyncio
async def test_trader_vong_chay_that_bang_role_trader_bot_doc_bang_quyen_cot(ctx):
    # Tín hiệu + advisory do app ghi (như DAG thật); MỌI bước trader chạy bằng
    # trader_rw: thêm ví (CLI `vi them`), bật, vòng chạy vào lệnh + chụp số dư +
    # nhịp, rồi đối soát đóng lệnh hết hạn 72 giờ (UPDATE testnet_trades).
    async with ctx.factory(ctx.app_engine)() as s:
        sid = await tr._signal(s)
    tsf = ctx.factory(ctx.trader_engine)
    async with tsf() as s:
        wid = await trader_store.add_wallet(
            s, name="cong-khai", api_key_enc="x", private_key_enc="x",
            key_tail="ZD6J", is_public=True, created_at=tr.AS_OF,
        )  # fmt: skip
        await trader_store.set_autotrade(
            s, wid, True, reason="test", trader_version="t1",
            ts=(tr.AS_OF - timedelta(hours=1)).replace(tzinfo=timezone.utc).timestamp(),
        )  # fmt: skip
    fx, alerts, clock = tr._fx(), [], tr.Clock(tr.T)
    started = tr.AS_OF
    rep = await tr.cycle(tsf, {wid: fx}, clock, alerts, started_at=started)
    assert (rep.entered, rep.snapshots, rep.errors) == (1, 1, []), rep
    clock.t += 73 * 3600  # quá as_of + 72 giờ → đối soát đóng MARKET
    rep = await tr.cycle(tsf, {wid: fx}, clock, alerts, started_at=started)
    assert rep.errors == [], rep
    async with tsf() as s:
        t = await tr._trade(s, wid, sid)
        assert (t.status, t.exit_reason) == ("closed", "het_han")
        hb = (
            await s.execute(
                select(M.BotHeartbeat).where(
                    M.BotHeartbeat.name == M.BOT_HEARTBEAT_TRADER
                )
            )
        ).scalar_one()
        assert hb.last_ok_at == hb.beat_at

    # bot_rw: 3 lệnh /vi_ds, /autotrade, /laiLo bằng quyền theo cột
    async with ctx.factory(ctx.bot_engine)() as s:
        (ov,) = await trader_stats.wallet_overview(s)
        assert ov.brief.name == "cong-khai" and ov.live == 0
        msg = await trader_store.toggle_autotrade(
            s, "cong-khai", False, reason="telegram", trader_version="t1"
        )
        assert "TẮT" in msg
        ds = await trader_stats.collect_day(
            s, wallet_name=None, strategy_version="v1.0", day=tr.AS_OF.date(),
            now_ts=clock.t,
        )  # fmt: skip
        assert ds.entered == 1


# --------------------------------------------------------------------------
# Bị chặn ở bước KIỂM QUYỀN (lớp 2), không đợi tới trigger (lớp 1)
# --------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("table", db_roles.LEDGER_TABLES)
async def test_app_khong_sua_xoa_duoc_so(ctx, table):
    # WHERE false: 0 dòng → trigger FOR EACH ROW không chạy; chỉ lớp 2 chặn được.
    col = "day" if table == "ledger_days" else "id"
    for sql in (
        f"UPDATE {table} SET {col} = {col} WHERE false",
        f"DELETE FROM {table} WHERE false",
        f"TRUNCATE {table}",
    ):
        msg = await _denied(ctx.dsn("app"), sql)
        assert f"permission denied for table {table}" in msg, sql
    msg = await _denied(ctx.dsn("app"), f"ALTER TABLE {table} DISABLE TRIGGER ALL")
    assert f"must be owner of table {table}" in msg


@pytest.mark.asyncio
async def test_owner_thi_tat_duoc_trigger_ly_do_can_lop_2(ctx):
    # Đối chứng: superuser/owner qua được lớp 1 → app KHÔNG được là owner.
    async with ctx.factory(ctx.app_engine)() as s:
        (sid,) = await insert_signal_rows(s, [ledger_signal()])
        await s.commit()
    conn = await asyncpg.connect(ctx.owner)
    try:
        tr = conn.transaction()
        await tr.start()
        await conn.execute("ALTER TABLE signal_log DISABLE TRIGGER ALL")
        assert (
            await conn.execute(
                "UPDATE signal_log SET confidence = 0 WHERE id = $1", sid
            )
            == "UPDATE 1"
        )
        await tr.rollback()
    finally:
        await conn.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,sql,expect",
    [
        ("app", "SET session_replication_role = replica", "permission denied"),
        ("app", "UPDATE ohlcv SET close = close WHERE false", "table ohlcv"),
        ("app", "DELETE FROM telegram_messages WHERE false", "table telegram_messages"),
        ("app", "SELECT * FROM bot_users", "table bot_users"),
        ("app", "SELECT setval('signal_log_id_seq', 1)", "sequence signal_log_id_seq"),
        ("app", "CREATE TABLE x (i int)", "schema public"),
        ("bot", "INSERT INTO signal_log (id) VALUES (1)", "table signal_log"),
        ("bot", "UPDATE advisories SET id = id WHERE false", "table advisories"),
        ("bot", "SELECT 1 FROM ohlcv", "table ohlcv"),
        ("bot", "SELECT 1 FROM telegram_messages", "table telegram_messages"),
        ("bot", "SELECT 1 FROM signal_corrections", "table signal_corrections"),
        ("bot", "DELETE FROM bot_users WHERE false", "table bot_users"),
        ("bot", "SELECT api_key_enc FROM testnet_wallets", "table testnet_wallets"),
        ("bot", "SELECT private_key_enc FROM testnet_wallets", "table testnet_wallets"),
        (
            "bot",
            "UPDATE testnet_wallets SET name = name WHERE false",
            "table testnet_wallets",
        ),
        ("bot", "INSERT INTO testnet_wallets (id) VALUES (1)", "table testnet_wallets"),
        (
            "bot",
            "UPDATE testnet_trades SET id = id WHERE false",
            "table testnet_trades",
        ),
        (
            "bot",
            "UPDATE testnet_events SET id = id WHERE false",
            "table testnet_events",
        ),
        (
            "trader",
            "UPDATE testnet_events SET id = id WHERE false",
            "table testnet_events",
        ),
        ("trader", "DELETE FROM testnet_trades WHERE false", "table testnet_trades"),
        ("trader", "DELETE FROM testnet_wallets WHERE false", "table testnet_wallets"),
        ("trader", "INSERT INTO signal_log (id) VALUES (1)", "table signal_log"),
        ("trader", "SELECT 1 FROM signal_outcomes", "table signal_outcomes"),
        ("trader", "SELECT 1 FROM ledger_days", "table ledger_days"),
        ("trader", "SELECT 1 FROM bot_users", "table bot_users"),
        ("trader", "SELECT 1 FROM ohlcv", "table ohlcv"),
        ("app", "SELECT 1 FROM testnet_wallets", "table testnet_wallets"),
        ("app", "SELECT 1 FROM testnet_trades", "table testnet_trades"),
    ],
)
async def test_quyen_ngoai_matrix_bi_chan(ctx, kind, sql, expect):
    msg = await _denied(ctx.dsn(kind), sql)
    assert "permission denied" in msg and expect in msg


@pytest.mark.asyncio
async def test_khong_role_nao_vao_nham_database(ctx):
    for kind, db in (
        ("airflow", TEST_DB_NAME),
        ("app", AIRFLOW_DB),
        ("bot", AIRFLOW_DB),
        ("trader", AIRFLOW_DB),
    ):
        with pytest.raises(
            asyncpg.InsufficientPrivilegeError, match="permission denied"
        ):
            await asyncpg.connect(ctx.dsn(kind, database=db))
    # airflow_meta tự tạo bảng metadata được (Airflow `db migrate` lúc khởi động)
    conn = await asyncpg.connect(ctx.dsn("airflow", database=AIRFLOW_DB))
    try:
        await conn.execute("CREATE TABLE dag_thu (i int)")
    finally:
        await conn.close()
