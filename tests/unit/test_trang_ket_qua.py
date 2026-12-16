"""
tests/unit/test_trang_ket_qua.py — dữ liệu trang kết quả công khai từ sổ.

Sổ thử dựng bằng chính agent.ledger_export.canonical_day + sha256 (cùng định
dạng file server công bố), không viết tay JSON.
"""

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from agent.ledger_export import GENESIS, HASHES_FILE, canonical_day, sha256
from scripts import trang_ket_qua as tk

COINS = ("BTCUSDT", "ETHUSDT")
NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)
EPOCH = datetime(1970, 1, 1)


def _ep(t: datetime) -> float:
    return (t - EPOCH).total_seconds()


def _sig(id_, coin, as_of, direction="short", version="v1.0", trade=True):
    return {
        "id": id_, "as_of": as_of.isoformat(), "coin": coin,
        "strategy_version": version, "strategy_hash": "h", "code_version": "c",
        "direction": direction, "confidence": "0.8500", "should_trade": trade,
        "technical_score": "0.5", "sentiment_score": None, "news_score": None,
        "sentiment_available": True, "news_status": "neutral",
        "entry_price": "100", "stop_loss": "103", "take_profit": "94",
        "rr_ratio": "2.0", "risk_level": "medium", "inputs": {},
        "created_ts": _ep(as_of + timedelta(minutes=35)),
    }  # fmt: skip


def _out(id_, sig_id, outcome, ret, bh, exit_time, evaluated):
    return {
        "id": id_, "signal_id": sig_id, "evaluator_version": "e2",
        "outcome": outcome, "exit_time": exit_time.isoformat() if exit_time else None,
        "exit_price": "1", "return_pct": ret, "bars_to_exit": 4,
        "fwd_return_4h": "0", "fwd_return_24h": "-1.0", "fwd_return_72h": "0",
        "bh_return_pct": bh, "evaluated_ts": _ep(evaluated),
    }  # fmt: skip


def _write_ledger(path, days):
    """days: [(date, {signal_log, signal_outcomes, signal_corrections})]."""
    prev, lines = GENESIS, []
    for d, rows in days:
        full = {"advisories": [], "signal_log": [], "signal_outcomes": [],
                "signal_corrections": [], **rows}  # fmt: skip
        content = canonical_day(d, prev, full)
        (path / f"{d.isoformat()}.json").write_bytes(content)
        prev = sha256(content)
        lines.append(f"{d.isoformat()} {prev}\n")
    (path / HASHES_FILE).write_text("".join(lines))


D1, D2 = date(2026, 12, 1), date(2026, 12, 2)
T0 = datetime(2026, 12, 1, 22)
T1 = datetime(2026, 12, 1, 23)


def _ledger(path, outcomes2=None):
    day1 = {
        "signal_log": [
            _sig(1, "BTCUSDT", T0),
            _sig(2, "ETHUSDT", T0, trade=False, direction="neutral"),
            _sig(3, "BTCUSDT", T1),  # chồng lệnh 1 (lệnh 1 thoát 01:00 ngày 2)
            _sig(4, "ETHUSDT", T1),
            _sig(9, "BTCUSDT", datetime(2026, 11, 30, 5), version="v1.0-dev"),
        ]
    }
    exit1 = datetime(2026, 12, 2, 1)
    day2 = {
        "signal_log": [],
        "signal_outcomes": outcomes2
        if outcomes2 is not None
        else [
            _out(1, 1, "tp", "6.0000", "-2.0000", exit1, datetime(2026, 12, 2, 3)),
            _out(2, 2, "no_trade", None, None, None, datetime(2026, 12, 2, 3)),
            _out(3, 3, "sl", "-3.0000", "1.0000", exit1, datetime(2026, 12, 2, 4)),
            _out(4, 4, "sl", "-3.2000", "0.5000", exit1, datetime(2026, 12, 2, 5)),
            _out(9, 9, "tp", "9.0000", "0", exit1, datetime(2026, 12, 2, 5)),
        ],
    }
    _write_ledger(path, [(D1, day1), (D2, day2)])


