"""
AlertDeduper (trader/run.py): chặn cảnh báo lặp mỗi vòng 60 s.

Không cần DB / mạng: lớp thuần, `send` là list ghi lại tin đã gửi.
"""

import ast
import inspect

import pytest

from trader import run as RUN
from trader.reconcile import RED, YELLOW

MSG = "ví cong-khai: vòng lỗi ConnectionError (xem log trader)"


def _dedup(clear=5):
    sent: list[tuple[str, str]] = []
    d = RUN.AlertDeduper(lambda lv, m: sent.append((lv, m)), clear_cycles=clear)
    return d, sent


def _cycles(d, n, *alerts):
    """n vòng, mỗi vòng phát các cảnh báo cho trước rồi end_cycle()."""
    for _ in range(n):
        for lv, m in alerts:
            d(lv, m)
        d.end_cycle()


def test_testnet_bao_tri_2_gio_chi_2_tin():
    d, sent = _dedup()
    _cycles(d, 120, (RED, MSG))  # 120 vòng lỗi liên tiếp
    assert sent == [(RED, MSG)]
    _cycles(d, 5)  # hết lỗi 5 vòng
    assert len(sent) == 2
    lv, m = sent[1]
    assert lv == RUN.GREEN and MSG in m and "đã chặn 119 lần" in m


def test_bien_4_vong_vang_chua_het_5_vong_moi_het():
    d, sent = _dedup()
    _cycles(d, 2, (RED, MSG))
    _cycles(d, 4)
    assert sent == [(RED, MSG)]  # 4 vòng vắng: còn coi là đang lỗi
    _cycles(d, 1, (RED, MSG))  # quay lại ở vòng thứ 5 → vẫn chặn
    assert sent == [(RED, MSG)]
    _cycles(d, 4)
    assert len(sent) == 1
    _cycles(d, 1)  # đủ 5 vòng vắng
    assert len(sent) == 2 and sent[1][0] == RUN.GREEN


def test_canh_bao_mot_lan_khong_sinh_tin_het_lap():
    d, sent = _dedup()
    one = (RED, "ví a: SOLUSDT (tín hiệu 7): đặt SL lỗi → đã đóng khẩn cấp")
    _cycles(d, 1, one)
    _cycles(d, 20)
    assert sent == [one]


def test_chap_chon_cach_vong_van_chan():
    d, sent = _dedup()
    for k in range(60):  # lỗi ở vòng chẵn, không lỗi ở vòng lẻ
        _cycles(d, 1, *([(RED, MSG)] if k % 2 == 0 else []))
    assert sent == [(RED, MSG)]


def test_noi_dung_doi_la_khoa_moi():
    d, sent = _dedup()
    other = MSG.replace("ConnectionError", "ReadTimeout")
    _cycles(d, 3, (RED, MSG))
    _cycles(d, 3, (RED, other))
    assert sent == [(RED, MSG), (RED, other)]


def test_cung_noi_dung_khac_muc_la_khoa_khac():
    d, sent = _dedup()
    _cycles(d, 2, (RED, MSG), (YELLOW, MSG))
    assert sent == [(RED, MSG), (YELLOW, MSG)]


def test_het_roi_tai_phat_thi_bao_lai():
    d, sent = _dedup()
    _cycles(d, 3, (RED, MSG))
    _cycles(d, 5)
    _cycles(d, 1, (RED, MSG))
    assert [lv for lv, _ in sent] == [RED, RUN.GREEN, RED]


def test_nhieu_canh_bao_trong_cung_vong_doc_lap():
    d, sent = _dedup()
    a, b = (RED, "ví a: lỗi"), (RED, "ví b: lỗi")
    _cycles(d, 3, a, b)
    _cycles(d, 3, a)  # b hết từ đây
    _cycles(d, 2, a)
    assert sent[:2] == [a, b]
    assert len(sent) == 3 and sent[2][0] == RUN.GREEN and "ví b" in sent[2][1]


def test_clear_cycles_phai_duong():
    with pytest.raises(ValueError):
        RUN.AlertDeduper(lambda *a: None, clear_cycles=0)


def test_mac_dinh_bang_nguong_nhip_check_trader():
    """5 vòng × TICK_S 60 s = TRADER_BEAT_MAX_AGE 5 phút (giữ hai ngưỡng khớp)."""
    from agent.monitor import TRADER_BEAT_MAX_AGE

    assert RUN.ALERT_CLEAR_CYCLES * RUN.TICK_S == TRADER_BEAT_MAX_AGE.total_seconds()


def test_main_async_boc_deduper_va_end_cycle_moi_vong():
    """main_async phải bọc make_alert bằng AlertDeduper và gọi end_cycle() ở
    THÂN vòng while (ngoài try): vòng lỗi ngoài ví cũng phải đếm, nếu không lỗi
    DB kéo dài sẽ không bao giờ 'hết'."""
    tree = ast.parse(inspect.getsource(RUN.main_async))
    src = ast.unparse(tree)
    assert "AlertDeduper(make_alert())" in src
    loops = [n for n in ast.walk(tree) if isinstance(n, ast.While)]
    assert len(loops) == 1
    direct = [
        s.value.func.attr
        for s in loops[0].body
        if isinstance(s, ast.Expr)
        and isinstance(s.value, ast.Call)
        and isinstance(s.value.func, ast.Attribute)
    ]
    assert "end_cycle" in direct
