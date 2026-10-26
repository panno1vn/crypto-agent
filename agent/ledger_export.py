"""
agent/ledger_export.py

Hash ngày của sổ tín hiệu (docs/MVP_DESIGN.md §3.5, M3 Pan duyệt 2026-10-26).

Mỗi ngày UTC một file `YYYY-MM-DD.json` = JSON chuẩn hóa của mọi dòng
signal_log / advisories / signal_outcomes / signal_corrections ĐƯỢC GHI trong
ngày đó (created_ts / evaluated_ts), kèm `prev_hash` = hash file ngày trước.
day_hash = sha256(bytes của file). Vì vậy:
  - ngày đã qua không bao giờ đổi (bảng append-only, gom theo thời điểm ghi —
    gom theo as_of thì kết quả chấm 72 giờ sau sẽ làm đổi file ngày cũ);
  - sửa một ngày cũ làm vỡ prev_hash của mọi ngày sau;
  - người ngoài kiểm được chỉ với các file (verify_files), không cần DB.
Ngày không có dòng nào vẫn có file (chuỗi liên tục, lộ ngày bị thiếu).
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import func, insert, select

from data_pipeline.logger import get_logger
from data_pipeline.models import (
    Advisory,
    LedgerDay,
    SignalCorrection,
    SignalLog,
    SignalOutcome,
)

logger = get_logger(__name__)

GENESIS = "0" * 64
FORMAT = 1
# (tên trong file, model, cột thời điểm ghi)
TABLES = (
    ("signal_log", SignalLog, "created_ts"),
    ("advisories", Advisory, "created_ts"),
    ("signal_outcomes", SignalOutcome, "evaluated_ts"),
    ("signal_corrections", SignalCorrection, "created_ts"),
)
HASHES_FILE = "hashes.txt"


class LedgerVerifyError(RuntimeError):
    """Ngày đã xuất không còn khớp (file bị sửa, DB lệch, chuỗi đứt)."""


def _jsonable(v: Any) -> Any:
    if isinstance(v, Decimal):
        return str(v)  # NUMERIC giữ nguyên chữ số, không qua float
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return v


def row_dict(obj: Any) -> dict[str, Any]:
    return {c.name: _jsonable(getattr(obj, c.key)) for c in obj.__table__.columns}


def canonical_day(day: date, prev_hash: str, rows: dict[str, list[dict]]) -> bytes:
    doc = {"format": FORMAT, "day": day.isoformat(), "prev_hash": prev_hash, **rows}
    text = json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return (text + "\n").encode()


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _epoch(d: date) -> float:
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp()


async def load_day(session, day: date) -> dict[str, list[dict]]:
    lo, hi = _epoch(day), _epoch(day + timedelta(days=1))
    out = {}
    for name, model, ts in TABLES:
        col = getattr(model, ts)
        res = await session.execute(
            select(model).where(col >= lo, col < hi).order_by(model.id)
        )
        out[name] = [row_dict(r) for r in res.scalars()]
    return out


async def _first_day(session) -> date | None:
    firsts = []
    for _, model, ts in TABLES:
        v = (await session.execute(select(func.min(getattr(model, ts))))).scalar_one()
        if v is not None:
            firsts.append(v)
    if not firsts:
        return None
    return datetime.fromtimestamp(min(firsts), tz=timezone.utc).date()


async def _ledger_rows(session) -> list[LedgerDay]:
    return list(
        (await session.execute(select(LedgerDay).order_by(LedgerDay.day))).scalars()
    )


def _write_hashes(out_dir: Path, rows: list[LedgerDay]) -> None:
    lines = [f"{r.day.isoformat()} {r.day_hash}\n" for r in rows]
    (out_dir / HASHES_FILE).write_text("".join(lines))


async def export_through(session_factory, out_dir: Path, until: date) -> list[date]:
    """
    Xuất mọi ngày còn thiếu tới `until` (gồm cả until; truyền HÔM QUA — hôm nay
    chưa xong). Ngày cuối đã xuất được kiểm lại với DB trước khi nối tiếp.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    async with session_factory() as s:
        done = await _ledger_rows(s)
        first = await _first_day(s)
    if done:
        await verify_day(session_factory, out_dir, done[-1])
        start, prev = done[-1].day + timedelta(days=1), done[-1].day_hash
    elif first is None:
        logger.info("[LEDGER] sổ chưa có dòng nào — không xuất")
        return []
    else:
        start, prev = first, GENESIS

    exported = []
    d = start
    while d <= until:
        async with session_factory() as s:
            rows = await load_day(s, d)
            content = canonical_day(d, prev, rows)
            h = sha256(content)
            path = out_dir / f"{d.isoformat()}.json"
            if path.exists() and path.read_bytes() != content:
                raise LedgerVerifyError(f"{path} đã có và KHÁC nội dung tính từ DB")
            path.write_bytes(content)
            await s.execute(
                insert(LedgerDay).values(
                    day=d,
                    day_hash=h,
                    prev_hash=prev,
                    created_ts=time.time(),
                    **{f"n_{name}": len(rows[name]) for name, _, _ in TABLES},
                )
            )
            await s.commit()
        logger.info(
            f"[LEDGER] {d}: {h[:12]}… "
            + ", ".join(f"{name}={len(rows[name])}" for name, _, _ in TABLES)
        )
        exported.append(d)
        prev, d = h, d + timedelta(days=1)
    async with session_factory() as s:
        _write_hashes(out_dir, await _ledger_rows(s))
    return exported


