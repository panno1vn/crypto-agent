"""trader/publish.py: status.json cho trang trader (file 19 §11 bước 4, §14).

Events lấy từ engine + reconcile THẬT trên sàn giả (helper của
test_trader_compliance), không viết tay. Điều phải giữ:
  - C1 tính theo CÁC KHOẢNG bật auto-trade, không chỉ lần bật gần nhất.
  - "Đủ C2–C9" chỉ đếm lệnh ở trạng thái cuối; aborted nằm trong mẫu số.
  - Bản ghi bị sửa → lệnh rơi vào failed_signal_ids.
  - Trang chỉ nhận trường event trong danh sách trắng (không lộ đầu vào/msg lỗi).
  - Thiếu trường / sai kiểu → StatusSchemaError; ghi file nguyên tử.
"""

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from tests.unit import test_trader_compliance as tc
from trader import publish as P

AS_OF = tc.AS_OF  # 2025-12-03 09:00 UTC
NOW_TS = tc.T0 + 3600


def _row(sid, status, *, decision="enter", as_of=AS_OF, exit_reason=None, **kw):
    closed = status == "closed"
    return P.TradeRow(
        signal_id=sid,
        as_of=as_of,
        coin="SOLUSDT",
        direction="short",
        entry_price=D("100"),
        stop_loss=D("102"),
        take_profit=D("96"),
        trader_version="t1",
        decision=decision,
        skip_reason=kw.get("skip_reason"),
        status=status,
        side=None if decision == "skip" else "SELL",
        qty=None if decision == "skip" else D("5"),
        sl_trigger=None if decision == "skip" else D("102"),
        tp_trigger=None if decision == "skip" else D("96"),
        entry_avg_price=None if decision == "skip" else D("100"),
        opened_at=None if decision == "skip" else AS_OF,
        exit_reason=exit_reason,
        exit_avg_price=D("102") if closed else None,
        closed_at=AS_OF + timedelta(hours=1) if closed else None,
    )


def _closed_sl_events():
    fx, _, ev = tc.opened()
    fx.set_mark("SOLUSDT", D("102.5"))
    u = tc.reconcile(fx, tc.T0 + 600)
    return ev + u.events


def _build(trades, by_sig, pushed, **kw):
    args = dict(
        now_ts=NOW_TS,
        strategy_version="v1.0",
        wallet_name="cong-khai",
        wallet_autotrade=True,
        trades=trades,
        events_by_signal=by_sig,
        pushed_ids=pushed,
        heartbeat=None,
        snapshots=[],
        history_days=7,
    )
    args.update(kw)
    return P.build_status(**args)


# ---------------------------------------------------------------- khoảng bật


def test_autotrade_windows_bat_tat_bat():
    w = P.autotrade_windows(
        [(30, "autotrade_on"), (10, "autotrade_on"), (20, "autotrade_off")], 99
    )
    assert w == [(10, 20), (30, 99)]  # sắp theo ts, khoảng mở đóng ở now


def test_autotrade_windows_bat_hai_lan_giu_moc_dau_tat_khi_dang_tat_bo_qua():
    w = P.autotrade_windows(
        [(5, "autotrade_off"), (10, "autotrade_on"), (15, "autotrade_on")], 50
    )
    assert w == [(10, 50)]


def test_autotrade_windows_tu_choi_event_la():
    with pytest.raises(ValueError, match="bật/tắt"):
        P.autotrade_windows([(1, "decision")], 2)


def test_pushed_in_windows_bien_dong_mo():
    t = AS_OF.replace(tzinfo=timezone.utc).timestamp()
    sigs = [
        (1, AS_OF),
        (2, AS_OF + timedelta(hours=1)),
        (3, AS_OF - timedelta(hours=1)),
    ]
    # [t, t+3600): as_of = t vào, as_of = t+3600 KHÔNG vào (cùng mốc ≥ của store)
    assert P.pushed_in_windows(sigs, [(t, t + 3600)]) == [1]
    assert P.pushed_in_windows(sigs, []) == []


# ---------------------------------------------------------------- tuân thủ


def test_dem_tuan_thu_va_vi_the_mo():
    closed = _closed_sl_events()
    _, _, opened_ev = tc.opened()
    trades = [
        _row(1, "closed", exit_reason="sl"),
        _row(2, "open", as_of=AS_OF + timedelta(hours=1)),
    ]
    st = _build(trades, {1: closed, 2: opened_ev}, pushed=[1, 2, 3])
    c = st["compliance"]
    assert c["c1"]["ok"] is False and "THIẾU [3]" in c["c1"]["detail"]
    assert (c["c1"]["pushed"], c["c1"]["decided"]) == (3, 2)
    assert (c["entered"], c["checked"], c["fully_passed"]) == (2, 1, 1)
    assert c["failed_signal_ids"] == []
    # trần của 2 lệnh, mỗi lệnh tính lại bằng hàm của compliance
    want = tc.K.naked_seconds(closed) + tc.K.naked_seconds(opened_ev)
    assert c["naked_total_s"] == pytest.approx(want)
    assert [t["signal_id"] for t in st["open_positions"]] == [2]
    assert [t["signal_id"] for t in st["timeline"]] == [2, 1]  # mới nhất trước


