"""
tests/unit/test_bao_cao_tuan.py

Hàm thuần của scripts/bao_cao_tuan.py: literal SQL an toàn, runner subprocess
(chạy `sh` thật, không mock), lệnh độc lập, độ đầy đủ, phân vị, kết xuất.
"""

from datetime import datetime, timedelta

import pytest

from scripts import bao_cao_tuan as bc

T0 = datetime(2026, 12, 1, 0, 0)
END = datetime(2026, 12, 7, 0, 0)
START = END - timedelta(days=7)


def _o(id_, coin, h, outcome, exit_h=None, ret=-2.5, bh=-0.5, direction="short"):
    return bc._row(
        {
            "id": id_, "coin": coin, "as_of": (T0 + timedelta(hours=h)).isoformat(),
            "direction": direction, "evaluator_version": "e2", "outcome": outcome,
            "return_pct": None if outcome == "no_trade" else ret,
            "fwd_return_24h": -1.0,
            "bh_return_pct": None if outcome == "no_trade" else bh,
            "exit_time": None if exit_h is None else (T0 + timedelta(hours=exit_h)).isoformat(),
        }
    )  # fmt: skip


# ---- literal SQL ---------------------------------------------------------


def test_sql_literals_hop_le():
    lit = bc.sql_literals("v1.0", START, END)
    assert lit == {
        "v": "'v1.0'",
        "start": "TIMESTAMP '2026-11-30 00:00:00'",
        "end": "TIMESTAMP '2026-12-07 00:00:00'",
    }
    assert bc.sql_literals("v1.0-dev", START, END)["v"] == "'v1.0-dev'"


@pytest.mark.parametrize("v", ["v1.0'; DELETE FROM signal_log; --", "1.0", "v1.0 ", ""])
def test_sql_literals_tu_choi_version_la(v):
    with pytest.raises(ValueError, match="version"):
        bc.sql_literals(v, START, END)


def test_sql_literals_tu_choi_mui_gio_va_cua_so_rong():
    from datetime import timezone

    with pytest.raises(ValueError, match="naive"):
        bc.sql_literals("v1.0", START.replace(tzinfo=timezone.utc), END)
    with pytest.raises(ValueError, match="rỗng"):
        bc.sql_literals("v1.0", END, END)


def test_build_queries_boc_json_va_co_doi_chieu():
    qs = bc.build_queries("v1.0", START, END)
    assert set(qs) == set(bc.QUERIES) | {"doi_chieu"}
    for name, sql in qs.items():
        assert sql.startswith("SELECT coalesce(json_agg(t), '[]'::json) FROM ("), name
        assert sql.rstrip().endswith(") t"), name
    # dấu ; cuối file SQL bị bỏ (không thì subquery lỗi cú pháp)
    assert ";\n) t" not in qs["doi_chieu"]


# ---- runner (subprocess thật) --------------------------------------------


def test_runner_doc_json_tu_stdout_va_nhan_sql_qua_stdin():
    run = bc.make_runner(["sh", "-c", 'read x; printf \'[{"sql": "%s"}]\' "$x"'])
    assert run("SELECT 1") == [{"sql": "SELECT 1"}]


def test_runner_exit_khac_0_thi_raise_kem_stderr():
    run = bc.make_runner(
        ["sh", "-c", "cat >/dev/null; echo 'ERROR: loi gia' >&2; exit 3"]
    )
    with pytest.raises(RuntimeError, match="exit 3.*loi gia"):
        run("SELECT 1")


def test_runner_stdout_rong_thi_raise():
    run = bc.make_runner(["sh", "-c", "cat >/dev/null"])
    with pytest.raises(RuntimeError, match="rỗng"):
        run("SELECT 1")


def test_fetch_all_tu_choi_ket_qua_khong_phai_mang():
    with pytest.raises(RuntimeError, match="mảng"):
        bc.fetch_all(lambda sql: {"a": 1}, {"x": "SELECT 1"})


# ---- lệnh độc lập --------------------------------------------------------


def test_lenh_doc_lap_bo_lenh_chong_cung_coin():
    rows = [
        _o(1, "BTCUSDT", 0, "sl", exit_h=2),
        _o(2, "BTCUSDT", 1, "sl", exit_h=2),  # vị thế 1 chưa đóng
        _o(3, "BTCUSDT", 2, "sl", exit_h=5),  # 2:00 < 2:15 (nến thoát chưa xong)
        _o(4, "BTCUSDT", 3, "tp", exit_h=6),  # 3:00 ≥ 2:15 → độc lập
        _o(5, "ETHUSDT", 1, "sl", exit_h=4),  # coin khác: không bị BTC chặn
        _o(6, "ETHUSDT", 2, "no_trade"),
    ]
    assert [r.id for r in bc.independent_trades(rows)] == [1, 4, 5]


