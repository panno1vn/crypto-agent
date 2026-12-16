"""
trader/publish.py

Dựng `status.json` cho trang công khai (thiết kế file 19 §14, bước 4 ở §11):
chỉ số tuân thủ C1–C9 lên đầu, vị thế đang mở, dòng thời gian tín hiệu → hành
động, số dư. CHỈ ví công khai (D1: một ví duy nhất lên trang, tránh chọn ví đẹp).

Ba tầng, tách để test được mà không cần DB:
  - `autotrade_windows`, `pushed_in_windows`, `build_status`, `validate_status`:
    HÀM THUẦN (không DB, không mạng, không đọc đồng hồ: `now_ts` do bên gọi đưa).
  - `collect`: đọc DB → gọi build_status.
  - `write_local`: ghi nguyên tử (tmp + os.replace) để trang không bao giờ đọc
    phải file ghi dở. Đẩy lên S3 làm ở bước deploy (D5), chưa có ở đây.

C1 tính theo CÁC KHOẢNG bật auto-trade (event autotrade_on/off), không chỉ lần
bật gần nhất: tín hiệu as_of trong khoảng ví đang bật phải có đúng 1 quyết định.
Tín hiệu ra lúc ví TẮT không bị tính là sót (trader không được trade chúng).

status.json CHƯA niêm phong (file 19 §12): trường `sealed` luôn False. Niêm phong
ngày (hash chuỗi riêng, 00:30 UTC) là việc riêng, chưa làm.

Chạy: python -m trader.publish --out site/status.json [--loop]
  env: BOT_STRATEGY_VERSION + POSTGRES_* (không cần TRADER_KEY_ENC_KEY: tiến
  trình này chỉ đọc DB, không giữ key ví).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Iterable, Optional

from trader import compliance as K
from trader import engine as E
from trader.engine import Event
from trader.rules import ENTER, TRADER_VERSION

SCHEMA = 1
NETWORK = "binance-futures-demo"
EV_ON = "autotrade_on"
EV_OFF = "autotrade_off"
# Trường trong data của event được lên trang. Danh sách TRẮNG: `decision` chứa
# toàn bộ đầu vào (số dư…) dành cho file niêm phong; msg lỗi của sàn không lên.
EVENT_FIELDS = (
    "order_id",
    "algo_id",
    "client_id",
    "side",
    "qty",
    "avg_price",
    "trigger",
    "leverage",
    "reason",
    "exit_avg_price",
)
LOOP_S = 60
# Bản lên S3/CloudFront (file 19 D5, Pan chọn 16/12: đẩy S3 + CloudFront, chỉ
# hiển thị, công khai). Trader quyết mỗi vòng 60 s; đẩy 15 s + cache 10 s →
# trang thấy quyết định trong ~1–1,5 phút.
CACHE_S = 10
S3_MAX_FAILURES = 5  # lỗi liên tiếp → raise (container restart, log đỏ)
_S3_URI = re.compile(
    r"s3://([a-z0-9][a-z0-9.-]{1,61}[a-z0-9])/([A-Za-z0-9._/-]+\.json)"
)
# Vị thế còn trên sàn theo DB; PHẢI bằng store.LIVE_STATUSES (có test khoá).
# Không import store: phần thuần của file này không kéo SQLAlchemy.
LIVE_STATUSES = ("opening", E.OPEN, E.OPEN_NO_TP, E.NAKED)
# Trạng thái cuối của lệnh đã vào: phiếu đã đủ để chấm.
FINAL_ENTER_STATUSES = ("closed", "aborted")

# Khoá bắt buộc → kiểu. validate_status raise nếu thiếu/sai (file 19 §11:
# "status.json khớp schema, thiếu trường → raise, không im lặng").
_TOP = {
    "schema": int,
    "generated_at": str,
    "strategy_version": str,
    "trader_version": str,
    "network": str,
    "sealed": bool,
    "wallet": dict,
    "heartbeat": dict,
    "compliance": dict,
    "open_positions": list,
    "timeline": list,
    "balance": list,
}
_COMPLIANCE = {
    "c1": dict,
    "entered": int,
    "checked": int,
    "fully_passed": int,
    "failed_signal_ids": list,
    "naked_total_s": float,
    "thresholds": dict,
}
_TRADE = {
    "signal_id": int,
    "as_of": str,
    "coin": str,
    "direction": str,
    "decision": str,
    "status": str,
    "ticket": dict,
    "events": list,
}
_NULLABLE = (type(None),)


class StatusSchemaError(ValueError):
    pass


@dataclass(frozen=True)
class TradeRow:
    """Một dòng testnet_trades + giá tín hiệu từ signal_log (giá trị thô từ DB)."""

    signal_id: int
    as_of: datetime  # naive UTC
    coin: str
    direction: str
    entry_price: Decimal
    stop_loss: Decimal
    take_profit: Decimal
    trader_version: str
    decision: str
    skip_reason: Optional[str]
    status: str
    side: Optional[str]
    qty: Optional[Decimal]
    sl_trigger: Optional[Decimal]
    tp_trigger: Optional[Decimal]
    entry_avg_price: Optional[Decimal]
    opened_at: Optional[datetime]
    exit_reason: Optional[str]
    exit_avg_price: Optional[Decimal]
    closed_at: Optional[datetime]


@dataclass(frozen=True)
class Snapshot:
    ts: float
    wallet_balance: Decimal
    available_balance: Decimal
    unrealized_pnl: Decimal


def _iso(dt: Optional[datetime]) -> Optional[str]:
    """naive UTC → '...Z'. Có tzinfo → raise (quy ước repo: cột naive = UTC)."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        raise ValueError(f"cần datetime naive UTC, nhận {dt!r}")
    return dt.isoformat(timespec="seconds") + "Z"