async def verify_day(session_factory, out_dir: Path, row: LedgerDay) -> None:
    async with session_factory() as s:
        content = canonical_day(row.day, row.prev_hash, await load_day(s, row.day))
    if sha256(content) != row.day_hash:
        raise LedgerVerifyError(f"{row.day}: DB tính lại ra hash khác ledger_days")
    path = out_dir / f"{row.day.isoformat()}.json"
    if not path.exists() or path.read_bytes() != content:
        raise LedgerVerifyError(f"{path}: thiếu hoặc khác nội dung tính từ DB")


async def verify_db(session_factory, out_dir: Path) -> int:
    """Mọi ngày trong ledger_days: DB tính lại = hash đã lưu = file; chuỗi liền."""
    async with session_factory() as s:
        rows = await _ledger_rows(s)
    prev = GENESIS
    for i, row in enumerate(rows):
        if i and row.day != rows[i - 1].day + timedelta(days=1):
            raise LedgerVerifyError(f"thiếu ngày giữa {rows[i - 1].day} và {row.day}")
        if row.prev_hash != prev:
            raise LedgerVerifyError(f"{row.day}: prev_hash đứt chuỗi")
        await verify_day(session_factory, out_dir, row)
        prev = row.day_hash
    problems = verify_files(out_dir)
    if problems:
        raise LedgerVerifyError("; ".join(problems))
    return len(rows)


def verify_files(out_dir: Path) -> list[str]:
    """
    Kiểm CHỈ bằng file (cách người ngoài kiểm repo công khai): mỗi file
    `prev_hash` = sha256 file ngày trước, ngày liền nhau, hashes.txt khớp.
    Trả danh sách vấn đề (rỗng = ổn).
    """
    problems = []
    files = sorted(p for p in out_dir.glob("*.json"))
    listed = {}
    hf = out_dir / HASHES_FILE
    if hf.exists():
        for line in hf.read_text().splitlines():
            d, h = line.split()
            listed[d] = h
    prev_hash, prev_day = GENESIS, None
    for p in files:
        content = p.read_bytes()
        doc = json.loads(content)
        day = date.fromisoformat(doc["day"])
        if p.stem != doc["day"]:
            problems.append(f"{p.name}: tên file khác trường day {doc['day']}")
        if prev_day is not None and day != prev_day + timedelta(days=1):
            problems.append(f"thiếu ngày giữa {prev_day} và {day}")
        if doc["prev_hash"] != prev_hash:
            problems.append(f"{p.name}: prev_hash không khớp hash file trước")
        h = sha256(content)
        if listed.get(doc["day"]) != h:
            problems.append(
                f"{p.name}: {HASHES_FILE} ghi {listed.get(doc['day'])}, file ra {h}"
            )
        prev_hash, prev_day = h, day
    if set(listed) != {p.stem for p in files}:
        problems.append(f"{HASHES_FILE} và tập file lệch nhau")
    return problems
