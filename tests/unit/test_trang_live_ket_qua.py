"""
tests/unit/test_trang_live_ket_qua.py — mục "Kết quả lệnh đã đóng" của trang live (site/app.js).

status.json dựng bằng CHÍNH trader.publish.build_status + status_bytes (helper
_row/_build của test_trader_publish), không viết tay JSON: publisher đổi tên
trường thì test này đỏ. Trang chạy trong Chrome headless thật (chrome_trang).

Điều phải giữ:
  - Lãi/lỗ theo giá: (ra − vào) × qty, đổi dấu với short; % trên giá vào.
  - Lệnh đóng thiếu giá ra (sàn không trả giá khớp) KHÔNG tính như 0: đếm riêng, hiện "thiếu giá".
  - Lệnh đang mở / bỏ qua không vào tổng.
  - Không có lệnh đóng → "—", không hiện "+0.00".
"""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D

from tests.unit import test_trader_publish as tp
from tests.unit.chrome_trang import dump_dom, texts
from trader import publish as P


def _closed(sid, reason, hours, **kw):
    return replace(
        tp._row(sid, "closed", exit_reason=reason),
        closed_at=tp.AS_OF + timedelta(hours=hours),
        **kw
    )


def status_mau(rows=None) -> bytes:
    """Mẫu: 1 short thua, 1 long thắng, 1 đóng khẩn cấp thiếu giá ra, 1 đang mở, 1 bỏ qua."""
    if rows is None:
        rows = [
            _closed(1, "sl", 1),  # short 100 → 102, qty 5
            _closed(2, "tp", 2, direction="long", side="BUY", exit_avg_price=D("103")),
            _closed(3, "khan_cap_sl_loi", 3, exit_avg_price=None),
            tp._row(4, "open"),
            tp._row(5, "skipped", decision="skip", skip_reason="khong_du_von"),
        ]
    st = tp._build(rows, {}, pushed=[r.signal_id for r in rows])
    return P.status_bytes(st)


def _page(status: bytes) -> str:
    return dump_dom("/index.html", {"/status.json": status})


def _rows(chunks: list[str], ncols: int) -> list[list[str]]:
    body = chunks[ncols:]  # bỏ hàng tiêu đề
    assert len(body) % ncols == 0, chunks
    return [body[i : i + ncols] for i in range(0, len(body), ncols)]


def test_ket_qua_lenh_dong_tinh_dung_va_dem_rieng_lenh_thieu_gia():
    dom = _page(status_mau())

    assert texts(dom, "res-tiles") == [
        "Lệnh đã đóng", "2", "1 lệnh đóng thiếu giá → không tính",
        "Thắng / thua", "1 / 1", "tỉ lệ thắng 50 %",
        "Tổng lãi/lỗ theo giá", "+5.00 USDT", "chưa trừ phí và funding",
        "Trung bình mỗi lệnh", "+0.50 %", "trên giá vào, chưa nhân đòn bẩy",
    ]  # fmt: skip

    rows = _rows(texts(dom, "res-table"), 8)
    # Mới đóng trước. closed_at 10:00/11:00/12:00 UTC = 17:00/18:00/19:00 VN.
    assert rows == [
        ["03/12 19:00", "SOLUSDT", "short", "5", "100 → —", "đóng khẩn cấp (SL lỗi)", "thiếu giá", "—"],
        ["03/12 18:00", "SOLUSDT", "long", "5", "100 → 103", "chốt lời (TP)", "+15.00", "+3.00 %"],
        ["03/12 17:00", "SOLUSDT", "short", "5", "100 → 102", "cắt lỗ (SL)", "−10.00", "−2.00 %"],
    ]  # fmt: skip
    assert texts(dom, "res-note") == ["(tín hiệu từ 03/12 tới nay, trước phí, tiền ảo)"]

    # Cột "hành động" của bảng tín hiệu cũng mang kết quả.
    tl = " | ".join(texts(dom, "timeline"))
    assert "đã đóng: cắt lỗ (SL) · −10.00 USDT" in tl
    assert "đã đóng: chốt lời (TP) · +15.00 USDT" in tl
    assert "đã đóng: đóng khẩn cấp (SL lỗi) · thiếu giá ra" in tl
    assert texts(dom, "err") == []


def test_chua_co_lenh_dong_thi_khong_hien_so_0():
    dom = _page(status_mau([tp._row(4, "open")]))
    assert texts(dom, "res-tiles") == [
        "Lệnh đã đóng", "0", "1 lệnh đang mở chưa tính",
        "Thắng / thua", "0 / 0", "chưa có lệnh đóng",
        "Tổng lãi/lỗ theo giá", "—", "chưa trừ phí và funding",
        "Trung bình mỗi lệnh", "—", "trên giá vào, chưa nhân đòn bẩy",
    ]  # fmt: skip
    assert texts(dom, "res-table") == ["Chưa có lệnh nào đóng trong khoảng này."]
