"""trader testnet (B9): testnet_wallets, testnet_trades, testnet_events (append-only),
testnet_balance_snapshots (append-only)

Revision ID: 9d3e5a7c1b20
Revises: f1b3c5d7e902
Create Date: 2026-12-03 17:10:00.000000

Cùng định nghĩa với data_pipeline/models.py §5 (DB test tạo bảng bằng
create_all nên model là bản dùng cho test; migration phải tự đứng được). Hàm
forbid_append_only_mutation() có từ 0b5d7e3f9a21.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "9d3e5a7c1b20"
down_revision: Union[str, Sequence[str], None] = "f1b3c5d7e902"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

STATUSES = ("skipped", "opening", "open", "open_no_tp", "naked", "closed")
EXIT_REASONS = ("tp", "sl", "het_han", "khan_cap_sl_loi", "dong_tay")
APPEND_ONLY = ("testnet_events", "testnet_balance_snapshots")


def _in(values) -> str:
    return ", ".join(f"'{v}'" for v in values)


def upgrade() -> None:
    op.create_table(
        "testnet_wallets",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=40), nullable=False),
        sa.Column("api_key_enc", sa.Text(), nullable=False),
        sa.Column("private_key_enc", sa.Text(), nullable=False),
        sa.Column("key_tail", sa.String(length=8), nullable=False),
        sa.Column("is_public", sa.Boolean(), nullable=False),
        sa.Column("autotrade", sa.Boolean(), nullable=False),
        sa.Column("disabled_reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    op.create_index(
        "uq_testnet_wallets_one_public",
        "testnet_wallets",
        ["is_public"],
        unique=True,
        postgresql_where=sa.text("is_public"),
    )
    op.create_table(
        "testnet_trades",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("wallet_id", sa.Integer(), nullable=False),
        sa.Column("signal_id", sa.BigInteger(), nullable=False),
        sa.Column("trader_version", sa.String(length=10), nullable=False),
        sa.Column("symbol", sa.String(length=20), nullable=False),
        sa.Column("decision", sa.String(length=8), nullable=False),
        sa.Column("skip_reason", sa.String(length=20), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("side", sa.String(length=4), nullable=True),
        sa.Column("qty", sa.DECIMAL(28, 12), nullable=True),
        sa.Column("sl_trigger", sa.DECIMAL(28, 12), nullable=True),
        sa.Column("tp_trigger", sa.DECIMAL(28, 12), nullable=True),
        sa.Column("entry_avg_price", sa.DECIMAL(28, 12), nullable=True),
        sa.Column("opened_at", sa.DateTime(), nullable=True),
        sa.Column("exit_reason", sa.String(length=20), nullable=True),
        sa.Column("exit_avg_price", sa.DECIMAL(28, 12), nullable=True),
        sa.Column("closed_at", sa.DateTime(), nullable=True),
        sa.Column("created_ts", sa.Float(precision=53), nullable=False),
        sa.Column("updated_ts", sa.Float(precision=53), nullable=False),
        sa.ForeignKeyConstraint(["wallet_id"], ["testnet_wallets.id"]),
        sa.ForeignKeyConstraint(["signal_id"], ["signal_log.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "wallet_id", "signal_id", name="uq_testnet_trades_wallet_signal"
        ),
        sa.CheckConstraint(
            "decision IN ('enter', 'skip')", name="ck_testnet_trades_decision"
        ),
        sa.CheckConstraint(
            f"status IN ({_in(STATUSES)})", name="ck_testnet_trades_status"
        ),
        sa.CheckConstraint(
            "(decision = 'skip' AND status = 'skipped' AND skip_reason IS NOT NULL)"
            " OR (decision = 'enter' AND status <> 'skipped' AND skip_reason IS NULL)",
            name="ck_testnet_trades_skip",
        ),
        sa.CheckConstraint(
            f"exit_reason IS NULL OR exit_reason IN ({_in(EXIT_REASONS)})",
            name="ck_testnet_trades_exit_reason",
        ),
        sa.CheckConstraint(
            "(status = 'closed') = (exit_reason IS NOT NULL AND closed_at IS NOT NULL)",
            name="ck_testnet_trades_closed",
        ),
    )
    op.create_table(
        "testnet_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("wallet_id", sa.Integer(), nullable=False),
        sa.Column("signal_id", sa.BigInteger(), nullable=True),
        sa.Column("trader_version", sa.String(length=10), nullable=False),
        sa.Column("kind", sa.String(length=40), nullable=False),
        sa.Column("ts", sa.Float(precision=53), nullable=False),
        sa.Column("data", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(["wallet_id"], ["testnet_wallets.id"]),
        sa.ForeignKeyConstraint(["signal_id"], ["signal_log.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "testnet_balance_snapshots",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("wallet_id", sa.Integer(), nullable=False),
        sa.Column("ts", sa.Float(precision=53), nullable=False),
        sa.Column("wallet_balance", sa.DECIMAL(28, 12), nullable=False),
        sa.Column("available_balance", sa.DECIMAL(28, 12), nullable=False),
        sa.Column("unrealized_pnl", sa.DECIMAL(28, 12), nullable=False),
        sa.ForeignKeyConstraint(["wallet_id"], ["testnet_wallets.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    for t in APPEND_ONLY:
        op.execute(
            f"CREATE TRIGGER {t}_no_update_delete BEFORE UPDATE OR DELETE ON {t} "
            "FOR EACH ROW EXECUTE FUNCTION forbid_append_only_mutation()"
        )
        op.execute(
            f"CREATE TRIGGER {t}_no_truncate BEFORE TRUNCATE ON {t} "
            "FOR EACH STATEMENT EXECUTE FUNCTION forbid_append_only_mutation()"
        )


def downgrade() -> None:
    op.drop_table("testnet_balance_snapshots")
    op.drop_table("testnet_events")
    op.drop_table("testnet_trades")
    op.drop_index("uq_testnet_wallets_one_public", table_name="testnet_wallets")
    op.drop_table("testnet_wallets")
