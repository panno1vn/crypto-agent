"""trader/store.py, phần không cần DB: bảng ánh xạ trạng thái engine → DB.

Engine thêm trạng thái mới mà store không biết → record_open_result raise lúc
chạy thật. Test này bắt sớm hơn, và giữ mọi trạng thái store ghi nằm trong
CHECK ck_testnet_trades_status của DB.
"""

from datetime import datetime

from data_pipeline.models import TESTNET_EXIT_REASONS, TESTNET_TRADE_STATUSES
from trader import engine as E
from trader import store as S


def test_moi_trang_thai_engine_co_anh_xa_hop_le():
    engine_statuses = {E.OPEN, E.OPEN_NO_TP, E.EMERGENCY_CLOSED, E.NAKED}
    assert set(S._RESULT_STATUS) == engine_statuses
    for db_status, exit_reason in S._RESULT_STATUS.values():
        assert db_status in TESTNET_TRADE_STATUSES
        assert exit_reason is None or exit_reason in TESTNET_EXIT_REASONS
        # có lý do thoát ⇔ đã đóng (giống ck_testnet_trades_closed)
        assert (db_status == S.CLOSED) == (exit_reason is not None)


def test_trang_thai_song_va_hang_so_nam_trong_check_db():
    for st in (*S.LIVE_STATUSES, S.OPENING, S.SKIPPED, S.CLOSED):
        assert st in TESTNET_TRADE_STATUSES
    assert S.CLOSED not in S.LIVE_STATUSES and S.SKIPPED not in S.LIVE_STATUSES


def test_ts_ra_naive_utc_khong_theo_mui_gio_may():
    # 1764756000 = 2025-12-03 10:00:00 UTC; máy chạy +07 không được ra 17:00
    assert S.ts_to_naive_utc(1_764_756_000.0) == datetime(2025, 12, 3, 10, 0)
