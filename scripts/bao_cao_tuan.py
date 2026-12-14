#!/usr/bin/env python3
"""
scripts/bao_cao_tuan.py — báo cáo tuần (B5, docs/context/17 §6) từ DB server, CHỈ ĐỌC.

Chạy từ laptop (không cần deploy, không ghi gì lên server):

    .venv/bin/python -m scripts.bao_cao_tuan \
        --ssh ec2-user@<ip> --key ~/.ssh/crypto-agent-ec2.pem \
        --version v1.0 --den 2026-12-07

→ ghi docs/bao-cao/<den>_tuan_<version>.md, tuần = [den − 7 ngày, den) theo UTC.

Mọi truy vấn chạy qua SSH → `docker exec crypto_postgres psql` với
`default_transaction_read_only=on` (Postgres từ chối mọi lệnh ghi), kết quả
về dạng JSON (`json_agg`) rồi mới tính ở Python.

Định nghĩa (đọc kỹ trước khi trích số ra ngoài):
- Kết quả = `bot/format.compute_stats` — CÙNG hàm với /ketqua của bot, nên số
  báo cáo luôn khớp số người dùng thấy. Cộng dồn từ đầu version tới hết tuần
  (theo `evaluated_ts`).
- "Lệnh độc lập": mỗi coin tối đa 1 vị thế. Tín hiệu có lệnh ra khi vị thế
  trước của CÙNG coin chưa đóng (as_of < exit_time + 15 phút: nến 15m chứa lúc
  thoát) bị bỏ qua. Tín hiệu theo giờ lặp cùng chiều → đếm theo sổ phóng đại cỡ
  mẫu (nhật ký 2026-11-24 mốc 6d: 35 lệnh thua ≈ 1–2 đợt). 5 coin vẫn tương
  quan với nhau — cách này KHÔNG khử phần đó.
- "Độ đầy đủ" (thay cho uptime — monitor_state không lưu lịch sử): số cặp
  (giờ, coin) có dòng signal_log / số cặp phải có, từ tín hiệu đầu của version
  tới giờ đã qua lượt advisory (HH:35 + biên).
- Đối chiếu độc lập: chạy `scripts/manual/doi_chieu_evaluator.sql` (mọi dòng
  e2, không lọc version).
- Sự cố: bảng `dag_run` của Airflow (DB `airflow_db`, cũng CHỈ ĐỌC) liệt kê mọi
  DagRun không success trong tuần (13/12: ghi chú ngày sót 2/5 lượt đỏ — nguồn
  máy ghi, không dựa trí nhớ). Ảnh hưởng + nguyên nhân vẫn điền tay (đọc log
  task); sự cố ngoài Airflow (bot, server) cũng điền tay.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Optional

from bot.config import BOT_COINS
from bot.format import OUTCOME_LABEL, ResultStats, compute_stats

ROOT = Path(__file__).resolve().parents[1]
DOI_CHIEU_SQL = ROOT / "scripts" / "manual" / "doi_chieu_evaluator.sql"
LEDGER_REPO_URL = "https://github.com/panno1vn/crypto-agent-ledger"

STEP_15M = timedelta(minutes=15)
# advisory chạy HH:35 cho mốc as_of = HH:00; sau HH:45 mà chưa có dòng = thiếu
ADVISORY_DONE_AFTER = timedelta(minutes=45)
# sổ ngày D chốt lúc D+1 00:30 UTC (dag_ledger_daily); sau D+1 00:45 mà chưa có = thiếu
LEDGER_DONE_AFTER = timedelta(days=1, minutes=45)


def remote_psql(db: str) -> str:
    """Lệnh psql chỉ đọc trong container; `db` là tên DB hoặc biến shell."""
    return (
        "docker exec -i crypto_postgres sh -c "
        '\'PGOPTIONS="-c default_transaction_read_only=on" '
        f'psql -U "$POSTGRES_USER" -d "{db}" -v ON_ERROR_STOP=1 -At -q\''
    )


REMOTE_PSQL = remote_psql("$POSTGRES_DB")
# tên cố định trong docker-compose(.prod).yml: POSTGRES_MULTIPLE_DATABASES …,airflow_db
AIRFLOW_DB = "airflow_db"

_VERSION_RE = re.compile(r"^v\d+(\.\d+)*(-[a-z0-9]+)?$")

Runner = Callable[[str], Any]


# --------------------------------------------------------------------------
# Truy vấn
# --------------------------------------------------------------------------


def sql_literals(version: str, start: datetime, end: datetime) -> dict[str, str]:
    """Literal SQL đã kiểm (SQL đi qua SSH dạng chữ, không có tham số bind)."""
    if not _VERSION_RE.match(version):
        raise ValueError(f"version không hợp lệ: {version!r}")
    return {"v": f"'{version}'", **_ts_literals(start, end)}


def _ts_literals(start: datetime, end: datetime) -> dict[str, str]:
    for t in (start, end):
        if t.tzinfo is not None:
            raise ValueError("start/end phải là naive UTC")
    if not start < end:
        raise ValueError(f"cửa sổ rỗng: {start} → {end}")
    return {
        "start": f"TIMESTAMP '{start:%Y-%m-%d %H:%M:%S}'",
        "end": f"TIMESTAMP '{end:%Y-%m-%d %H:%M:%S}'",
    }


QUERIES = {
    "dau_version": "SELECT min(as_of) AS dau FROM signal_log WHERE strategy_version = {v}",
    "tin_hieu": (
        "SELECT id, coin, as_of, direction, should_trade FROM signal_log"
        " WHERE strategy_version = {v} AND as_of >= {start} AND as_of < {end}"
    ),
    "ket_qua": (
        "SELECT s.id, s.coin, s.as_of, s.direction, o.evaluator_version, o.outcome,"
        " o.return_pct, o.fwd_return_24h, o.bh_return_pct, o.exit_time"
        " FROM signal_outcomes o JOIN signal_log s ON s.id = o.signal_id"
        " WHERE s.strategy_version = {v}"
        " AND o.evaluated_ts < extract(epoch FROM {end})"
    ),
    "giai_thich": (
        "SELECT a.explanation_status, a.llm_latency_s FROM advisories a"
        " JOIN signal_log s ON s.id = a.signal_id"
        " WHERE s.strategy_version = {v} AND s.as_of >= {start} AND s.as_of < {end}"
    ),
    # ngày đầu của chuỗi sổ (chung mọi version): trước ngày này không có sổ để đòi
    "so_ngay_dau": "SELECT min(day) AS dau FROM ledger_days",
    "so_ngay": (
        "SELECT day, n_signal_log FROM ledger_days"
        " WHERE day >= {start}::date AND day < {end}::date"
    ),
    "dinh_chinh": (
        "SELECT c.signal_id FROM signal_corrections c"
        " JOIN signal_log s ON s.id = c.signal_id WHERE s.strategy_version = {v}"
        " AND c.created_ts >= extract(epoch FROM {start})"
        " AND c.created_ts < extract(epoch FROM {end})"
    ),
    # KHÔNG lấy telegram_user_id / nội dung góp ý / user_hash ra ngoài server:
    # chỉ số đếm. "Mới" theo created_at (lần /start đầu): consent_at bị GHI ĐÈ
    # mỗi lần /dongy lại (bot/db.record_consent) nên đổi điều khoản sẽ làm mọi
    # người cũ thành "mới".
    "nguoi_dung": (
        "SELECT count(*) FILTER (WHERE consent_at IS NOT NULL) AS da_dong_y,"
        " count(*) FILTER (WHERE created_at >= {start} AND created_at < {end})"
        " AS start_moi,"
        " count(*) FILTER (WHERE subscribed) AS dang_theo_doi FROM bot_users"
    ),
    "lenh_bot": (
        "SELECT command, count(*) AS luot, count(DISTINCT user_hash) AS nguoi"
        " FROM bot_command_log WHERE created_at >= {start} AND created_at < {end}"
        " GROUP BY command ORDER BY command"
    ),
    "nguoi_dung_lenh": (
        "SELECT count(DISTINCT user_hash) AS nguoi FROM bot_command_log"
        " WHERE created_at >= {start} AND created_at < {end}"
    ),
    "gop_y": (
        "SELECT count(*) AS n FROM bot_feedback"
        " WHERE created_at >= {start} AND created_at < {end}"
    ),
    # bỏ cột detail (văn bản tự do của check)
    "giam_sat": (
        "SELECT check_name, ok, since, checked_at FROM monitor_state"
        " ORDER BY check_name"
    ),
}


# dag_run.start_date là timestamptz: so với mốc naive phải nói rõ "mốc là UTC"
# (AT TIME ZONE 'UTC'), không phụ thuộc TimeZone của phiên psql; trả ra cũng
# đổi về naive UTC để parse_ts nhận được.
AIRFLOW_QUERIES = {
    "dag_run_tong": (
        "SELECT state, count(*) AS n FROM dag_run"
        " WHERE start_date >= ({start} AT TIME ZONE 'UTC')"
        " AND start_date < ({end} AT TIME ZONE 'UTC')"
        " GROUP BY state ORDER BY state"
    ),
    # mọi trạng thái khác success, kể cả running/queued (treo qua hết tuần = sự cố)
    "dag_run_loi": (
        "SELECT dag_id, state,"
        " (execution_date AT TIME ZONE 'UTC') AS execution_date,"
        " (start_date AT TIME ZONE 'UTC') AS start_date FROM dag_run"
        " WHERE start_date >= ({start} AT TIME ZONE 'UTC')"
        " AND start_date < ({end} AT TIME ZONE 'UTC')"
        " AND state IS DISTINCT FROM 'success'"
        " ORDER BY start_date, dag_id"
    ),
}


def _wrap_json(q: str) -> str:
    return f"SELECT coalesce(json_agg(t), '[]'::json) FROM ({q}) t"


def build_airflow_queries(start: datetime, end: datetime) -> dict[str, str]:
    lit = _ts_literals(start, end)
    return {name: _wrap_json(q.format(**lit)) for name, q in AIRFLOW_QUERIES.items()}


def build_queries(version: str, start: datetime, end: datetime) -> dict[str, str]:
    lit = sql_literals(version, start, end)
    out = {name: _wrap_json(q.format(**lit)) for name, q in QUERIES.items()}
    body = DOI_CHIEU_SQL.read_text(encoding="utf-8").rstrip().rstrip(";")
    out["doi_chieu"] = f"SELECT coalesce(json_agg(t), '[]'::json) FROM (\n{body}\n) t"
    return out


def make_runner(argv: list[str], timeout_s: int = 300) -> Runner:
    """Chạy `argv` với SQL ở stdin; stdout phải là đúng 1 giá trị JSON."""

    def run(sql: str) -> Any:
        p = subprocess.run(
            argv, input=sql, capture_output=True, text=True, timeout=timeout_s
        )
        if p.returncode != 0:
            raise RuntimeError(
                f"truy vấn lỗi (exit {p.returncode}): {p.stderr.strip()[-600:]}"
            )
        out = p.stdout.strip()
        if not out:
            raise RuntimeError("truy vấn không trả gì (stdout rỗng)")
        return json.loads(out)

    return run


def ssh_runner(host: str, key: str, remote: str = REMOTE_PSQL) -> Runner:
    return make_runner(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-i", key, host]
        + [remote]
    )


def fetch_all(run: Runner, queries: dict[str, str]) -> dict[str, list[dict]]:
    out = {}
    for name, sql in queries.items():
        rows = run(sql)
        if not isinstance(rows, list):
            raise RuntimeError(f"{name}: kết quả không phải mảng JSON")
        out[name] = rows
    return out


# --------------------------------------------------------------------------
# Tính toán (hàm thuần — test ở tests/unit/test_bao_cao_tuan.py)
# --------------------------------------------------------------------------


def parse_ts(v: Optional[str]) -> Optional[datetime]:
    """Timestamp từ json_agg ('2026-11-21T05:00:00') → naive UTC."""
    if v is None:
        return None
    t = datetime.fromisoformat(v)
    if t.tzinfo is not None:
        raise ValueError(f"timestamp có múi giờ, cột phải là naive UTC: {v!r}")
    return t


def _row(d: dict) -> SimpleNamespace:
    return SimpleNamespace(
        **{
            **d,
            "as_of": parse_ts(d.get("as_of")),
            "exit_time": parse_ts(d.get("exit_time")),
        }
    )


def independent_trades(rows: list[Any]) -> list[Any]:
    """Mỗi coin tối đa 1 vị thế: bỏ lệnh mở khi vị thế trước chưa đóng."""
    trades = sorted(
        (r for r in rows if r.outcome != "no_trade"), key=lambda r: (r.coin, r.as_of)
    )
    out, open_until = [], {}
    for r in trades:
        if r.exit_time is None:
            raise ValueError(f"lệnh {r.id} ({r.outcome}) thiếu exit_time")
        busy = open_until.get(r.coin)
        if busy is not None and r.as_of < busy:
            continue
        out.append(r)
        open_until[r.coin] = r.exit_time + STEP_15M
    return out


def expected_hours(
    start: datetime, end: datetime, first_as_of: Optional[datetime], now: datetime
) -> list[datetime]:
    """Các mốc giờ trong [start, end) phải có tín hiệu (từ tín hiệu đầu tới hết lượt advisory)."""
    if first_as_of is None:
        return []
    h = max(start, first_as_of).replace(minute=0, second=0, microsecond=0)
    if h < max(start, first_as_of):
        h += timedelta(hours=1)
    out = []
    while h < end and h + ADVISORY_DONE_AFTER <= now:
        out.append(h)
        h += timedelta(hours=1)
    return out


def missing_pairs(
    signals: list[Any], hours: list[datetime], coins: tuple[str, ...]
) -> list[tuple[datetime, str]]:
    have = {(s.as_of, s.coin) for s in signals}
    return [(h, c) for h in hours for c in coins if (h, c) not in have]


def nearest_rank(values: list[float], p: float) -> Optional[float]:
    """Phân vị kiểu nearest-rank (không nội suy): phần tử thứ ceil(p·n)."""
    if not values:
        return None
    xs = sorted(values)
    return xs[max(1, math.ceil(p * len(xs))) - 1]


@dataclass(frozen=True)
class Report:
    version: str
    start: datetime
    end: datetime
    now: datetime
    tool_commit: str
    coins: tuple[str, ...]
    first_as_of: Optional[datetime]
    signals: list[Any]
    outcomes: list[Any]
    hours: list[datetime]
    missing: list[tuple[datetime, str]]
    explanations: list[dict]
    ledger_start: Optional[date]
    ledger_days: list[dict]
    corrections: list[dict]
    users: dict
    commands: list[dict]
    command_users: int
    feedback: int
    monitor: list[dict]
    cross_check: dict
    dag_run_states: list[dict]
    dag_run_bad: list[dict]


def build_report(
    raw: dict[str, list[dict]],
    version: str,
    start: datetime,
    end: datetime,
    now: datetime,
    tool_commit: str,
    coins: tuple[str, ...] = BOT_COINS,
) -> Report:
    first = parse_ts(raw["dau_version"][0]["dau"]) if raw["dau_version"] else None
    signals = [_row(d) for d in raw["tin_hieu"]]
    unknown = {s.coin for s in signals} - set(coins)
    if unknown:
        raise ValueError(f"coin lạ trong signal_log: {sorted(unknown)}")
    hours = expected_hours(start, end, first, now)
    if len(raw["doi_chieu"]) != 1:
        raise RuntimeError("đối chiếu độc lập phải trả đúng 1 dòng")
    return Report(
        version=version,
        start=start,
        end=end,
        now=now,
        tool_commit=tool_commit,
        coins=coins,
        first_as_of=first,
        signals=signals,
        outcomes=[_row(d) for d in raw["ket_qua"]],
        hours=hours,
        missing=missing_pairs(signals, hours, coins),
        explanations=raw["giai_thich"],
        ledger_start=(
            date.fromisoformat(raw["so_ngay_dau"][0]["dau"])
            if raw["so_ngay_dau"][0]["dau"]
            else None
        ),
        ledger_days=raw["so_ngay"],
        corrections=raw["dinh_chinh"],
        users=raw["nguoi_dung"][0],
        commands=raw["lenh_bot"],
        command_users=raw["nguoi_dung_lenh"][0]["nguoi"],
        feedback=raw["gop_y"][0]["n"],
        monitor=raw["giam_sat"],
        cross_check=raw["doi_chieu"][0],
        dag_run_states=raw["dag_run_tong"],
        dag_run_bad=[
            {**d, "start_date": parse_ts(d["start_date"])} for d in raw["dag_run_loi"]
        ],
    )


# --------------------------------------------------------------------------
# Kết xuất markdown
# --------------------------------------------------------------------------


def _pct(x: Optional[float]) -> str:
    return "—" if x is None else f"{x:+.2f} %".replace(".", ",")


def _stats_line(st: ResultStats) -> str:
    oc = " · ".join(
        f"{OUTCOME_LABEL[k]} {st.outcomes.get(k, 0)}" for k in OUTCOME_LABEL
    )
    tp = st.outcomes.get("tp", 0) / st.n_trades * 100 if st.n_trades else None
    return (
        f"{st.n_trades} lệnh ({oc}); tỉ lệ chốt lời "
        f"{'—' if tp is None else f'{tp:.1f} %'.replace('.', ',')}; "
        f"lợi nhuận TB/lệnh sau phí {_pct(st.avg_return_pct)}; "
        f"mua & giữ cùng khoảng {_pct(st.bh_avg_pct)}"
    )


def _days(start: datetime, end: datetime) -> list[date]:
    d, out = start.date(), []
    while d < end.date():
        out.append(d)
        d += timedelta(days=1)
    return out


def render(r: Report) -> str:
    L: list[str] = []
    a = L.append
    a(f"# Báo cáo tuần — chiến lược `{r.version}` — {r.start:%d/%m} → {r.end:%d/%m/%Y}")
    a("")
    a(
        f"Tuần = [{r.start:%Y-%m-%d %H:%M}, {r.end:%Y-%m-%d %H:%M}) UTC. "
        f"Số liệu: DB server, CHỈ ĐỌC, lúc {r.now:%Y-%m-%d %H:%M} UTC; "
        f"công cụ `scripts/bao_cao_tuan.py` @ `{r.tool_commit}`. "
        f"Sổ công khai để tự kiểm: {LEDGER_REPO_URL}"
    )
    a("")
    a(
        "> Không phải lời khuyên đầu tư. Số mẫu nhỏ thì chưa kết luận được gì; "
        "kết quả quá khứ không bảo đảm tương lai. Kết quả âm vẫn công bố."
    )
    a("")

    # 1. Tín hiệu trong tuần
    a("## 1. Tín hiệu trong tuần")
    a("")
    if r.first_as_of is None:
        a(f"Chưa có tín hiệu nào của `{r.version}`.")
    else:
        by = Counter(s.coin for s in r.signals)
        trade = Counter(s.coin for s in r.signals if s.should_trade)
        dirs = Counter(s.direction for s in r.signals)
        a(
            f"{len(r.signals)} tín hiệu, {sum(trade.values())} có lệnh. Hướng: "
            + ", ".join(f"{k} {dirs.get(k, 0)}" for k in ("long", "short", "neutral"))
            + f". Tín hiệu đầu tiên của `{r.version}`: {r.first_as_of:%Y-%m-%d %H:%M} UTC."
        )
        a("")
        a("| Coin | Tín hiệu | Có lệnh |")
        a("|---|---|---|")
        for c in sorted(by):
            a(f"| {c} | {by[c]} | {trade.get(c, 0)} |")
    a("")

    # 2. Kết quả
    a("## 2. Kết quả (cộng dồn từ đầu version tới hết tuần)")
    a("")
    stats = compute_stats(r.outcomes)
    if not stats:
        a("Chưa có tín hiệu nào đủ 72 giờ để chấm.")
        a("")
    for st in stats:
        a(
            f"**Theo sổ (giống /ketqua), cách chấm `{st.evaluator_version}`:** "
            f"{st.n_evaluated} tín hiệu đã chấm; " + _stats_line(st) + "."
        )
        if st.n_directional:
            a(
                f"Đúng hướng sau 24 giờ: {st.n_direction_hit_24h}/{st.n_directional} "
                f"tín hiệu có hướng."
            )
        a("")
        rows_v = [o for o in r.outcomes if o.evaluator_version == st.evaluator_version]
        indep = independent_trades(rows_v)
        ist = compute_stats(indep)
        a(
            "**Lệnh độc lập (mỗi coin 1 vị thế, bỏ lệnh chồng):** "
            + (_stats_line(ist[0]) if ist else "0 lệnh")
            + ". Đếm theo sổ phóng đại cỡ mẫu vì tín hiệu theo giờ lặp cùng chiều; "
            "5 coin còn đi cùng nhau nên số lệnh độc lập THẬT còn ít hơn."
        )
        a("")
        a("| Coin | Theo sổ | Lệnh độc lập |")
        a("|---|---|---|")
        for c in sorted({o.coin for o in rows_v}):
            sc = compute_stats([o for o in rows_v if o.coin == c])[0]
            ic = compute_stats([o for o in indep if o.coin == c])
            a(
                f"| {c} | {sc.n_trades} lệnh, TB {_pct(sc.avg_return_pct)} "
                f"(mua & giữ {_pct(sc.bh_avg_pct)}) | "
                + (
                    f"{ic[0].n_trades} lệnh, TB {_pct(ic[0].avg_return_pct)}"
                    if ic
                    else "0"
                )
                + " |"
            )
        a("")

    # 3. Độ tin cậy
    a("## 3. Độ tin cậy")
    a("")
    exp = len(r.hours) * len(r.coins)
    if exp:
        a(
            f"- Độ đầy đủ tín hiệu: {exp - len(r.missing)}/{exp} cặp (giờ, coin) "
            f"= {(exp - len(r.missing)) / exp * 100:.2f} %".replace(".", ",")
            + (
                "; thiếu: "
                + ", ".join(f"{h:%d/%m %H:00} {c}" for h, c in r.missing[:12])
                + (" …" if len(r.missing) > 12 else "")
                if r.missing
                else "; không thiếu cặp nào"
            )
            + "."
        )
    else:
        a("- Độ đầy đủ tín hiệu: chưa có giờ nào phải có tín hiệu trong tuần.")
    st_counts = Counter(e["explanation_status"] for e in r.explanations)
    lat = [e["llm_latency_s"] for e in r.explanations if e["llm_latency_s"] is not None]
    p50, p95 = nearest_rank(lat, 0.5), nearest_rank(lat, 0.95)
    a(
        f"- Lời giải thích LLM: {len(r.explanations)} bản"
        + (" — " if st_counts else "")
        + ", ".join(f"{k} {v}" for k, v in sorted(st_counts.items()))
        + (
            f"; độ trễ p50 {p50:.1f} s, p95 {p95:.1f} s".replace(".", ",")
            if lat
            else ""
        )
        + "."
    )
    days = _days(r.start, r.end)
    have = {d["day"] for d in r.ledger_days}
    # sổ là sổ CHUNG mọi version: từ ngày đầu chuỗi, ngày nào cũng phải có
    # (chuỗi hash liền ngày). Chưa có sổ nào → tính từ tín hiệu đầu của version.
    chain_start = r.ledger_start or (r.first_as_of.date() if r.first_as_of else None)
    due = [
        d
        for d in days
        if chain_start is not None
        and d >= chain_start
        and datetime.combine(d, time()) + LEDGER_DONE_AFTER <= r.now
    ]
    lack = [d for d in due if d.isoformat() not in have]
    a(
        f"- Sổ ngày đã chốt hash: {len(due) - len(lack)}/{len(due)} ngày đã hết"
        + (f"; THIẾU {', '.join(d.isoformat() for d in lack)}" if lack else "")
        + f". Kiểm công khai: {LEDGER_REPO_URL}"
    )
    a(f"- Đính chính (`signal_corrections`) trong tuần: {len(r.corrections)}.")
    cc = r.cross_check
    lech = {k: v for k, v in cc.items() if k.startswith("lech_") or k == "thieu_nen"}
    a(
        f"- Đối chiếu độc lập evaluator (SQL thuần, mọi dòng e2): "
        f"{cc.get('so_tin_hieu')} tín hiệu, "
        + (
            "0 lệch, 0 thiếu nến."
            if not any(lech.values())
            else "**CÓ LỆCH**: " + ", ".join(f"{k} {v}" for k, v in lech.items() if v)
        )
    )
    red = [m for m in r.monitor if not m["ok"]]
    a(
        f"- Giám sát lúc lập báo cáo: {len(r.monitor) - len(red)}/{len(r.monitor)} "
        "check xanh"
        + (
            "; ĐỎ: " + ", ".join(f"{m['check_name']} (từ {m['since']})" for m in red)
            if red
            else ""
        )
        + ". (monitor_state chỉ có trạng thái hiện tại — lịch sử đỏ trong tuần "
        "xem tin bot cảnh báo / nhật ký.)"
    )
    a("")

    # 4. Người dùng
    a("## 4. Người dùng (chỉ số đếm, không định danh)")
    a("")
    u = r.users
    a(
        f"- Lúc lập báo cáo: {u['da_dong_y']} người đã đồng ý điều khoản, "
        f"{u['dang_theo_doi']} đang bật nhận tin. Người mới /start trong tuần: "
        f"{u['start_moi']}."
    )
    a(
        f"- Dùng lệnh trong tuần: {r.command_users} người — "
        + (
            ", ".join(f"/{c['command']} {c['luot']}" for c in r.commands)
            if r.commands
            else "chưa có lượt nào"
        )
        + "."
    )
    a(f"- Góp ý (/gopy) trong tuần: {r.feedback}.")
    a("")

    # 5. Sự cố
    a("## 5. Sự cố trong tuần")
    a("")
    if not r.dag_run_states:
        raise RuntimeError("dag_run trống cả tuần: Airflow không chạy hay sai DB?")
    tong = ", ".join(f"{d['state']} {d['n']}" for d in r.dag_run_states)
    a(
        f"DagRun Airflow bắt đầu trong tuần (bảng `dag_run`, DB `{AIRFLOW_DB}`): "
        f"{tong}."
    )
    a("")
    if r.dag_run_bad:
        a(
            "<!-- ĐIỀN TAY cột Ảnh hưởng + Nguyên nhân: đọc log task của từng lượt "
            "(dag_monitor: dòng {'…': 'RED'}); gộp các lượt cùng một sự cố. -->"
        )
        a("")
        a("| Bắt đầu (UTC) | DAG | Trạng thái | Ảnh hưởng | Nguyên nhân |")
        a("|---|---|---|---|---|")
        for d in r.dag_run_bad:
            a(
                f"| {d['start_date']:%d/%m %H:%M} | `{d['dag_id']}` | {d['state']} "
                "| ĐIỀN TAY | ĐIỀN TAY |"
            )
    else:
        a("Không có DagRun nào khác success.")
    a("")
    a(
        "<!-- ĐIỀN TAY: sự cố NGOÀI Airflow (bot, server, sổ công khai) từ "
        'docs/nhat-ky/, kể cả "không có" -->'
    )
    a("")
    return "\n".join(L)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def tool_commit() -> str:
    sha = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    tracked = [
        "scripts/bao_cao_tuan.py",
        "scripts/manual/doi_chieu_evaluator.sql",
        "bot/format.py",
    ]
    dirty = subprocess.run(
        ["git", "-C", str(ROOT), "status", "--porcelain", "--", *tracked],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return sha + ("+sua-chua-commit" if dirty else "")


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--ssh", required=True, help="user@host của EC2")
    ap.add_argument("--key", required=True, help="khóa SSH")
    ap.add_argument("--version", required=True, help="strategy_version, vd v1.0")
    ap.add_argument(
        "--den",
        type=date.fromisoformat,
        default=datetime.now(timezone.utc).date(),
        help="ngày kết thúc tuần (UTC, KHÔNG gồm), mặc định hôm nay",
    )
    ap.add_argument("--out-dir", type=Path, default=ROOT / "docs" / "bao-cao")
    ap.add_argument("--ghi-de", action="store_true", help="cho phép ghi đè file cũ")
    args = ap.parse_args(argv)

    end = datetime.combine(args.den, time())
    start = end - timedelta(days=7)
    out = args.out_dir / f"{args.den.isoformat()}_tuan_{args.version}.md"
    if out.exists() and not args.ghi_de:
        raise FileExistsError(f"{out} đã có — thêm --ghi-de nếu thật sự muốn ghi đè")

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    raw = fetch_all(
        ssh_runner(args.ssh, args.key), build_queries(args.version, start, end)
    )
    raw.update(
        fetch_all(
            ssh_runner(args.ssh, args.key, remote_psql(AIRFLOW_DB)),
            build_airflow_queries(start, end),
        )
    )
    rep = build_report(raw, args.version, start, end, now, tool_commit())
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(rep), encoding="utf-8")
    print(f"Đã ghi {out}. NHỚ điền mục 5 (sự cố) trước khi công bố.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