def test_ban_ghi_bi_sua_vao_danh_sach_truot():
    bad = tc.tamper(_closed_sl_events(), "entry_filled", side="BUY")
    st = _build([_row(1, "closed", exit_reason="sl")], {1: bad}, pushed=[1])
    c = st["compliance"]
    assert c["failed_signal_ids"] == [1]
    assert (c["checked"], c["fully_passed"]) == (1, 0)
    c3 = {x["code"]: x for x in st["timeline"][0]["ticket"]["checks"]}["C3"]
    assert c3["ok"] is False


def test_aborted_nam_trong_mau_so_va_truot():
    inp = tc._inp()
    ev = [tc._decision_event(inp, tc.R.decide(inp))]
    st = _build([_row(1, "aborted")], {1: ev}, pushed=[1])
    c = st["compliance"]
    assert (c["entered"], c["checked"], c["fully_passed"]) == (1, 1, 0)
    assert c["failed_signal_ids"] == [1]
    assert st["open_positions"] == []


def test_skip_khong_tinh_vao_lenh_vao():
    inp = tc._inp()
    late = tc.replace(inp, now=inp.now + timedelta(hours=3))  # quá 2 giờ → skip
    dec = tc.R.decide(late)
    assert dec.action == "skip"
    ev = [tc._decision_event(late, dec)]
    st = _build(
        [_row(1, "skipped", decision="skip", skip_reason=dec.reason)], {1: ev}, [1]
    )
    c = st["compliance"]
    assert c["c1"]["ok"] is True
    assert (c["entered"], c["checked"]) == (0, 0)
    assert st["timeline"][0]["skip_reason"] == dec.reason


def test_lich_su_cu_khong_len_timeline_nhung_van_tinh_tuan_thu():
    old = AS_OF - timedelta(days=10)
    st = _build(
        [_row(1, "closed", as_of=old, exit_reason="sl")],
        {1: _closed_sl_events()},
        pushed=[1],
    )
    assert st["timeline"] == []
    assert st["compliance"]["fully_passed"] == 1


def test_event_chi_len_truong_danh_sach_trang():
    ev = _closed_sl_events()
    st = _build([_row(1, "closed", exit_reason="sl")], {1: ev}, pushed=[1])
    out = st["timeline"][0]["events"]
    dec = [e for e in out if e["kind"] == "decision"][0]
    assert set(dec) == {"ts", "kind"}  # không có input (số dư) / decision
    filled = [e for e in out if e["kind"] == "entry_filled"][0]
    assert filled["side"] == "SELL" and "order_id" in filled
    for e in out:
        assert set(e) <= {"ts", "kind", *P.EVENT_FIELDS}


def test_so_va_gio_dinh_dang():
    assert P._num(D("0.00001230")) == "0.0000123"
    assert P._num(D("100")) == "100"
    assert P._iso(datetime(2026, 12, 4, 1, 2, 3)) == "2026-12-04T01:02:03Z"
    with pytest.raises(ValueError, match="naive"):
        P._iso(datetime(2026, 12, 4, tzinfo=timezone.utc))


def test_live_statuses_khop_store():
    from trader import store

    assert set(P.LIVE_STATUSES) == set(store.LIVE_STATUSES)


def test_history_days_phai_duong():
    with pytest.raises(ValueError, match="history_days"):
        _build([], {}, [], history_days=0)


# ---------------------------------------------------------------- schema + ghi


def _ok_status():
    return _build(
        [_row(1, "closed", exit_reason="sl")], {1: _closed_sl_events()}, pushed=[1]
    )


@pytest.mark.parametrize(
    "mutate, msg",
    [
        (lambda d: d.pop("compliance"), "thiếu trường 'compliance'"),
        (lambda d: d["compliance"].pop("naked_total_s"), "naked_total_s"),
        (lambda d: d["compliance"].update(entered=True), "cần int, nhận bool"),
        (lambda d: d.update(sealed=True), "sealed"),
        (lambda d: d["timeline"][0].pop("ticket"), "thiếu trường 'ticket'"),
        (lambda d: d["timeline"][0]["ticket"].update(checks=[]), "thiếu checks"),
        (lambda d: d["heartbeat"].pop("last_ok_at"), "last_ok_at"),
    ],
)
def test_validate_status_bat_loi(mutate, msg):
    d = _ok_status()
    P.validate_status(d)
    mutate(d)
    with pytest.raises(P.StatusSchemaError, match=msg):
        P.validate_status(d)


def test_write_local_nguyen_tu(tmp_path):
    out = tmp_path / "site" / "status.json"
    st = _ok_status()
    P.write_local(out, st)
    assert json.loads(out.read_text(encoding="utf-8")) == st

    bad = dict(st)
    bad.pop("timeline")
    with pytest.raises(P.StatusSchemaError):
        P.write_local(out, bad)
    # file cũ còn nguyên, không sót file tạm
    assert json.loads(out.read_text(encoding="utf-8")) == st
    assert [p.name for p in out.parent.iterdir()] == ["status.json"]


def test_publish_phan_thuan_khong_keo_theo_db():
    import subprocess
    import sys

    code = "import sys, trader.publish; print('sqlalchemy' in sys.modules)"
    r = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert r.stdout.strip() == "False"