def test_lenh_doc_lap_thieu_exit_time_thi_raise():
    with pytest.raises(ValueError, match="exit_time"):
        bc.independent_trades([_o(1, "BTCUSDT", 0, "sl", exit_h=None)])


# ---- độ đầy đủ -----------------------------------------------------------


def test_gio_phai_co_tu_tin_hieu_dau_toi_het_luot_advisory():
    first = T0 + timedelta(hours=1)
    now = T0 + timedelta(hours=4, minutes=44)  # lượt 4:00 chưa qua 4:45
    hs = bc.expected_hours(START, END, first, now)
    assert hs == [T0 + timedelta(hours=h) for h in (1, 2, 3)]
    assert bc.expected_hours(START, END, None, now) == []


def test_gio_phai_co_lam_tron_len_khi_tin_hieu_dau_le():
    first = T0 + timedelta(minutes=30)
    hs = bc.expected_hours(START, END, first, T0 + timedelta(hours=3))
    assert hs[0] == T0 + timedelta(hours=1)


def test_cap_thieu():
    hs = [T0, T0 + timedelta(hours=1)]
    sig = [bc._row({"coin": "BTCUSDT", "as_of": T0.isoformat()})]
    assert bc.missing_pairs(sig, hs, ("BTCUSDT", "ETHUSDT")) == [
        (T0, "ETHUSDT"),
        (T0 + timedelta(hours=1), "BTCUSDT"),
        (T0 + timedelta(hours=1), "ETHUSDT"),
    ]


def test_phan_vi_nearest_rank():
    xs = [float(i) for i in range(10, 0, -1)]
    assert bc.nearest_rank(xs, 0.5) == 5.0
    assert bc.nearest_rank(xs, 0.95) == 10.0
    assert bc.nearest_rank([], 0.5) is None


def test_parse_ts_tu_choi_mui_gio():
    with pytest.raises(ValueError, match="naive"):
        bc.parse_ts("2026-12-01T00:00:00+07:00")


# ---- báo cáo -------------------------------------------------------------


def _raw(**over):
    raw = {
        "dau_version": [{"dau": T0.isoformat()}],
        "tin_hieu": [
            {"id": 1, "coin": "BTCUSDT", "as_of": T0.isoformat(), "direction": "short",
             "should_trade": True},
            {"id": 2, "coin": "ETHUSDT", "as_of": T0.isoformat(), "direction": "long",
             "should_trade": False},
        ],  # fmt: skip
        "ket_qua": [],
        "giai_thich": [
            {"explanation_status": "ok", "llm_latency_s": 1.5},
            {"explanation_status": "llm_error", "llm_latency_s": None},
        ],
        "so_ngay_dau": [{"dau": "2026-11-30"}],
        "so_ngay": [{"day": "2026-12-01", "n_signal_log": 120}],
        "dinh_chinh": [],
        "nguoi_dung": [{"da_dong_y": 3, "start_moi": 2, "dang_theo_doi": 2}],
        "lenh_bot": [{"command": "tinhieu", "luot": 7, "nguoi": 2}],
        "nguoi_dung_lenh": [{"nguoi": 2}],
        "gop_y": [{"n": 1}],
        "giam_sat": [
            {"check_name": "a", "ok": True, "since": None, "checked_at": None},
            {"check_name": "b", "ok": False, "since": "2026-12-06T10:00:00",
             "checked_at": None},
        ],  # fmt: skip
        "doi_chieu": [
            {"muc": "TONG", "so_tin_hieu": 4, "thieu_nen": 0, "lech_outcome": 0}
        ],
        "dag_run_tong": [{"state": "success", "n": 3194}],
        "dag_run_loi": [],
    }
    raw.update(over)
    return raw


def _md(raw, now=END):
    rep = bc.build_report(
        raw, "v1.0", START, END, now, "abc1234", ("BTCUSDT", "ETHUSDT")
    )
    return bc.render(rep)


def test_bao_cao_chua_co_ket_qua():
    md = _md(_raw())
    assert "chiến lược `v1.0`" in md
    assert "2 tín hiệu, 1 có lệnh" in md
    assert "Chưa có tín hiệu nào đủ 72 giờ để chấm." in md
    assert "ok 1" in md and "llm_error 1" in md
    assert "ĐỎ: b" in md
    assert "0 lệch, 0 thiếu nến." in md
    assert "Góp ý (/gopy) trong tuần: 1." in md
    assert "ĐIỀN TAY" in md
    # sổ CHUNG mọi version: 30/11 cũng phải có. Có 01/12; 30/11, 02..05 thiếu;
    # 06/12 chốt lúc 07/12 00:30 → chưa tới hạn lúc END = 07/12 00:00
    assert (
        "1/6 ngày đã hết; THIẾU 2026-11-30, 2026-12-02, 2026-12-03, 2026-12-04, 2026-12-05"
        in md
    )


