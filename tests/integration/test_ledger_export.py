"""
tests/integration/test_ledger_export.py

Hash ngày nối chuỗi (agent/ledger_export.py) trên Postgres test thật + thư mục
tạm: gom theo thời điểm ghi, ngày trống vẫn có file, chạy lại không đổi gì,
sửa file → kiểm phát hiện.
"""

import json
from datetime import date, datetime, timezone

import pytest
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from agent.ledger_export import (
    COLUMNS,
    GENESIS,
    HASHES_FILE,
    LedgerVerifyError,
    export_through,
    sha256,
    verify_db,
    verify_files,
)
from data_pipeline.models import (
    Advisory,
    LedgerDay,
    SignalCorrection,
    SignalLog,
    SignalOutcome,
)

D1, D3 = date(2026, 10, 20), date(2026, 10, 22)


def _ts(d: date, hour: int) -> float:
    return datetime(d.year, d.month, d.day, hour, tzinfo=timezone.utc).timestamp()


def _signal(as_of: datetime, created_ts: float) -> dict:
    return {
        "as_of": as_of, "coin": "BTCUSDT", "strategy_version": "v1.0-dev",
        "strategy_hash": "a" * 64, "code_version": "src-test", "direction": "long",
        "confidence": 0.31999, "should_trade": False, "technical_score": 0.92034,
        "sentiment_score": None, "news_score": None, "sentiment_available": False,
        "news_status": "no_data", "inputs": {"close": 80747.62040395, "z": [1, 2]},
        "created_ts": created_ts,
    }  # fmt: skip


@pytest.fixture
def factory(db_session):
    return async_sessionmaker(db_session.bind, expire_on_commit=False)


async def _seed(factory):
    async with factory() as s:
        sid = (
            await s.execute(
                insert(SignalLog)
                .values(**_signal(datetime(2026, 10, 20, 23), _ts(D1, 23) + 2100))
                .returning(SignalLog.id)
            )
        ).scalar_one()
        # giải thích ghi sau nửa đêm → thuộc NGÀY SAU (gom theo thời điểm ghi)
        await s.execute(
            insert(Advisory).values(
                signal_id=sid, message="m", explanation_status="ok",
                model="qwen2.5:3b", prompt_sha256="b" * 64, news_ids=[],
                llm_latency_s=1.0, created_ts=_ts(D1, 0) + 86400 + 60,
            )  # fmt: skip
        )
        await s.execute(
            insert(SignalLog).values(
                **_signal(datetime(2026, 10, 22, 5), _ts(D3, 5) + 2100)
            )
        )
        await s.commit()


async def _seed_all(factory):
    """_seed + đủ 4 bảng của sổ (kết quả chấm e2 + đính chính, ghi ngày D3)."""
    await _seed(factory)
    async with factory() as s:
        await s.execute(
            insert(SignalOutcome).values(
                signal_id=1, evaluator_version="e2", outcome="expired",
                exit_time=datetime(2026, 10, 22, 0), exit_price=80123.45678901,
                return_pct=-0.7712, bars_to_exit=288, fwd_return_4h=0.1234,
                fwd_return_24h=-0.5, fwd_return_72h=-1.25, bh_return_pct=-0.6612,
                evaluated_ts=_ts(D3, 1),
            )  # fmt: skip
        )
        await s.execute(
            insert(SignalCorrection).values(
                signal_id=1, reason="thử: nến nguồn bị sửa", created_ts=_ts(D3, 2)
            )
        )
        await s.commit()


# sha256 của file ngày D1, D3 từ _seed_all — tính bằng code TRƯỚC khi đóng băng
# COLUMNS (HEAD 6385333, xuất "mọi cột của model"): đóng băng không đổi byte nào.
GOLDEN_D1 = "2846535b9c33340c4c837b3ecff90e496dde106491ad1ea45752746f9d54f452"
GOLDEN_D3 = "4af25bb9ecab5e5dc912fceb8c4a55bd8a7d310af50e2985fff7aaf70db52719"


@pytest.mark.asyncio
async def test_xuat_noi_chuoi_va_ngay_trong(factory, tmp_path):
    await _seed(factory)
    days = await export_through(factory, tmp_path, until=D3)
    assert days == [D1, date(2026, 10, 21), D3]
    docs = [json.loads((tmp_path / f"{d}.json").read_text()) for d in days]
    assert [len(x["signal_log"]) for x in docs] == [1, 0, 1]
    assert [len(x["advisories"]) for x in docs] == [0, 1, 0]
    assert docs[0]["prev_hash"] == GENESIS
    assert docs[1]["prev_hash"] == sha256((tmp_path / f"{D1}.json").read_bytes())
    assert docs[0]["signal_log"][0]["confidence"] == "0.3200"  # NUMERIC → chuỗi
    assert verify_files(tmp_path) == []
    assert await verify_db(factory, tmp_path) == 3


@pytest.mark.asyncio
async def test_chay_lai_khong_doi_gi(factory, tmp_path):
    await _seed(factory)
    await export_through(factory, tmp_path, until=D3)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert await export_through(factory, tmp_path, until=D3) == []
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    async with factory() as s:
        assert len((await s.execute(select(LedgerDay))).scalars().all()) == 3


@pytest.mark.asyncio
async def test_sua_file_thi_bi_phat_hien(factory, tmp_path):
    await _seed(factory)
    await export_through(factory, tmp_path, until=D3)
    p = tmp_path / f"{D1}.json"
    p.write_bytes(p.read_bytes().replace(b'"0.3200"', b'"0.9000"'))
    problems = verify_files(tmp_path)
    assert any("hashes.txt" in x or "prev_hash" in x for x in problems)
    with pytest.raises(LedgerVerifyError):
        await verify_db(factory, tmp_path)
    # Xuất tiếp kiểm lại NGÀY CUỐI với DB trước khi nối: file ngày cuối hỏng → dừng
    (tmp_path / f"{D3}.json").write_bytes(b"{}")
    with pytest.raises(LedgerVerifyError, match="khác nội dung"):
        await export_through(factory, tmp_path, until=date(2026, 10, 23))


@pytest.mark.asyncio
async def test_dinh_dang_xuat_dong_bang_golden_hash(factory, tmp_path):
    """
    Bất biến của sổ công khai: cùng dữ liệu → cùng byte → cùng hash, MÃI MÃI.
    Hash ghim cứng dưới đây = định dạng FORMAT 1 đã công bố. Đỏ nghĩa là đổi
    cách xuất (cột, Decimal → chuỗi, thứ tự khóa, dấu phân cách, xuống dòng…)
    → mọi ngày đã công bố sẽ "bị sửa" khi kiểm lại. KHÔNG cập nhật hash để test
    xanh; làm FORMAT mới áp từ một ngày về sau.
    """
    await _seed_all(factory)
    await export_through(factory, tmp_path, until=D3)
    doc = json.loads((tmp_path / f"{D3}.json").read_text())
    for name in ("signal_log", "signal_outcomes", "signal_corrections"):
        assert set(doc[name][0]) == set(COLUMNS[name]), name
    assert [sha256((tmp_path / f"{d}.json").read_bytes()) for d in (D1, D3)] == [
        GOLDEN_D1,
        GOLDEN_D3,
    ]


@pytest.mark.asyncio
async def test_so_rong_khong_xuat(factory, tmp_path):
    assert await export_through(factory, tmp_path, until=D3) == []
    assert not (tmp_path / HASHES_FILE).exists()
