"""
tests/integration/test_monitor.py

Các check giám sát (agent/monitor.py) trên Postgres test thật.
"""

import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from agent import monitor as m
from data_pipeline.models import (
    BOT_HEARTBEAT_PUSH,
    OHLCV,
    Advisory,
    BotHeartbeat,
    SignalLog,
    TelegramMessage,
)

NOW = datetime(2026, 10, 26, 13, 40)  # naive UTC
COINS = ("BTCUSDT", "ETHUSDT")


@pytest.fixture
def factory(db_session):
    return async_sessionmaker(db_session.bind, expire_on_commit=False)


def _epoch(t):
    return t.replace(tzinfo=timezone.utc).timestamp()


def _candle(coin, open_time):
    return {"coin": coin, "timeframe": "1h", "open_time": open_time, "open": 1,
            "high": 1, "low": 1, "close": 1, "volume": 1}  # fmt: skip


def _signal(coin, as_of, created):
    return {
        "as_of": as_of, "coin": coin, "strategy_version": "v1.0-dev",
        "strategy_hash": "a" * 64, "code_version": "src-test", "direction": "long",
        "confidence": 0.3, "should_trade": False, "technical_score": 0.9,
        "sentiment_score": None, "news_score": None, "sentiment_available": False,
        "news_status": "no_data", "inputs": {}, "created_ts": _epoch(created),
    }  # fmt: skip


def _msg(i, text, processed, ingested):
    return {"id": i, "channel_name": "kenh", "message_text": text, "has_media": False,
            "views": 0, "forwards": 0, "reply_count": 0, "created_at": ingested,
            "ingested_at": ingested, "is_processed": processed}  # fmt: skip


@pytest.mark.asyncio
async def test_ohlcv_fresh(factory):
    async with factory() as s:
        await s.execute(insert(OHLCV), [_candle("BTCUSDT", datetime(2026, 10, 26, 12)),
                                        _candle("ETHUSDT", datetime(2026, 10, 26, 11))])  # fmt: skip
        await s.commit()
        r = await m.check_ohlcv(s, NOW, COINS)  # 13:40 → cần nến mở 12:00
        assert not r.ok and "ETHUSDT" in r.detail and "BTCUSDT" not in r.detail
        # detail đi vào tin Telegram: giờ đọc được, không phải repr datetime
        assert r.detail == "nến 1h cuối < 2026-10-26 12:00 UTC: ETHUSDT 26/10 11:00"
        r = await m.check_ohlcv(s, NOW, ("BTCUSDT", "SOLUSDT"))
        assert r.detail.endswith("SOLUSDT chưa có")
        r = await m.check_ohlcv(
            s, datetime(2026, 10, 26, 13, 10), COINS
        )  # trước :15 → 11:00 đủ
        assert r.ok


@pytest.mark.asyncio
async def test_sentiment_backlog_bo_tin_khong_co_text(factory):
    old = NOW - timedelta(hours=1)
    async with factory() as s:
        await s.execute(insert(TelegramMessage), [_msg(1, None, False, old)])
        await s.commit()
        assert (await m.check_sentiment_backlog(s, NOW)).ok  # tin chỉ có media
        await s.execute(insert(TelegramMessage), [_msg(2, "BTC tăng", False, old)])
        await s.commit()
        assert not (await m.check_sentiment_backlog(s, NOW)).ok


@pytest.mark.asyncio
async def test_signal_log_theo_phut_han(factory):
    async with factory() as s:
        await s.execute(insert(SignalLog), [
            _signal(c, datetime(2026, 10, 26, 12), NOW - timedelta(hours=1)) for c in COINS
        ])  # fmt: skip
        await s.commit()
        assert (
            await m.check_signal_log(s, NOW, "v1.0-dev", COINS)
        ).ok  # 13:40 → mốc 12:00
        late = datetime(2026, 10, 26, 13, 56)  # sau :55 phải có mốc 13:00
        assert not (await m.check_signal_log(s, late, "v1.0-dev", COINS)).ok


