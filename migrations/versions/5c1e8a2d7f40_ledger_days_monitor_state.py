"""ledger_days (append-only, hash ngày) + monitor_state (trạng thái giám sát)

Revision ID: 5c1e8a2d7f40
Revises: 0b5d7e3f9a21
Create Date: 2026-10-26 21:00:00.000000

docs/MVP_DESIGN.md §3.5 (hash ngày nối chuỗi) và §3.7 (giám sát, chỉ cảnh báo
khi đổi trạng thái). Hàm forbid_append_only_mutation() có từ 0b5d7e3f9a21.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "5c1e8a2d7f40"
down_revision: Union[str, Sequence[str], None] = "0b5d7e3f9a21"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ledger_days",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("day_hash", sa.String(length=64), nullable=False),
        sa.Column("prev_hash", sa.String(length=64), nullable=False),
        sa.Column("n_signal_log", sa.Integer(), nullable=False),
        sa.Column("n_advisories", sa.Integer(), nullable=False),
        sa.Column("n_signal_outcomes", sa.Integer(), nullable=False),
        sa.Column("n_signal_corrections", sa.Integer(), nullable=False),
        sa.Column("created_ts", sa.Float(precision=53), nullable=False),
        sa.PrimaryKeyConstraint("day"),
        sa.UniqueConstraint("day_hash"),
    )
    op.execute(
        "CREATE TRIGGER ledger_days_no_update_delete BEFORE UPDATE OR DELETE ON "
        "ledger_days FOR EACH ROW EXECUTE FUNCTION forbid_append_only_mutation()"
    )
    op.execute(
        "CREATE TRIGGER ledger_days_no_truncate BEFORE TRUNCATE ON ledger_days "
        "FOR EACH STATEMENT EXECUTE FUNCTION forbid_append_only_mutation()"
    )
    op.create_table(
        "monitor_state",
        sa.Column("check_name", sa.String(length=50), nullable=False),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False),
        sa.Column("since", sa.DateTime(), nullable=False),
        sa.Column("checked_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("check_name"),
    )


def downgrade() -> None:
    op.drop_table("monitor_state")
    op.drop_table("ledger_days")
