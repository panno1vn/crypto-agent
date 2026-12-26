"""
TransientReadGate (trader/run.py): lỗi đọc ảnh chụp sàn đầu vòng chỉ báo ĐỎ khi
lặp TRANSIENT_RED_AFTER vòng liên tiếp; mọi lỗi khác báo ngay.

Lớp thuần, không cần DB / mạng. Số liệu thật dẫn tới thay đổi: 12 lần
ConnectionError ở positions() 17–26/12, mỗi lần đúng 1 vòng → 12 tin đỏ vô hại
(nhật ký bug 2026-12-26).
"""

import inspect

import pytest

from trader import run as RUN
from trader.exchange import ExchangeUnknown
from trader.reconcile import RED, SnapshotUnknown

BLIP = SnapshotUnknown("ảnh chụp sàn: ConnectionError")


def test_hai_vong_dau_chi_log_vong_thu_ba_bao_do():
    g = RUN.TransientReadGate()
    assert g.failed(1, "cong-khai", BLIP) is None
    assert g.failed(1, "cong-khai", BLIP) is None
    msg = g.failed(1, "cong-khai", BLIP)
    assert msg is not None and "cong-khai" in msg and "≥ 3 vòng" in msg


def test_noi_dung_do_co_dinh_de_deduper_gop():
    """Nội dung đổi mỗi vòng (vd chứa số vòng) = khoá mới trong AlertDeduper =
    1 tin đỏ MỖI phút khi sàn chết."""
    g = RUN.TransientReadGate()
    msgs = [g.failed(1, "cong-khai", BLIP) for _ in range(6)]
    assert msgs[:2] == [None, None]
    assert len(set(msgs[2:])) == 1


def test_vong_ok_dat_lai_dem():
    g = RUN.TransientReadGate()
    g.failed(1, "a", BLIP)
    g.failed(1, "a", BLIP)
    g.ok(1)
    assert g.failed(1, "a", BLIP) is None
    assert g.failed(1, "a", BLIP) is None


def test_loi_khac_bao_do_ngay_ke_ca_exchange_unknown_thuong():
    g = RUN.TransientReadGate()
    for e in (RuntimeError("x"), ExchangeUnknown("ReadTimeout")):
        msg = g.failed(1, "cong-khai", e)
        assert msg == f"ví cong-khai: vòng lỗi {type(e).__name__} (xem log trader)"


def test_loi_khac_cat_chuoi_doc_loi():
    g = RUN.TransientReadGate()
    g.failed(1, "a", BLIP)
    g.failed(1, "a", BLIP)
    g.failed(1, "a", RuntimeError("x"))
    assert g.failed(1, "a", BLIP) is None


def test_dem_rieng_tung_vi():
    g = RUN.TransientReadGate()
    g.failed(1, "a", BLIP)
    g.failed(1, "a", BLIP)
    assert g.failed(2, "b", BLIP) is None
    assert g.failed(1, "a", BLIP) is not None


def test_red_after_phai_duong():
    with pytest.raises(ValueError):
        RUN.TransientReadGate(red_after=0)


def test_nguong_bao_truoc_check_trader():
    """Sàn chết thật: tin đỏ của trader phải tới TRƯỚC dag_monitor (5 phút)."""
    from agent.monitor import TRADER_BEAT_MAX_AGE

    assert RUN.TRANSIENT_RED_AFTER * RUN.TICK_S < TRADER_BEAT_MAX_AGE.total_seconds()


def test_run_once_bat_buoc_gate():
    """Mặc định 'gate mới mỗi lần gọi' sẽ không bao giờ đếm tới 3 → lỗi kéo dài
    không bao giờ đỏ. Phải bắt buộc truyền gate sống qua các vòng."""
    p = inspect.signature(RUN.run_once).parameters["gate"]
    assert p.default is inspect.Parameter.empty and p.kind is p.KEYWORD_ONLY


def _simulate(pattern):
    """pattern: chuỗi 'o' (vòng ok) / 'x' (lỗi đọc ảnh chụp). Chạy gate + deduper
    giống main_async, trả các tin thực sự gửi Telegram."""
    sent: list[tuple[str, str]] = []
    alert = RUN.AlertDeduper(lambda lv, m: sent.append((lv, m)))
    g = RUN.TransientReadGate()
    for c in pattern:
        if c == "x":
            msg = g.failed(1, "cong-khai", BLIP)
            if msg is not None:
                alert(RED, msg)
        else:
            g.ok(1)
        alert.end_cycle()
    return sent


def test_chap_chon_le_te_nhu_17_26_12_khong_tin_nao():
    assert _simulate(("o" * 30 + "x") * 12 + "o" * 10) == []


def test_san_chet_10_phut_mot_tin_do_mot_tin_het_lap():
    sent = _simulate("o" * 5 + "x" * 10 + "o" * 10)
    assert [lv for lv, _ in sent] == [RED, RUN.GREEN]


def test_hai_vong_lien_tiep_van_im():
    assert _simulate("oxxoxxo") == []


def test_main_async_tao_gate_mot_lan_ngoai_vong_lap():
    """Gate tạo TRONG while = đếm lại mỗi vòng = lỗi kéo dài không bao giờ đỏ."""
    import ast

    tree = ast.parse(inspect.getsource(RUN.main_async))
    (loop,) = [n for n in ast.walk(tree) if isinstance(n, ast.While)]
    in_loop = ast.unparse(loop)
    assert "TransientReadGate(" not in in_loop
    assert "gate=gate" in in_loop
    assert "gate = TransientReadGate()" in ast.unparse(tree)