def test_bao_cao_co_ket_qua_hai_cach_dem():
    rows = [
        {"id": 1, "coin": "BTCUSDT", "as_of": T0.isoformat(), "direction": "short",
         "evaluator_version": "e2", "outcome": "sl", "return_pct": -2.5,
         "fwd_return_24h": 1.0, "bh_return_pct": 2.0,
         "exit_time": (T0 + timedelta(hours=2)).isoformat()},
        {"id": 2, "coin": "BTCUSDT", "as_of": (T0 + timedelta(hours=1)).isoformat(),
         "direction": "short", "evaluator_version": "e2", "outcome": "sl",
         "return_pct": -2.5, "fwd_return_24h": 1.0, "bh_return_pct": 2.0,
         "exit_time": (T0 + timedelta(hours=2)).isoformat()},
    ]  # fmt: skip
    md = _md(_raw(ket_qua=rows))
    assert "2 tín hiệu đã chấm; 2 lệnh" in md
    assert "**Lệnh độc lập (mỗi coin 1 vị thế, bỏ lệnh chồng):** 1 lệnh" in md
    assert (
        "| BTCUSDT | 2 lệnh, TB -2,50 % (mua & giữ +2,00 %) | 1 lệnh, TB -2,50 % |"
        in md
    )


def test_bao_cao_doi_chieu_lech_thi_noi_ro():
    md = _md(_raw(doi_chieu=[{"so_tin_hieu": 4, "thieu_nen": 0, "lech_outcome": 2}]))
    assert "**CÓ LỆCH**: lech_outcome 2" in md


def test_bao_cao_coin_la_thi_raise():
    bad = _raw()
    bad["tin_hieu"][0]["coin"] = "DOGEUSDT"
    with pytest.raises(ValueError, match="coin lạ"):
        _md(bad)


def test_bao_cao_version_chua_co_tin_hieu():
    md = _md(_raw(dau_version=[{"dau": None}], tin_hieu=[], giai_thich=[]))
    assert "Chưa có tín hiệu nào của `v1.0`." in md
    assert "- Lời giải thích LLM: 0 bản.\n" in md
    assert "để chấm.\n\n## 3." in md
    assert "chưa có giờ nào phải có tín hiệu" in md


def test_do_day_du_dem_dung_cap_thieu():
    now = T0 + timedelta(hours=1, minutes=50)  # phải có 0:00 và 1:00
    md = _md(_raw(), now=now)
    # có BTC 0:00 + ETH 0:00; thiếu BTC 1:00 + ETH 1:00
    assert (
        "2/4 cặp (giờ, coin) = 50,00 %; thiếu: 01/12 01:00 BTCUSDT, 01/12 01:00 ETHUSDT."
        in md
    )


def test_so_ngay_toi_han_sau_luot_chot_0030():
    raw = _raw(so_ngay=[])
    md = _md(raw, now=datetime(2026, 12, 1, 0, 44))  # 30/11 chốt 00:30 + biên 15'
    assert "0/0 ngày đã hết" in md
    md = _md(raw, now=datetime(2026, 12, 1, 0, 45))
    assert "0/1 ngày đã hết; THIẾU 2026-11-30" in md


def test_so_ngay_khong_doi_ngay_truoc_dau_chuoi():
    # chuỗi sổ bắt đầu 01/12 (như server: 21/11) → 30/11 không thể có, không đòi
    md = _md(_raw(so_ngay_dau=[{"dau": "2026-12-01"}]))
    assert "1/5 ngày đã hết; THIẾU 2026-12-02, 2026-12-03, 2026-12-04, 2026-12-05" in md


def test_so_ngay_chua_co_so_nao_thi_tinh_tu_tin_hieu_dau():
    md = _md(_raw(so_ngay_dau=[{"dau": None}], so_ngay=[]))
    # tín hiệu đầu 01/12 → đòi 01..05/12
    assert "0/5 ngày đã hết; THIẾU 2026-12-01" in md


def test_main_khong_ghi_de_file_co_san(tmp_path):
    f = tmp_path / "2026-12-07_tuan_v1.0.md"
    f.write_text("cu")
    with pytest.raises(FileExistsError):
        bc.main(["--ssh", "x@y", "--key", "k", "--version", "v1.0", "--den", "2026-12-07",
                 "--out-dir", str(tmp_path)])  # fmt: skip
    assert f.read_text() == "cu"


# ---- mục 5: dag_run ---------------------------------------------------------


