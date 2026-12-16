"""
tests/integration/test_bao_cao_tuan_sql.py

Các câu SQL của scripts/bao_cao_tuan.py trên Postgres test thật (schema từ
models): chạy được dưới default_transaction_read_only=on như trên server, lọc
đúng version / cửa sổ / evaluated_ts, và không trả định danh người dùng.
Câu SQL `dag_run` (DB airflow_db trên server) chạy trên bảng `dag_run` tối
thiểu tạo tay, cùng kiểu cột với Airflow 2.8 (đọc information_schema của
airflow_db local 16/12: varchar + timestamptz).
"""

import json
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import insert, text

from data_pipeline.models import (
    Advisory,
    BotCommandLog,
    BotFeedback,
    BotUser,
    LedgerDay,
    MonitorState,
    SignalCorrection,
    SignalLog,
    SignalOutcome,
)
from scripts import bao_cao_tuan as bc

END = datetime(2026, 12, 7)
START = END - timedelta(days=7)
T0 = datetime(2026, 12, 1)
EPOCH = datetime(1970, 1, 1)


def _epoch(t: datetime) -> float:
    """Epoch của naive UTC (không phụ thuộc múi giờ máy chạy test)."""
    return (t - EPOCH).total_seconds()


def _sig(id_, coin, h, version="v1.0", trade=True):
    return {
        "id": id_, "as_of": T0 + timedelta(hours=h), "coin": coin,
        "strategy_version": version, "strategy_hash": "a" * 64, "code_version": "src-t",
        "direction": "short", "confidence": 0.85 if trade else 0.3, "should_trade": trade,
        "technical_score": -0.9, "sentiment_score": None, "news_score": None,
        "sentiment_available": False, "news_status": "no_data",
        "entry_price": 100.0 if trade else None, "stop_loss": 102.0 if trade else None,
        "take_profit": 96.0 if trade else None, "rr_ratio": 2.0 if trade else None,
        "risk_level": "medium" if trade else None, "inputs": {"close": 100.0},
        "created_ts": _epoch(T0 + timedelta(hours=h)),
    }  # fmt: skip


def _out(signal_id, outcome, evaluated):
    trade = outcome != "no_trade"
    return {
        "signal_id": signal_id, "evaluator_version": "e2", "outcome": outcome,
        "exit_time": T0 + timedelta(hours=2) if trade else None,
        "exit_price": 102.0 if trade else None, "return_pct": -2.2 if trade else None,
        "bars_to_exit": 5 if trade else None, "fwd_return_4h": 1.0,
        "fwd_return_24h": 1.5, "fwd_return_72h": 2.0,
        "bh_return_pct": 1.8 if trade else None, "evaluated_ts": _epoch(evaluated),
    }  # fmt: skip


