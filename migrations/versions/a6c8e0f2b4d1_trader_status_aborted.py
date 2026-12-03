"""trader testnet: thêm trạng thái 'aborted' vào ck_testnet_trades_status

Revision ID: a6c8e0f2b4d1
Revises: 9d3e5a7c1b20
Create Date: 2026-12-04 00:30:00.000000

'aborted' = quyết định vào lệnh nhưng entry không khớp sau cửa sổ thử lại
(trader/run.py): bỏ, không vào muộn với giá/SL cũ. Đổi giá trị CHECK nên phải
DROP + CREATE (Postgres không ALTER được nội dung CHECK).
"""

from typing import Sequence, Union

from alembic import op

revision: str = "a6c8e0f2b4d1"
down_revision: Union[str, Sequence[str], None] = "9d3e5a7c1b20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD = ("skipped", "opening", "open", "open_no_tp", "naked", "closed")
NEW = OLD + ("aborted",)
NAME = "ck_testnet_trades_status"


def _in(values) -> str:
    return ", ".join(f"'{v}'" for v in values)


def upgrade() -> None:
    op.drop_constraint(NAME, "testnet_trades", type_="check")
    op.create_check_constraint(NAME, "testnet_trades", f"status IN ({_in(NEW)})")


def downgrade() -> None:
    # Dòng 'aborted' đang có sẽ làm CREATE lỗi: đúng ý (không âm thầm xoá dữ liệu).
    op.drop_constraint(NAME, "testnet_trades", type_="check")
    op.create_check_constraint(NAME, "testnet_trades", f"status IN ({_in(OLD)})")
