"""
agent/ledger_export.COLUMNS: cột xuất của sổ công khai ĐÓNG BĂNG theo FORMAT.

Ngày đã công bố được xuất lại để kiểm (verify_db) → tập cột xuất không được đi
theo model. Model đổi cột thì test này đỏ, buộc chọn tường minh:
- thêm cột: ghi vào NOT_EXPORTED (không vào sổ FORMAT 1) kèm lý do;
- xóa / đổi tên cột đang xuất: KHÔNG được (ngày cũ không xuất lại được nữa).
"""

from agent.ledger_export import COLUMNS, NOT_EXPORTED, TABLES


def test_moi_bang_trong_so_co_danh_sach_cot():
    assert {name for name, _, _ in TABLES} == set(COLUMNS)
    assert set(NOT_EXPORTED) <= set(COLUMNS)


def test_cot_model_bang_cot_xuat_cong_cot_mien():
    for name, model, ts in TABLES:
        model_cols = {c.name for c in model.__table__.columns}
        exported = set(COLUMNS[name])
        skipped = set(NOT_EXPORTED.get(name, {}))
        assert len(exported) == len(COLUMNS[name]), f"{name}: cột xuất trùng"
        assert exported <= model_cols, (
            f"{name}: model mất cột đang xuất {exported - model_cols} — ngày đã "
            "công bố sẽ không xuất lại được"
        )
        assert not exported & skipped, f"{name}: cột vừa xuất vừa miễn"
        assert model_cols == exported | skipped, (
            f"{name}: cột mới {model_cols - exported - skipped} chưa quyết — ghi "
            "vào NOT_EXPORTED (không vào sổ FORMAT 1), KHÔNG thêm vào COLUMNS"
        )
        assert ts in exported and "id" in exported