async def _seed(s):
    await s.execute(
        insert(SignalLog),
        [
            _sig(1, "BTCUSDT", 0), _sig(2, "ETHUSDT", 0, trade=False),
            _sig(3, "BTCUSDT", 1), _sig(4, "ETHUSDT", 1, trade=False),
            _sig(5, "BTCUSDT", 2, version="v1.0-dev"),  # version khác → loại
            _sig(6, "BTCUSDT", -30),  # trước tuần (29/11 18:00) → loại khỏi tin_hieu
        ],
    )  # fmt: skip
    await s.execute(
        insert(SignalOutcome),
        [
            _out(1, "sl", T0 + timedelta(days=4)),
            _out(2, "no_trade", T0 + timedelta(days=4)),
            _out(3, "sl", END + timedelta(hours=1)),  # chấm SAU tuần → loại
            _out(5, "sl", T0 + timedelta(days=4)),  # v1.0-dev → loại
        ],
    )
    await s.execute(
        insert(Advisory),
        [
            {"signal_id": 1, "message": "m", "explanation_status": "ok", "model": "x",
             "prompt_sha256": "b" * 64, "news_ids": [], "llm_latency_s": 1.5,
             "created_ts": 1.0},
            {"signal_id": 2, "message": "m", "explanation_status": "llm_error",
             "model": "x", "prompt_sha256": "b" * 64, "news_ids": [],
             "llm_latency_s": None, "created_ts": 1.0},
        ],
    )  # fmt: skip
    await s.execute(
        insert(LedgerDay),
        [
            {"day": date(2026, 12, 1), "day_hash": "c" * 64, "prev_hash": "0" * 64,
             "n_signal_log": 120, "n_advisories": 120, "n_signal_outcomes": 0,
             "n_signal_corrections": 0, "created_ts": 1.0},
            {"day": date(2026, 12, 7), "day_hash": "d" * 64, "prev_hash": "c" * 64,
             "n_signal_log": 120, "n_advisories": 120, "n_signal_outcomes": 0,
             "n_signal_corrections": 0, "created_ts": 1.0},  # ngoài tuần
        ],
    )  # fmt: skip
    await s.execute(
        insert(SignalCorrection),
        [
            {
                "signal_id": 1,
                "reason": "r",
                "created_ts": _epoch(T0 + timedelta(days=1)),
            },
            {
                "signal_id": 1,
                "reason": "r",
                "created_ts": _epoch(END),
            },  # biên phải → loại
        ],
    )
    old = START - timedelta(days=3)
    await s.execute(
        insert(BotUser),
        [
            # consent_at mới (đồng ý lại bản điều khoản mới) nhưng /start từ trước
            {"telegram_user_id": 11, "consent_at": T0, "consent_text_sha256": "e" * 64,
             "subscribed": True, "created_at": old, "updated_at": T0},
            {"telegram_user_id": 12, "consent_at": T0, "consent_text_sha256": "e" * 64,
             "subscribed": False, "created_at": T0, "updated_at": T0},
            {"telegram_user_id": 13, "consent_at": None, "consent_text_sha256": None,
             "subscribed": False, "created_at": T0, "updated_at": T0},
        ],
    )  # fmt: skip
    await s.execute(
        insert(BotCommandLog),
        [
            {"command": "tinhieu", "user_hash": "h1", "created_at": T0},
            {"command": "tinhieu", "user_hash": "h1", "created_at": T0},
            {"command": "ketqua", "user_hash": "h2", "created_at": T0},
            {"command": "ketqua", "user_hash": "h3", "created_at": old},  # ngoài tuần
        ],
    )
    await s.execute(
        insert(BotFeedback),
        [
            {"telegram_user_id": 11, "text": "BI MAT", "created_at": T0},
            {"telegram_user_id": 11, "text": "BI MAT", "created_at": old},
        ],
    )
    await s.execute(
        insert(MonitorState),
        [
            {"check_name": "a", "ok": True, "detail": "BI MAT", "since": T0,
             "checked_at": T0},
            {"check_name": "b", "ok": False, "detail": "BI MAT", "since": T0,
             "checked_at": T0},
        ],
    )  # fmt: skip
    await s.commit()


async def _fetch(s, queries, tz=None):
    # Chỉ đọc cho ĐÚNG transaction này (server dùng PGOPTIONS cho cả phiên;
    # ở test, SET default_… sẽ dính vào kết nối trong pool → fixture không
    # DROP được bảng lúc dọn). tz: TimeZone của phiên, cũng chỉ trong transaction.
    out = {}
    conn = await s.connection()
    await conn.exec_driver_sql("SET TRANSACTION READ ONLY")
    if tz:
        await conn.exec_driver_sql(f"SET LOCAL TIME ZONE '{tz}'")
    ro = await conn.exec_driver_sql("SHOW transaction_read_only")
    assert ro.scalar() == "on"
    for name, sql in queries.items():
        v = (await conn.exec_driver_sql(sql)).scalar()
        out[name] = json.loads(v) if isinstance(v, str) else v
    await s.rollback()
    return out


# Mốc ghi theo +07 (giờ VN): START = 30/11 07:00+07, END = 07/12 07:00+07.
VN = timezone(timedelta(hours=7))
_DAG_RUN_ROWS = [
    (
        "dag_a",
        "success",
        datetime(2026, 11, 30, 6, 59, 59, tzinfo=VN),
    ),  # trước START → bỏ
    ("dag_a", "success", datetime(2026, 11, 30, 7, tzinfo=VN)),  # đúng START → lấy
    ("dag_monitor", "failed", datetime(2026, 12, 3, 17, 15, tzinfo=VN)),  # 10:15 UTC
    ("dag_b", "running", datetime(2026, 12, 5, 9, tzinfo=timezone.utc)),  # treo = sự cố
    (
        "dag_a",
        "success",
        datetime(2026, 12, 7, 6, 59, 59, tzinfo=VN),
    ),  # trước END → lấy
    ("dag_a", "success", datetime(2026, 12, 7, 7, tzinfo=VN)),  # đúng END → bỏ
]


