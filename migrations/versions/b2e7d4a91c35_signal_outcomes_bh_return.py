"""signal_outcomes.bh_return_pct (evaluator e2: mua & giữ cùng khoảng từng lệnh)

Revision ID: b2e7d4a91c35
Revises: 9f3b6c1d2e84
Create Date: 2026-10-27 08:00:00.000000

Pan chốt 2026-10-27 (câu hỏi của cloud V1): /ketqua so với mua & giữ CÙNG khoảng
và CÙNG phí của từng lệnh thay vì TB lợi nhuận 72 h. Bảng append-only: ADD COLUMN
là DDL, không UPDATE dòng nào (trigger không chặn). Dòng e1 được miễn ràng buộc
(e1 không tính cột này).

CHỈ chạy được khi signal_outcomes còn rỗng: agent/ledger_export.row_dict xuất
MỌI cột, nên thêm cột khi đã có dòng thì file hash các ngày cũ xuất lại sẽ có
thêm "bh_return_pct": null → hash lệch → verify_db báo sổ bị sửa. Lúc viết chưa
có dòng nào (đến hạn chấm đầu tiên ~2026-10-29 13:00 UTC).
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b2e7d4a91c35"
down_revision: Union[str, Sequence[str], None] = "9f3b6c1d2e84"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    n = op.get_bind().execute(sa.text("SELECT count(*) FROM signal_outcomes")).scalar()
    if n:
        raise RuntimeError(
            f"signal_outcomes đã có {n} dòng — thêm cột sẽ đổi file hash các ngày "
            "đã công bố (ledger_export xuất mọi cột). Cần thiết kế lại (bảng mới / "
            "export theo version cột), không chạy migration này."
        )
    op.add_column(
        "signal_outcomes", sa.Column("bh_return_pct", sa.DECIMAL(10, 4), nullable=True)
    )
    op.create_check_constraint(
        "ck_signal_outcomes_bh",
        "signal_outcomes",
        "evaluator_version = 'e1' OR ((outcome = 'no_trade') = (bh_return_pct IS NULL))",
    )


def downgrade() -> None:
    op.drop_constraint("ck_signal_outcomes_bh", "signal_outcomes", type_="check")
    op.drop_column("signal_outcomes", "bh_return_pct")
