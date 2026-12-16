#!/usr/bin/env python3
"""
scripts/trang_ket_qua.py — dữ liệu cho trang kết quả công khai (site/), CHỈ từ
sổ công khai (repo crypto-agent-ledger), không đụng server.

    python -m scripts.trang_ket_qua --ledger <thư mục clone sổ> --out site/data.json

Chạy mỗi ngày trong GitHub Actions (.github/workflows/pages.yml) sau lượt công
bố 00:30 UTC. Trang chỉ đọc data.json nhỏ này thay vì tải ~350 KB/ngày sổ.

Fail loudly: chuỗi hash của sổ hỏng (agent.ledger_export.verify_files), kết quả
trỏ tới tín hiệu không có trong sổ, hay trùng id → raise → workflow đỏ, trang
giữ bản cũ (không công bố số từ sổ không kiểm được).

Số liệu dùng ĐÚNG các hàm của bot và báo cáo tuần:
- theo sổ: bot.format.compute_stats (= /ketqua);
- vị thế không chồng: scripts.bao_cao_tuan.independent_trades (= báo cáo tuần),
  tách theo evaluator_version như báo cáo.
Khác báo cáo tuần: sổ công bố trễ tới ~24,5 giờ (file ngày D đẩy lúc 00:30 UTC
ngày D+1), nên trang luôn ghi rõ "sổ tới hết ngày D".
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

from agent.ledger_export import HASHES_FILE, verify_files
from bot.config import BOT_COINS
from bot.format import ResultStats, compute_stats
from scripts.bao_cao_tuan import independent_trades, parse_ts

DATA_FORMAT = 1


class LedgerDataError(RuntimeError):
    """Sổ không dùng được để công bố số (chuỗi hash hỏng, dữ liệu lệch)."""


def load_ledger(ledger: Path) -> tuple[list[dict], dict[str, list[dict]]]:
    """Kiểm chuỗi hash rồi gom mọi dòng của mọi ngày. Trả (ngày, bảng → dòng)."""
    if not (ledger / HASHES_FILE).exists():
        raise LedgerDataError(f"không thấy {HASHES_FILE} trong {ledger}")
    problems = verify_files(ledger)
    if problems:
        raise LedgerDataError("sổ không qua kiểm hash: " + "; ".join(problems))
    days, tables = [], {
        "signal_log": [],
        "signal_outcomes": [],
        "signal_corrections": [],
    }
    hashes = dict(
        line.split() for line in (ledger / HASHES_FILE).read_text().splitlines()
    )
    for p in sorted(ledger.glob("*.json")):
        doc = json.loads(p.read_bytes())
        days.append({"day": doc["day"], "hash": hashes[doc["day"]]})
        for name, rows in tables.items():
            rows.extend(doc[name])
    if not days:
        raise LedgerDataError(f"sổ rỗng: {ledger}")
    return days, tables


def _unique(rows: list[dict], what: str) -> dict[Any, dict]:
    out = {}
    for r in rows:
        if r["id"] in out:
            raise LedgerDataError(f"{what}: trùng id {r['id']}")
        out[r["id"]] = r
    return out


def outcome_rows(
    signals: dict[int, dict], outcomes: list[dict], before_ts: Optional[float]
) -> list[SimpleNamespace]:
    """Dòng giống truy vấn `ket_qua` của báo cáo tuần (outcome ⋈ signal_log)."""
    out = []
    for o in outcomes:
        if before_ts is not None and o["evaluated_ts"] >= before_ts:
            continue
        s = signals.get(o["signal_id"])
        if s is None:
            continue  # tín hiệu thuộc version khác (đã kiểm tồn tại ở build_data)
        out.append(
            SimpleNamespace(
                id=s["id"],
                coin=s["coin"],
                as_of=parse_ts(s["as_of"]),
                direction=s["direction"],
                evaluator_version=o["evaluator_version"],
                outcome=o["outcome"],
                return_pct=o["return_pct"],
                fwd_return_24h=o["fwd_return_24h"],
                bh_return_pct=o["bh_return_pct"],
                exit_time=parse_ts(o["exit_time"]),
            )
        )
    return out


def stats_dict(st: ResultStats) -> dict[str, Any]:
    d = asdict(st)
    d["n_trades"] = st.n_trades
    d["tp_rate"] = st.outcomes.get("tp", 0) / st.n_trades if st.n_trades else None
    return d


def _one(rows: list[Any]) -> Optional[dict[str, Any]]:
    st = compute_stats(rows)
    if len(st) > 1:
        raise LedgerDataError("_one nhận dòng của nhiều evaluator_version")
    return stats_dict(st[0]) if st else None


def build_data(
    ledger: Path,
    version: str,
    now: datetime,
    before: Optional[datetime] = None,
    coins: tuple[str, ...] = BOT_COINS,
) -> dict[str, Any]:
    """before (naive UTC): chỉ tính kết quả chấm trước mốc này (để đối chiếu báo cáo tuần)."""
    days, t = load_ledger(ledger)
    all_signals = _unique(t["signal_log"], "signal_log")
    outcomes = list(_unique(t["signal_outcomes"], "signal_outcomes").values())
    orphan = [o["id"] for o in outcomes if o["signal_id"] not in all_signals]
    if orphan:
        raise LedgerDataError(
            f"kết quả trỏ tới tín hiệu không có trong sổ: {orphan[:5]}"
        )
    signals = {k: s for k, s in all_signals.items() if s["strategy_version"] == version}
    if not signals:
        raise LedgerDataError(f"sổ không có tín hiệu nào của {version}")
    unknown = {s["coin"] for s in signals.values()} - set(coins)
    if unknown:
        raise LedgerDataError(f"coin lạ: {sorted(unknown)}")

    before_ts = (
        before.replace(tzinfo=timezone.utc).timestamp() if before is not None else None
    )
    rows = outcome_rows(signals, outcomes, before_ts)

    results = []
    for st in compute_stats(rows):
        ver = st.evaluator_version
        rows_v = [r for r in rows if r.evaluator_version == ver]
        indep = independent_trades(rows_v)
        results.append(
            {
                "evaluator_version": ver,
                "per_signal": stats_dict(st),
                "independent": _one(indep),
                "per_coin": [
                    {
                        "coin": c,
                        "per_signal": _one([r for r in rows_v if r.coin == c]),
                        "independent": _one([r for r in indep if r.coin == c]),
                    }
                    for c in coins
                ],
                "independent_trades": [
                    {
                        "coin": r.coin,
                        "direction": r.direction,
                        "as_of": r.as_of.isoformat(),
                        "exit_time": r.exit_time.isoformat(),
                        "outcome": r.outcome,
                        "return_pct": float(r.return_pct),
                        "bh_return_pct": (
                            float(r.bh_return_pct)
                            if r.bh_return_pct is not None
                            else None
                        ),
                    }
                    for r in sorted(indep, key=lambda r: (r.exit_time, r.coin))
                ],
            }
        )

    sig = list(signals.values())
    as_ofs = sorted({parse_ts(s["as_of"]) for s in sig})
    first, last_day = as_ofs[0], date.fromisoformat(days[-1]["day"])
    # mốc giờ phải có: từ tín hiệu đầu tới hết ngày cuối của sổ (tín hiệu giờ H
    # được ghi ~H:35 cùng ngày → nằm trong file ngày đó)
    hours = int(
        (datetime.combine(last_day + timedelta(days=1), datetime.min.time()) - first)
        / timedelta(hours=1)
    )
    present = {(s["as_of"], s["coin"]) for s in sig}
    latest = max(as_ofs)
    corrections = [c for c in t["signal_corrections"] if c["signal_id"] in signals]
    return {
        "format": DATA_FORMAT,
        "generated_at": now.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "strategy_version": version,
        "results_before": before.isoformat() if before is not None else None,
        "ledger": {
            "first_day": days[0]["day"],
            "last_day": days[-1]["day"],
            "last_hash": days[-1]["hash"],
            "n_days": len(days),
            "hash_chain_ok": True,
        },
        "signals": {
            "first_as_of": first.isoformat(),
            "total": len(sig),
            "with_trade": sum(1 for s in sig if s["should_trade"]),
            "by_direction": dict(Counter(s["direction"] for s in sig)),
            "expected": hours * len(coins),
            "present": len(present),
        },
        "corrections": len(corrections),
        "latest": [
            {
                k: s[k]
                for k in (
                    "as_of",
                    "coin",
                    "direction",
                    "confidence",
                    "should_trade",
                    "entry_price",
                    "stop_loss",
                    "take_profit",
                )
            }
            for s in sorted(
                (s for s in sig if parse_ts(s["as_of"]) == latest),
                key=lambda s: s["coin"],
            )
        ],
        "results": results,
    }


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--ledger", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--version", default="v1.0")
    ap.add_argument(
        "--truoc",
        type=datetime.fromisoformat,
        help="chỉ tính kết quả chấm trước mốc UTC này (vd 2026-12-14)",
    )
    args = ap.parse_args(argv)
    data = build_data(
        args.ledger, args.version, datetime.now(timezone.utc), before=args.truoc
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    r = data["results"][-1]["per_signal"] if data["results"] else None
    print(
        f"Đã ghi {args.out}: sổ tới {data['ledger']['last_day']}, "
        f"{data['signals']['total']} tín hiệu, "
        + (f"{r['n_trades']} lệnh đã chấm" if r else "chưa có kết quả")
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