def test_airflow_queries_moc_utc_ro_rang_va_lay_moi_trang_thai_khac_success():
    q = bc.build_airflow_queries(START, END)
    assert set(q) == {"dag_run_tong", "dag_run_loi"}
    for sql in q.values():
        assert sql.startswith("SELECT coalesce(json_agg(t), '[]'::json) FROM (")
        assert f"(TIMESTAMP '{START:%Y-%m-%d %H:%M:%S}' AT TIME ZONE 'UTC')" in sql
    assert "IS DISTINCT FROM 'success'" in q["dag_run_loi"]
    assert "(start_date AT TIME ZONE 'UTC') AS start_date" in q["dag_run_loi"]
    with pytest.raises(ValueError):
        bc.build_airflow_queries(END, START)


def test_remote_psql_airflow_chi_doc_dung_db():
    cmd = bc.remote_psql(bc.AIRFLOW_DB)
    assert '-d "airflow_db"' in cmd and "default_transaction_read_only=on" in cmd
    assert bc.REMOTE_PSQL == bc.remote_psql("$POSTGRES_DB")


def test_muc_5_liet_ke_moi_dag_run_khong_success():
    md = _md(
        _raw(
            dag_run_tong=[{"state": "failed", "n": 2}, {"state": "success", "n": 3197}],
            dag_run_loi=[
                {"dag_id": "dag_monitor", "state": "failed",
                 "execution_date": "2026-12-07T11:30:00",
                 "start_date": "2026-12-07T11:45:00.91258"},
                {"dag_id": "dag_monitor", "state": "failed",
                 "execution_date": "2026-12-07T11:45:00",
                 "start_date": "2026-12-07T12:00:00.807058"},
            ],
        )
    )  # fmt: skip
    sec5 = md.split("## 5.")[1]
    assert "failed 2, success 3197" in sec5
    assert "| 07/12 11:45 | `dag_monitor` | failed | ĐIỀN TAY | ĐIỀN TAY |" in sec5
    assert "| 07/12 12:00 | `dag_monitor` | failed |" in sec5
    assert "NGOÀI Airflow" in sec5


def test_muc_5_khong_co_loi_van_ghi_tong_va_nhac_su_co_ngoai_airflow():
    sec5 = _md(_raw()).split("## 5.")[1]
    assert "success 3194" in sec5 and "Không có DagRun nào khác success." in sec5
    assert "ĐIỀN TAY: sự cố NGOÀI Airflow" in sec5


def test_muc_5_dag_run_trong_ca_tuan_thi_raise():
    with pytest.raises(RuntimeError, match="dag_run trống"):
        _md(_raw(dag_run_tong=[]))


def test_muc_5_thoi_gian_co_mui_gio_thi_raise():
    bad = [{"dag_id": "x", "state": "failed", "execution_date": "2026-12-07T11:30:00",
            "start_date": "2026-12-07T11:45:00+00:00"}]  # fmt: skip
    with pytest.raises(ValueError, match="múi giờ"):
        _md(_raw(dag_run_tong=[{"state": "failed", "n": 1}], dag_run_loi=bad))


def test_main_truy_van_ca_hai_db_va_ghi_muc_5(tmp_path, monkeypatch):
    """SSH là phụ thuộc mạng → thay runner + fetch_all; phần còn lại chạy thật."""
    raw = _raw(
        dag_run_tong=[{"state": "failed", "n": 1}, {"state": "success", "n": 9}],
        dag_run_loi=[{"dag_id": "dag_monitor", "state": "failed",
                      "execution_date": "2026-12-07T11:30:00",
                      "start_date": "2026-12-06T11:45:00"}],
    )  # fmt: skip
    calls = []

    def fake_ssh_runner(host, key, remote=bc.REMOTE_PSQL):
        return remote

    def fake_fetch_all(run, queries):
        calls.append((run, sorted(queries)))
        return {k: raw[k] for k in queries}

    monkeypatch.setattr(bc, "ssh_runner", fake_ssh_runner)
    monkeypatch.setattr(bc, "fetch_all", fake_fetch_all)
    monkeypatch.setattr(bc, "tool_commit", lambda: "abc1234")
    bc.main(["--ssh", "x@y", "--key", "k", "--version", "v1.0", "--den", "2026-12-07",
             "--out-dir", str(tmp_path)])  # fmt: skip
    assert calls[1] == (bc.remote_psql("airflow_db"), ["dag_run_loi", "dag_run_tong"])
    assert calls[0][0] == bc.REMOTE_PSQL and "dag_run_tong" not in calls[0][1]
    md = (tmp_path / "2026-12-07_tuan_v1.0.md").read_text(encoding="utf-8")
    assert "failed 1, success 9" in md and "| 06/12 11:45 | `dag_monitor` |" in md