def _iso_ts(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _num(x: Optional[Decimal]) -> Optional[str]:
    # Chuỗi, không float: giữ nguyên chữ số như sàn/DB (giá 0.00001234…).
    return None if x is None else format(x.normalize(), "f")


def autotrade_windows(
    events: Iterable[tuple[float, str]], now_ts: float
) -> list[tuple[float, float]]:
    """(ts, kind) của autotrade_on/off → các khoảng [bật, tắt). Khoảng đang mở
    đóng ở now_ts. Bật khi đang bật / tắt khi đang tắt: bỏ qua (giữ mốc đầu)."""
    out: list[tuple[float, float]] = []
    start: Optional[float] = None
    for ts, kind in sorted(events):
        if kind == EV_ON and start is None:
            start = ts
        elif kind == EV_OFF and start is not None:
            out.append((start, ts))
            start = None
        elif kind not in (EV_ON, EV_OFF):
            raise ValueError(f"event không phải bật/tắt: {kind!r}")
    if start is not None:
        out.append((start, now_ts))
    return out


def pushed_in_windows(
    signals: Iterable[tuple[int, datetime]], windows: list[tuple[float, float]]
) -> list[int]:
    """signal_id có as_of (naive UTC) nằm trong một khoảng bật. Cùng mốc với
    store.undecided_signals (as_of ≥ lúc bật)."""
    out = []
    for sid, as_of in signals:
        t = as_of.replace(tzinfo=timezone.utc).timestamp()
        if any(a <= t < b for a, b in windows):
            out.append(sid)
    return sorted(out)


def _event_dict(e: Event) -> dict:
    d = {"ts": _iso_ts(e.ts), "kind": e.kind}
    for k in EVENT_FIELDS:
        if k in e.data and e.data[k] is not None:
            d[k] = str(e.data[k])
    return d


def _trade_dict(t: TradeRow, events: list[Event]) -> dict:
    ticket = K.check_trade(
        t.signal_id, events, status=t.status, exit_reason=t.exit_reason
    )
    return {
        "signal_id": t.signal_id,
        "as_of": _iso(t.as_of),
        "coin": t.coin,
        "direction": t.direction,
        "entry_price": _num(t.entry_price),
        "stop_loss": _num(t.stop_loss),
        "take_profit": _num(t.take_profit),
        "trader_version": t.trader_version,
        "decision": t.decision,
        "skip_reason": t.skip_reason,
        "status": t.status,
        "side": t.side,
        "qty": _num(t.qty),
        "sl_trigger": _num(t.sl_trigger),
        "tp_trigger": _num(t.tp_trigger),
        "entry_avg_price": _num(t.entry_avg_price),
        "opened_at": _iso(t.opened_at),
        "exit_reason": t.exit_reason,
        "exit_avg_price": _num(t.exit_avg_price),
        "closed_at": _iso(t.closed_at),
        "ticket": {
            "passed": ticket.passed,
            "checks": [
                {"code": c.code, "ok": c.ok, "detail": c.detail} for c in ticket.checks
            ],
        },
        "events": [_event_dict(e) for e in events],
    }


def build_status(
    *,
    now_ts: float,
    strategy_version: str,
    wallet_name: str,
    wallet_autotrade: bool,
    trades: list[TradeRow],
    events_by_signal: dict[int, list[Event]],
    pushed_ids: list[int],
    heartbeat: Optional[dict],
    snapshots: list[Snapshot],
    history_days: int,
) -> dict:
    """Mọi số trên trang tính ở đây, từ bản ghi. Tuân thủ tính trên TOÀN BỘ
    lịch sử của version; `timeline` chỉ giữ tín hiệu as_of trong history_days."""
    if history_days < 1:
        raise ValueError("history_days phải ≥ 1")
    decided = [
        sid
        for sid, evs in events_by_signal.items()
        for e in evs
        if e.kind == "decision"
    ]
    c1 = K.check_coverage(pushed_ids, decided)

    entered = 0
    checked = 0
    fully_passed = 0
    failed: list[int] = []
    naked_total = 0.0
    rows = []
    for t in sorted(trades, key=lambda r: (r.as_of, r.signal_id)):
        evs = sorted(events_by_signal.get(t.signal_id, []), key=lambda e: e.ts)
        d = _trade_dict(t, evs)
        rows.append((t, d))
        if not d["ticket"]["passed"]:
            failed.append(t.signal_id)
        if t.decision != ENTER:
            continue
        entered += 1
        n = K.naked_seconds(evs)
        if n is not None:
            naked_total += n
        # "Qua đủ C2–C9" chỉ đếm lệnh ở trạng thái cuối: lệnh đang mở có C8/C9
        # = None, chưa phải đạt. aborted là thất bại, phải nằm trong mẫu số.
        if t.status in FINAL_ENTER_STATUSES:
            checked += 1
            if d["ticket"]["passed"]:
                fully_passed += 1

    cutoff = now_ts - history_days * 86400
    open_positions = [d for t, d in rows if t.status in LIVE_STATUSES]
    timeline = [
        d
        for t, d in reversed(rows)
        if t.as_of.replace(tzinfo=timezone.utc).timestamp() >= cutoff
    ]
    hb = heartbeat or {}
    status = {
        "schema": SCHEMA,
        "generated_at": _iso_ts(now_ts),
        "strategy_version": strategy_version,
        "trader_version": TRADER_VERSION,
        "network": NETWORK,
        "sealed": False,
        "wallet": {"name": wallet_name, "autotrade": wallet_autotrade},
        "heartbeat": {
            "beat_at": _iso(hb.get("beat_at")),
            "last_ok_at": _iso(hb.get("last_ok_at")),
            "last_error": hb.get("last_error"),
        },
        "compliance": {
            "c1": {
                "ok": c1.ok,
                "detail": c1.detail,
                "pushed": len(set(pushed_ids)),
                "decided": len(set(decided)),
            },
            "entered": entered,
            "checked": checked,
            "fully_passed": fully_passed,
            "failed_signal_ids": failed,
            "naked_total_s": round(naked_total, 3),
            "thresholds": {
                "naked_max_s": K.NAKED_MAX_S,
                "expire_late_max_s": K.EXPIRE_LATE_MAX_S,
                "orphan_max_s": K.ORPHAN_MAX_S,
            },
        },
        "open_positions": open_positions,
        "timeline": timeline,
        "balance": [
            {
                "ts": _iso_ts(s.ts),
                "wallet": _num(s.wallet_balance),
                "available": _num(s.available_balance),
                "unrealized_pnl": _num(s.unrealized_pnl),
            }
            for s in sorted(snapshots, key=lambda s: s.ts)
            if s.ts >= cutoff
        ],
    }
    validate_status(status)
    return status


def _check_keys(obj: dict, spec: dict, where: str) -> None:
    for k, typ in spec.items():
        if k not in obj:
            raise StatusSchemaError(f"{where}: thiếu trường {k!r}")
        v = obj[k]
        # bool là con của int trong Python: int không được nhận True/False.
        if typ is int and isinstance(v, bool):
            raise StatusSchemaError(f"{where}.{k}: cần int, nhận bool")
        if not isinstance(v, typ):
            raise StatusSchemaError(
                f"{where}.{k}: cần {typ.__name__}, nhận {type(v).__name__}"
            )


def validate_status(d: dict) -> None:
    """Raise StatusSchemaError khi thiếu trường / sai kiểu (không sửa, không
    điền mặc định)."""
    if not isinstance(d, dict):
        raise StatusSchemaError("status phải là object")
    _check_keys(d, _TOP, "status")
    if d["schema"] != SCHEMA:
        raise StatusSchemaError(f"schema {d['schema']} ≠ {SCHEMA}")
    if d["sealed"] is not False:
        raise StatusSchemaError("status.json chưa niêm phong: sealed phải False")
    _check_keys(d["compliance"], _COMPLIANCE, "compliance")
    for k in ("ok", "detail", "pushed", "decided"):
        if k not in d["compliance"]["c1"]:
            raise StatusSchemaError(f"compliance.c1: thiếu trường {k!r}")
    for k in ("beat_at", "last_ok_at", "last_error"):
        if k not in d["heartbeat"]:
            raise StatusSchemaError(f"heartbeat: thiếu trường {k!r}")
    for part in ("open_positions", "timeline"):
        for i, t in enumerate(d[part]):
            _check_keys(t, _TRADE, f"{part}[{i}]")
            checks = t["ticket"].get("checks")
            if not isinstance(checks, list) or not checks:
                raise StatusSchemaError(f"{part}[{i}].ticket: thiếu checks")
            for c in checks:
                if set(c) != {"code", "ok", "detail"}:
                    raise StatusSchemaError(
                        f"{part}[{i}].ticket: check sai khoá {set(c)}"
                    )
                if not isinstance(c["ok"], (bool,) + _NULLABLE):
                    raise StatusSchemaError(f"{part}[{i}].ticket: ok phải bool/null")


def status_bytes(status: dict) -> bytes:
    """Kiểm schema rồi tuần tự hoá MỘT lần: file local và S3 nhận cùng bytes."""
    validate_status(status)
    return json.dumps(status, ensure_ascii=False, separators=(",", ":")).encode()


def write_local(path: Path, status: dict) -> bytes:
    """Ghi nguyên tử: file tạm cùng thư mục rồi os.replace. Trả bytes đã ghi."""
    body = status_bytes(status)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".status-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(body)
        os.replace(tmp, path)
        return body
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# ---------------------------------------------------------------- S3


class S3PublishError(RuntimeError):
    """Đẩy status.json lên S3 lỗi S3_MAX_FAILURES lần liên tiếp."""


def parse_s3_uri(uri: str) -> tuple[str, str]:
    """'s3://bucket/đường/dẫn.json' → (bucket, key). Sai dạng → ValueError."""
    m = _S3_URI.fullmatch(uri or "")
    if not m:
        raise ValueError(
            f"STATUS_S3_URI phải dạng s3://bucket/…/tên.json, nhận {uri!r}"
        )
    return m.group(1), m.group(2)


class S3Uploader:
    """put_object status.json. Một lỗi mạng/S3 → log, vòng sau thử lại (file
    vẫn ghi local); S3_MAX_FAILURES lỗi LIÊN TIẾP → raise, không để trang cũ
    dần mà không ai biết. Thành công → đếm lại từ 0."""

    def __init__(self, client, uri: str, logger, max_failures: int = S3_MAX_FAILURES):
        from botocore.exceptions import BotoCoreError, ClientError

        self._c = client
        self.bucket, self.key = parse_s3_uri(uri)
        self._log = logger
        self._max = max_failures
        self._errors = (BotoCoreError, ClientError)
        self.failures = 0

    def put(self, body: bytes) -> bool:
        try:
            self._c.put_object(
                Bucket=self.bucket,
                Key=self.key,
                Body=body,
                ContentType="application/json; charset=utf-8",
                CacheControl=f"max-age={CACHE_S}",
            )
        except self._errors as e:
            self.failures += 1
            self._log.error(
                f"[PUBLISH] đẩy s3://{self.bucket}/{self.key} lỗi "
                f"({self.failures}/{self._max}): {type(e).__name__}: {e}"
            )
            if self.failures >= self._max:
                raise S3PublishError(
                    f"{self.failures} lần đẩy S3 lỗi liên tiếp, lần cuối: {e}"
                ) from e
            return False
        self.failures = 0
        return True


def make_s3_uploader(uri: str, logger) -> S3Uploader:
    """Client S3 lấy credential từ IAM role của EC2 (IMDSv2, hop limit 2)."""
    import boto3

    region = (os.environ.get("AWS_DEFAULT_REGION") or "").strip()
    if not region:
        raise RuntimeError("Thiếu env bắt buộc AWS_DEFAULT_REGION (đẩy S3)")
    return S3Uploader(boto3.client("s3", region_name=region), uri, logger)


# ---------------------------------------------------------------- DB


@dataclass(frozen=True)
class WalletData:
    """Mọi bản ghi của MỘT ví cho một strategy_version (đọc bởi load_wallet_data).
    Trang công khai (collect) và /laiLo (trader/stats.py) cùng đọc qua đây, nên
    hai nơi không thể đếm khác nhau vì truy vấn khác nhau."""

    toggles: list  # [(ts, kind)] autotrade_on/off
    signals: list  # [(signal_id, as_of)] tín hiệu gửi người dùng (should_trade + advisory)
    trades: list[TradeRow]
    events_by_signal: dict[int, list[Event]]
    snapshots: list[Snapshot]


async def load_wallet_data(
    session, wallet_id: int, strategy_version: str
) -> WalletData:
    from sqlalchemy import select

    from data_pipeline.models import (
        Advisory,
        SignalLog,
        TraderBalanceSnapshot,
        TraderEvent,
        TraderTrade,
    )

    toggles = (
        await session.execute(
            select(TraderEvent.ts, TraderEvent.kind).where(
                TraderEvent.wallet_id == wallet_id,
                TraderEvent.kind.in_((EV_ON, EV_OFF)),
            )
        )
    ).all()
    sigs = (
        await session.execute(
            select(SignalLog.id, SignalLog.as_of)
            .join(Advisory, Advisory.signal_id == SignalLog.id)
            .where(
                SignalLog.strategy_version == strategy_version,
                SignalLog.should_trade.is_(True),
            )
        )
    ).all()
    res = await session.execute(
        select(TraderTrade, SignalLog)
        .join(SignalLog, SignalLog.id == TraderTrade.signal_id)
        .where(
            TraderTrade.wallet_id == wallet_id,
            SignalLog.strategy_version == strategy_version,
        )
    )
    trades = [
        TradeRow(
            signal_id=t.signal_id,
            as_of=sig.as_of,
            coin=sig.coin,
            direction=sig.direction,
            entry_price=sig.entry_price,
            stop_loss=sig.stop_loss,
            take_profit=sig.take_profit,
            trader_version=t.trader_version,
            decision=t.decision,
            skip_reason=t.skip_reason,
            status=t.status,
            side=t.side,
            qty=t.qty,
            sl_trigger=t.sl_trigger,
            tp_trigger=t.tp_trigger,
            entry_avg_price=t.entry_avg_price,
            opened_at=t.opened_at,
            exit_reason=t.exit_reason,
            exit_avg_price=t.exit_avg_price,
            closed_at=t.closed_at,
        )
        for t, sig in res.all()
    ]
    # Chỉ event của tín hiệu cùng version. decision không có dòng trades vẫn
    # giữ (C1 bắt TRÙNG / NGOÀI bộ lọc).
    evs = (
        await session.execute(
            select(TraderEvent)
            .join(SignalLog, SignalLog.id == TraderEvent.signal_id)
            .where(
                TraderEvent.wallet_id == wallet_id,
                SignalLog.strategy_version == strategy_version,
            )
            .order_by(TraderEvent.ts, TraderEvent.id)
        )
    ).scalars()
    by_sig: dict[int, list[Event]] = {}
    for e in evs:
        by_sig.setdefault(e.signal_id, []).append(Event(e.ts, e.kind, e.data))
    snaps = (
        await session.execute(
            select(TraderBalanceSnapshot).where(
                TraderBalanceSnapshot.wallet_id == wallet_id
            )
        )
    ).scalars()
    return WalletData(
        toggles=[(ts, k) for ts, k in toggles],
        signals=[(i, a) for i, a in sigs],
        trades=trades,
        events_by_signal=by_sig,
        snapshots=[
            Snapshot(s.ts, s.wallet_balance, s.available_balance, s.unrealized_pnl)
            for s in snaps
        ],
    )


async def collect(
    session, strategy_version: str, *, now_ts: float, history_days: int = 7
) -> dict:
    """Đọc DB cho ví công khai → build_status. Không có ví công khai → raise."""
    from sqlalchemy import select

    from data_pipeline.models import BOT_HEARTBEAT_TRADER, BotHeartbeat
    from trader.store import public_wallet

    w = await public_wallet(session)
    data = await load_wallet_data(session, w.id, strategy_version)
    windows = autotrade_windows(data.toggles, now_ts)
    hb = (
        await session.execute(
            select(BotHeartbeat).where(BotHeartbeat.name == BOT_HEARTBEAT_TRADER)
        )
    ).scalar_one_or_none()
    return build_status(
        now_ts=now_ts,
        strategy_version=strategy_version,
        wallet_name=w.name,
        wallet_autotrade=w.autotrade,
        trades=data.trades,
        events_by_signal=data.events_by_signal,
        pushed_ids=pushed_in_windows(data.signals, windows),
        heartbeat=None
        if hb is None
        else {
            "beat_at": hb.beat_at,
            "last_ok_at": hb.last_ok_at,
            "last_error": hb.last_error,
        },
        snapshots=data.snapshots,
        history_days=history_days,
    )


def _strategy_version() -> str:
    from dotenv import load_dotenv

    load_dotenv()
    v = (os.environ.get("BOT_STRATEGY_VERSION") or "").strip()
    if not v:
        raise RuntimeError("Thiếu env bắt buộc BOT_STRATEGY_VERSION")
    return v


async def main_async(
    out: Path,
    loop: bool,
    history_days: int,
    interval_s: float = LOOP_S,
    s3_uri: Optional[str] = None,
) -> None:
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from data_pipeline.logger import get_logger
    from rag.config import get_db_dsn

    logger = get_logger(__name__)
    version = _strategy_version()
    s3 = make_s3_uploader(s3_uri, logger) if s3_uri else None
    dsn = make_url(get_db_dsn()).set(drivername="postgresql+asyncpg")
    engine = create_async_engine(dsn.render_as_string(hide_password=False))
    sf = async_sessionmaker(engine, expire_on_commit=False)
    try:
        while True:
            t0 = time.monotonic()
            async with sf() as s:
                st = await collect(
                    s, version, now_ts=time.time(), history_days=history_days
                )
            body = write_local(out, st)
            sent = s3.put(body) if s3 is not None else None
            c = st["compliance"]
            logger.info(
                f"[PUBLISH] {out}: C1 {c['c1']['decided']}/{c['c1']['pushed']}, "
                f"đủ C2–C9 {c['fully_passed']}/{c['checked']}, mở "
                f"{len(st['open_positions'])}"
                + ("" if sent is None else f", S3 {'ok' if sent else 'LỖI'}")
            )
            if not loop:
                return
            await asyncio.sleep(max(1.0, interval_s - (time.monotonic() - t0)))
    finally:
        await engine.dispose()


def main() -> None:
    p = argparse.ArgumentParser(description="Dựng status.json cho trang trader")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--loop", action="store_true", help="ghi lại mỗi --interval giây")
    p.add_argument("--interval", type=float, default=LOOP_S, help=f"mặc định {LOOP_S}")
    p.add_argument("--history-days", type=int, default=7)
    p.add_argument(
        "--s3", help="đẩy thêm lên s3://bucket/…/status.json (env STATUS_S3_URI)"
    )
    a = p.parse_args()
    if a.interval < 5:
        p.error("--interval phải ≥ 5 giây")
    asyncio.run(main_async(a.out, a.loop, a.history_days, a.interval, a.s3))


if __name__ == "__main__":
    main()