@pytest.mark.asyncio
async def test_advisories_thieu_giai_thich_dung_mui_gio(factory):
    async with factory() as s:
        # ghi 10 phút trước (UTC): còn trong 30 phút ân hạn → chưa đỏ. Nếu tính
        # mốc bằng naive.timestamp() trong WSL +07 thì mốc lệch 7 giờ → đỏ nhầm.
        row = _signal(
            "BTCUSDT", datetime(2026, 10, 26, 13), NOW - timedelta(minutes=10)
        )
        await s.execute(insert(SignalLog).values(**row))
        await s.commit()
        assert (await m.check_advisories(s, NOW)).ok
        assert not (await m.check_advisories(s, NOW + timedelta(minutes=25))).ok


@pytest.mark.asyncio
async def test_advisories_thieu_giai_thich_cu_hon_24h_khong_do_mai(factory):
    # 2026-11-20: 15 tín hiệu 30/10 thiếu advisory giữ check đỏ thường trực
    # 3 tuần. Lỗ phải đỏ trong cửa sổ 24 h, ra khỏi cửa sổ thì hết đỏ.
    async with factory() as s:
        created = NOW - timedelta(hours=3)
        row = _signal("BTCUSDT", datetime(2026, 10, 26, 10), created)
        await s.execute(insert(SignalLog).values(**row))
        await s.commit()
        r = await m.check_advisories(s, NOW)
        assert not r.ok and "thiếu giải thích 1" in r.detail
        just_in = created + m.ADVISORY_WINDOW - timedelta(minutes=1)
        assert not (await m.check_advisories(s, just_in)).ok
        after = created + m.ADVISORY_WINDOW + timedelta(minutes=1)
        r = await m.check_advisories(s, after)
        assert r.ok and "thiếu giải thích 0" in r.detail


@pytest.mark.asyncio
async def test_advisories_ti_le_loi(factory):
    async with factory() as s:
        ids = []
        for i, c in enumerate(("BTCUSDT", "ETHUSDT", "SOLUSDT")):
            row = _signal(c, datetime(2026, 10, 26, 10 + i), NOW - timedelta(hours=3))
            stmt = insert(SignalLog).values(**row).returning(SignalLog.id)
            ids.append((await s.execute(stmt)).scalar_one())
        for sid, st in zip(ids, ("ok", "llm_error", "ok")):
            adv = {"signal_id": sid, "message": "m", "explanation_status": st,
                   "model": "x", "prompt_sha256": "b" * 64, "news_ids": [],
                   "llm_latency_s": None,
                   "created_ts": _epoch(NOW - timedelta(hours=2))}  # fmt: skip
            await s.execute(insert(Advisory).values(**adv))
        await s.commit()
        r = await m.check_advisories(s, NOW)
        assert not r.ok and "1/3" in r.detail  # 33 % > 20 %


@pytest.mark.asyncio
async def test_ledger_daily(factory):
    async with factory() as s:
        assert (await m.check_ledger(s, NOW)).ok  # sổ rỗng
        row = _signal(
            "BTCUSDT", datetime(2026, 10, 24, 5), datetime(2026, 10, 24, 5, 35)
        )
        await s.execute(insert(SignalLog).values(**row))
        await s.commit()
        r = await m.check_ledger(s, NOW)
        assert not r.ok and "2026-10-25" in r.detail


@pytest.mark.asyncio
async def test_bot_nhip(factory):
    async with factory() as s:
        r = await m.check_bot(s, NOW)
        assert not r.ok and "chưa có nhịp" in r.detail
        hb = BotHeartbeat(
            name=BOT_HEARTBEAT_PUSH,
            started_at=NOW - timedelta(hours=1),
            beat_at=NOW - timedelta(minutes=1),
            last_ok_at=NOW - timedelta(minutes=1),
            failed_sends=0,
        )
        s.add(hb)
        await s.commit()
        assert (await m.check_bot(s, NOW)).ok
        # bot chết: nhịp cũ hơn 5 phút
        r = await m.check_bot(s, NOW + timedelta(minutes=6))
        assert not r.ok and "bot chết" in r.detail
        # vòng vẫn chạy nhưng lỗi liên tục: nhịp tươi, ok cuối cũ
        hb.beat_at, hb.last_error = NOW, "ValueError"
        hb.last_ok_at = NOW - timedelta(minutes=10)
        await s.commit()
        r = await m.check_bot(s, NOW)
        assert not r.ok and "lỗi liên tục (ValueError)" in r.detail
        # gửi lỗi: đỏ trong 30 phút, sau đó xanh lại
        hb.last_ok_at, hb.failed_sends = NOW, 2
        hb.last_failed_at = NOW - timedelta(minutes=29)
        await s.commit()
        r = await m.check_bot(s, NOW)
        assert not r.ok and "cộng dồn 2" in r.detail and "bot chết" not in r.detail
        hb.last_failed_at = NOW - timedelta(minutes=31)
        await s.commit()
        assert (await m.check_bot(s, NOW)).ok


