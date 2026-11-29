"""
tests/unit/test_monitor_reconcile_since.py

agent.monitor.reconcile_since — mốc đầu cửa sổ đối chiếu Binance của
dag_monitor. Bug 22–29/11: lượt 00:00 UTC (00:00:0x) dùng now − 48h → cửa sổ 1d
rỗng (nến 2 ngày trước bị loại vì lệch vài giây; nến hôm qua chưa kịp ghi vì
binance_ohlcv_hourly_sync chạy cùng :00) → reconcile.scan raise → DAG đỏ mỗi đêm.

Tính chất kiểm: ở MỌI giờ, phút 0–14 (cửa sổ chạy đối chiếu), mỗi khung có ít
nhất 1 nến trong cửa sổ đã đóng TRƯỚC lượt sync của giờ hiện tại (đóng ≤ đầu
giờ − 1h → lượt sync giờ trước đã ghi), tức không phụ thuộc thứ tự 2 DAG cùng :00.
"""

from datetime import datetime, timedelta

import pytest

from agent.monitor import RECONCILE_WINDOW, reconcile_since
from data_pipeline.models import TIMEFRAME_DURATION

EPOCH = datetime(1970, 1, 1)
DAY = datetime(2026, 11, 29)


def _co_nen_da_ghi(since: datetime, now: datetime, dur: timedelta) -> bool:
    """Nến đầu tiên có open_time >= since (nến Binance canh theo epoch UTC) đã
    đóng trước lượt sync của giờ hiện tại?"""
    first_open = EPOCH + -(-(since - EPOCH) // dur) * dur  # làm tròn LÊN
    sync_gio_nay = now.replace(minute=0, second=0, microsecond=0)
    return first_open + dur <= sync_gio_nay - timedelta(hours=1)


def _moc_chay():
    """Mọi giờ trong ngày × 2 đầu khoảng phút 0–14 (00:00:02.5 như log thật)."""
    for h in range(24):
        base = DAY + timedelta(hours=h)
        yield base + timedelta(seconds=2, microseconds=518346)
        yield base + timedelta(minutes=14, seconds=59, microseconds=999999)


@pytest.mark.parametrize("tf", list(TIMEFRAME_DURATION))
def test_cua_so_luon_co_nen_da_ghi_moi_khung(tf):
    dur = TIMEFRAME_DURATION[tf]
    hong = [
        now for now in _moc_chay() if not _co_nen_da_ghi(reconcile_since(now), now, dur)
    ]
    assert hong == []


def test_cong_thuc_cu_hong_luc_0h_khung_1d():
    """Đột biến: công thức cũ (không làm tròn) PHẢI vi phạm tính chất ở lượt
    00:00:02 — chứng minh test trên bắt được đúng bug đã thấy trên server."""
    now = DAY + timedelta(seconds=2, microseconds=518346)
    cu = now - RECONCILE_WINDOW
    assert not _co_nen_da_ghi(cu, now, TIMEFRAME_DURATION["1d"])
    assert _co_nen_da_ghi(reconcile_since(now), now, TIMEFRAME_DURATION["1d"])


def test_cua_so_khong_ngan_hon_48h_va_canh_dau_gio():
    for now in _moc_chay():
        since = reconcile_since(now)
        assert now - since >= RECONCILE_WINDOW
        assert now - since < RECONCILE_WINDOW + timedelta(hours=1)
        assert (since.minute, since.second, since.microsecond) == (0, 0, 0)


def test_tu_choi_datetime_co_mui_gio():
    from datetime import timezone

    with pytest.raises(ValueError):
        reconcile_since(datetime(2026, 11, 29, tzinfo=timezone.utc))