async def _tao_dag_run(s):
    # Bảng của Airflow, không có trong Base.metadata → fixture không tạo/xoá.
    await s.execute(
        text(
            "CREATE TABLE dag_run (dag_id varchar(250) NOT NULL,"
            " run_id varchar(250) NOT NULL, state varchar(50),"
            " execution_date timestamptz NOT NULL, start_date timestamptz)"
        )
    )
    for i, (dag_id, state, start) in enumerate(_DAG_RUN_ROWS):
        await s.execute(
            text("INSERT INTO dag_run VALUES" " (:d, :r, :st, :t, :t)"),
            {"d": dag_id, "r": f"r{i}", "st": state, "t": start},
        )
    await s.commit()


@pytest.mark.asyncio
async def test_sql_dag_run_moc_utc_khong_phu_thuoc_timezone_phien(db_session):
    await _tao_dag_run(db_session)
    try:
        # Phiên đặt giờ VN: bỏ "AT TIME ZONE 'UTC'" thì mốc TIMESTAMP bị hiểu
        # là giờ VN → cửa sổ lệch 7 giờ → 2 dòng biên đổi chiều.
        raw = await _fetch(
            db_session, bc.build_airflow_queries(START, END), tz="Asia/Ho_Chi_Minh"
        )
    finally:
        await db_session.execute(text("DROP TABLE dag_run"))
        await db_session.commit()

    assert raw["dag_run_tong"] == [
        {"state": "failed", "n": 1},
        {"state": "running", "n": 1},
        {"state": "success", "n": 2},
    ]
    assert raw["dag_run_loi"] == [
        {
            "dag_id": "dag_monitor",
            "state": "failed",
            "execution_date": "2026-12-03T10:15:00",
            "start_date": "2026-12-03T10:15:00",
        },
        {
            "dag_id": "dag_b",
            "state": "running",
            "execution_date": "2026-12-05T09:00:00",
            "start_date": "2026-12-05T09:00:00",
        },
    ]


@pytest.mark.asyncio
async def test_sql_bao_cao_loc_dung_va_chay_duoc_khi_chi_doc(db_session):
    await _seed(db_session)
    await _tao_dag_run(db_session)
    try:
        # Gộp 2 nguồn đúng như main(): DB ứng dụng + DB airflow_db.
        raw = await _fetch(db_session, bc.build_queries("v1.0", START, END))
        raw.update(await _fetch(db_session, bc.build_airflow_queries(START, END)))
    finally:
        await db_session.execute(text("DROP TABLE dag_run"))
        await db_session.commit()

    assert raw["dau_version"] == [{"dau": "2026-11-29T18:00:00"}]
    assert sorted(r["id"] for r in raw["tin_hieu"]) == [1, 2, 3, 4]
    assert sorted(r["id"] for r in raw["ket_qua"]) == [1, 2]
    assert sorted(e["explanation_status"] for e in raw["giai_thich"]) == [
        "llm_error",
        "ok",
    ]
    assert raw["so_ngay_dau"] == [{"dau": "2026-12-01"}]
    assert raw["so_ngay"] == [{"day": "2026-12-01", "n_signal_log": 120}]
    assert len(raw["dinh_chinh"]) == 1
    # người 11 /dongy lại trong tuần nhưng /start từ trước → KHÔNG phải người mới
    assert raw["nguoi_dung"] == [{"da_dong_y": 2, "start_moi": 2, "dang_theo_doi": 1}]
    assert raw["lenh_bot"] == [
        {"command": "ketqua", "luot": 1, "nguoi": 1},
        {"command": "tinhieu", "luot": 2, "nguoi": 1},
    ]
    assert raw["nguoi_dung_lenh"] == [{"nguoi": 2}]
    assert raw["gop_y"] == [{"n": 1}]
    assert [m["check_name"] for m in raw["giam_sat"]] == ["a", "b"]
    assert len(raw["doi_chieu"]) == 1 and "lech_outcome" in raw["doi_chieu"][0]

    # không định danh / nội dung tự do nào rời server
    dump = json.dumps(raw)
    for bad in ("BI MAT", "telegram_user_id", "user_hash", '"h1"', "detail"):
        assert bad not in dump, bad

    rep = bc.build_report(raw, "v1.0", START, END, END, "test", ("BTCUSDT", "ETHUSDT"))
    md = bc.render(rep)
    assert "4 tín hiệu, 2 có lệnh" in md
    assert "2 tín hiệu đã chấm; 1 lệnh" in md
    assert "failed 1, running 1, success 2" in md
    assert "| 03/12 10:15 | `dag_monitor` | failed |" in md