@pytest.mark.asyncio
async def test_chi_canh_bao_khi_doi_trang_thai(factory):
    red = [m.CheckResult("a", False, "x"), m.CheckResult("b", True, "y")]
    async with factory() as s:
        assert [r.name for r in await m.save_and_diff(s, red, NOW)] == ["a"]
        assert await m.save_and_diff(s, red, NOW + timedelta(minutes=15)) == []
        green = [m.CheckResult("a", True, "x"), m.CheckResult("b", True, "y")]
        changed = await m.save_and_diff(s, green, NOW + timedelta(minutes=30))
        assert [(r.name, r.ok) for r in changed] == [("a", True)]


def test_check_thuan():
    assert m.check_chroma(76683, 76600).ok and not m.check_chroma(76683, 70000).ok
    assert m.check_reconcile({"mismatch": 0, "unclosed": 0}, NOW).ok
    assert not m.check_reconcile({"mismatch": 3, "unclosed": 0}, NOW).ok
    msg = m.format_alert([m.CheckResult("ohlcv_fresh", False, "cũ")])
    assert "🔴 ohlcv_fresh: cũ" in msg


def test_send_alert_kenh(monkeypatch):
    m.send_alert("thử", channel="log")
    monkeypatch.delenv("ALERT_CHANNEL", raising=False)
    with pytest.raises(RuntimeError, match="ALERT_CHANNEL"):
        m.send_alert("thử")
    with pytest.raises(RuntimeError, match="ALERT_BOT_TOKEN"):
        monkeypatch.delenv("ALERT_BOT_TOKEN", raising=False)
        m.send_alert("thử", channel="telegram")


def test_epoch_tu_choi_aware():
    with pytest.raises(ValueError):
        m._epoch(datetime.now(timezone.utc))
    assert m._epoch(datetime(1970, 1, 1, 1)) == 3600.0
    assert time.time() > 0


@pytest.mark.asyncio
async def test_trader_nhip(factory):
    """check_trader (B9): CHƯA nối vào dag_monitor (nối khi deploy trader)."""
    from trader import store as S

    async with factory() as s:
        r = await m.check_trader(s, NOW)
        assert not r.ok and "chưa có nhịp" in r.detail
        await S.record_heartbeat(
            s, started_at=NOW - timedelta(hours=1), now=NOW - timedelta(minutes=1),
            error=None,
        )  # fmt: skip
        assert (await m.check_trader(s, NOW)).ok
        r = await m.check_trader(s, NOW + timedelta(minutes=6))
        assert not r.ok and "trader chết" in r.detail
        for k in range(6):  # 6 vòng lỗi liên tiếp, nhịp vẫn tươi
            await S.record_heartbeat(
                s, started_at=NOW, now=NOW + timedelta(minutes=k), error="KeyError"
            )
        r = await m.check_trader(s, NOW + timedelta(minutes=5))
        assert not r.ok and "lỗi liên tục (KeyError)" in r.detail
        # không đụng dòng nhịp của bot
        assert (await m.check_bot(s, NOW)).detail.startswith("chưa có nhịp")


def test_check_trader_chua_noi_vao_dag_monitor():
    """Nối sớm = đỏ giả trên Airflow local/server khi trader chưa chạy. Test này
    phải ĐỔI khi deploy trader (file 19 §11), để việc nối là quyết định có chủ ý."""
    from pathlib import Path

    dag = (Path(__file__).resolve().parents[2] / "dags" / "dag_monitor.py").read_text()
    assert "check_trader" not in dag