def test_so_lieu_khop_ham_bot_va_bao_cao(tmp_path):
    _ledger(tmp_path)
    d = tk.build_data(tmp_path, "v1.0", NOW, coins=COINS)

    assert d["ledger"]["n_days"] == 2 and d["ledger"]["hash_chain_ok"] is True
    assert d["ledger"]["last_hash"] == sha256(
        (tmp_path / "2026-12-02.json").read_bytes()
    )
    # v1.0-dev (id 9) không được tính
    assert d["signals"]["total"] == 4 and d["signals"]["with_trade"] == 3
    assert d["signals"]["first_as_of"] == "2026-12-01T22:00:00"
    # 22:00, 23:00 ngày 1 + 24 giờ ngày 2 = 26 giờ × 2 coin; có 4 cặp
    assert (d["signals"]["expected"], d["signals"]["present"]) == (52, 4)

    (r,) = d["results"]
    ps = r["per_signal"]
    assert (ps["n_evaluated"], ps["n_trades"]) == (4, 3)
    assert ps["outcomes"] == {"tp": 1, "sl": 2}
    assert ps["avg_return_pct"] == pytest.approx((6.0 - 3.0 - 3.2) / 3)
    assert ps["tp_rate"] == pytest.approx(1 / 3)
    # lệnh 3 (BTC 23:00) chồng lệnh 1 → bỏ; ETH lệnh 4 giữ
    ind = r["independent"]
    assert ind["n_trades"] == 2
    assert ind["avg_return_pct"] == pytest.approx((6.0 - 3.2) / 2)
    assert [t["coin"] for t in r["independent_trades"]] == ["BTCUSDT", "ETHUSDT"]
    by_coin = {c["coin"]: c for c in r["per_coin"]}
    assert by_coin["BTCUSDT"]["per_signal"]["n_trades"] == 2
    assert by_coin["BTCUSDT"]["independent"]["n_trades"] == 1
    # tín hiệu mới nhất: mốc 23:00, 2 coin
    assert [(x["as_of"], x["coin"]) for x in d["latest"]] == [
        ("2026-12-01T23:00:00", "BTCUSDT"),
        ("2026-12-01T23:00:00", "ETHUSDT"),
    ]


def test_moc_truoc_chi_tinh_ket_qua_cham_truoc_moc(tmp_path):
    _ledger(tmp_path)
    d = tk.build_data(
        tmp_path, "v1.0", NOW, before=datetime(2026, 12, 2, 4), coins=COINS
    )
    assert d["results"][0]["per_signal"]["n_evaluated"] == 2  # id 1, 2 (03:00)
    assert d["results_before"] == "2026-12-02T04:00:00"


def test_file_bi_sua_thi_raise(tmp_path):
    _ledger(tmp_path)
    # "sửa sổ": đổi 1 ký tự lợi nhuận ở ngày có kết quả; file vẫn là JSON hợp lệ
    q = tmp_path / "2026-12-02.json"
    before = q.read_bytes()
    q.write_bytes(before.replace(b'"6.0000"', b'"7.0000"', 1))
    assert q.read_bytes() != before and json.loads(q.read_bytes())
    with pytest.raises(tk.LedgerDataError, match="không qua kiểm hash"):
        tk.build_data(tmp_path, "v1.0", NOW, coins=COINS)


def test_thieu_hashes_txt_thi_raise(tmp_path):
    _ledger(tmp_path)
    (tmp_path / HASHES_FILE).unlink()
    with pytest.raises(tk.LedgerDataError, match="hashes.txt"):
        tk.build_data(tmp_path, "v1.0", NOW, coins=COINS)


def test_ket_qua_tro_toi_tin_hieu_khong_co_thi_raise(tmp_path):
    exit1 = datetime(2026, 12, 2, 1)
    _ledger(
        tmp_path,
        outcomes2=[_out(1, 777, "tp", "1", "0", exit1, datetime(2026, 12, 2, 3))],
    )
    with pytest.raises(tk.LedgerDataError, match="không có trong sổ"):
        tk.build_data(tmp_path, "v1.0", NOW, coins=COINS)


def test_trung_id_thi_raise(tmp_path):
    exit1 = datetime(2026, 12, 2, 1)
    o = _out(1, 1, "tp", "1", "0", exit1, datetime(2026, 12, 2, 3))
    _ledger(tmp_path, outcomes2=[o, dict(o)])
    with pytest.raises(tk.LedgerDataError, match="trùng id"):
        tk.build_data(tmp_path, "v1.0", NOW, coins=COINS)


def test_version_khong_co_tin_hieu_thi_raise(tmp_path):
    _ledger(tmp_path)
    with pytest.raises(tk.LedgerDataError, match="v9"):
        tk.build_data(tmp_path, "v9", NOW, coins=COINS)


def test_main_ghi_json(tmp_path, capsys):
    led = tmp_path / "ledger"
    led.mkdir()
    _ledger(led)
    out = tmp_path / "site" / "data.json"
    # coin mặc định = BOT_COINS (5 coin) → sổ thử 2 coin vẫn hợp lệ
    assert tk.main(["--ledger", str(led), "--out", str(out)]) == 0
    d = json.loads(out.read_text(encoding="utf-8"))
    assert d["format"] == tk.DATA_FORMAT and d["strategy_version"] == "v1.0"
    assert "3 lệnh đã chấm" in capsys.readouterr().out
