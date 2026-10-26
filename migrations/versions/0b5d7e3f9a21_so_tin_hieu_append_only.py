"""sổ tín hiệu append-only: signal_log, advisories, signal_outcomes, signal_corrections, bot_users

Revision ID: 0b5d7e3f9a21
Revises: e7c2a9d41f05
Create Date: 2026-10-26 20:00:00.000000

MVP tuần 6 (docs/MVP_DESIGN.md §3.2, Pan duyệt 2026-10-26). 4 bảng sổ là
APPEND-ONLY: trigger chặn UPDATE/DELETE (mỗi dòng) và TRUNCATE. Sai thì thêm
dòng signal_corrections, không sửa dòng gốc.

SQL trigger CHÉP từ data_pipeline/models.py (APPEND_ONLY_FUNCTION_SQL) tại
thời điểm viết — migration phải tự đứng được khi models.py đổi về sau.
Model gắn cùng SQL qua sự kiện "after_create" để DB test (create_all) cũng có
trigger.

Downgrade XÓA bảng sổ cùng dữ liệu. Chỉ dùng khi chưa bật ghi sổ thật; sau
khi có dữ liệu thật, đừng downgrade — tạo migration mới.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0b5d7e3f9a21"
down_revision: Union[str, Sequence[str], None] = "e7c2a9d41f05"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

APPEND_ONLY_FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION forbid_append_only_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION USING
        ERRCODE = 'insufficient_privilege',
        MESSAGE = 'bang ' || TG_TABLE_NAME || ' la append-only, cam ' || TG_OP;
END;
$$
"""
APPEND_ONLY_TABLES = (
    "signal_log",
    "advisories",
    "signal_outcomes",
    "signal_corrections",
)


def _f64(name: str, nullable: bool) -> sa.Column:
    return sa.Column(name, sa.Float(precision=53), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "signal_log",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("as_of", sa.DateTime(), nullable=False),
        sa.Column("coin", sa.String(length=20), nullable=False),
        sa.Column("strategy_version", sa.String(length=20), nullable=False),
        sa.Column("strategy_hash", sa.String(length=64), nullable=False),
        sa.Column("code_version", sa.String(length=40), nullable=False),
        sa.Column("direction", sa.String(length=8), nullable=False),
        sa.Column("confidence", sa.DECIMAL(6, 4), nullable=False),
        sa.Column("should_trade", sa.Boolean(), nullable=False),
        sa.Column("technical_score", sa.DECIMAL(6, 4), nullable=False),
        sa.Column("sentiment_score", sa.DECIMAL(6, 4), nullable=True),
        sa.Column("news_score", sa.DECIMAL(6, 4), nullable=True),
        sa.Column("sentiment_available", sa.Boolean(), nullable=False),
        sa.Column("news_status", sa.String(length=12), nullable=False),
        sa.Column("entry_price", sa.DECIMAL(20, 8), nullable=True),
        sa.Column("stop_loss", sa.DECIMAL(20, 8), nullable=True),
        sa.Column("take_profit", sa.DECIMAL(20, 8), nullable=True),
        sa.Column("rr_ratio", sa.DECIMAL(6, 3), nullable=True),
        sa.Column("risk_level", sa.String(length=8), nullable=True),
        sa.Column("inputs", postgresql.JSONB(), nullable=False),
        _f64("created_ts", nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "coin", "as_of", "strategy_version", name="uq_signal_log_coin_asof_version"
        ),
        sa.CheckConstraint(
            "direction IN ('long', 'short', 'neutral')", name="ck_signal_log_direction"
        ),
        sa.CheckConstraint(
            "news_status IN ('confirmed', 'conflicted', 'neutral', 'no_data')",
            name="ck_signal_log_news_status",
        ),
        sa.CheckConstraint(
            "(should_trade AND entry_price IS NOT NULL AND stop_loss IS NOT NULL "
            "AND take_profit IS NOT NULL AND rr_ratio IS NOT NULL "
            "AND risk_level IS NOT NULL) OR (NOT should_trade AND entry_price IS NULL "
            "AND stop_loss IS NULL AND take_profit IS NULL AND rr_ratio IS NULL "
            "AND risk_level IS NULL)",
            name="ck_signal_log_trade_fields",
        ),
        sa.CheckConstraint(
            "NOT should_trade OR direction <> 'neutral'",
            name="ck_signal_log_neutral_no_trade",
        ),
    )
    op.create_table(
        "advisories",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("signal_id", sa.BigInteger(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("explanation_status", sa.String(length=20), nullable=False),
        sa.Column("model", sa.String(length=100), nullable=False),
        sa.Column("prompt_sha256", sa.String(length=64), nullable=False),
        sa.Column("news_ids", postgresql.ARRAY(sa.String(length=150)), nullable=False),
        _f64("llm_latency_s", nullable=True),
        _f64("created_ts", nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["signal_id"], ["signal_log.id"]),
        sa.UniqueConstraint("signal_id"),
        sa.CheckConstraint(
            "explanation_status IN ('ok', 'llm_error', 'guardrail_blocked')",
            name="ck_advisories_status",
        ),
    )
    op.create_table(
        "signal_outcomes",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("signal_id", sa.BigInteger(), nullable=False),
        sa.Column("evaluator_version", sa.String(length=20), nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("exit_time", sa.DateTime(), nullable=True),
        sa.Column("exit_price", sa.DECIMAL(20, 8), nullable=True),
        sa.Column("return_pct", sa.DECIMAL(10, 4), nullable=True),
        sa.Column("bars_to_exit", sa.Integer(), nullable=True),
        sa.Column("fwd_return_4h", sa.DECIMAL(10, 4), nullable=False),
        sa.Column("fwd_return_24h", sa.DECIMAL(10, 4), nullable=False),
        sa.Column("fwd_return_72h", sa.DECIMAL(10, 4), nullable=False),
        _f64("evaluated_ts", nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["signal_id"], ["signal_log.id"]),
        sa.UniqueConstraint(
            "signal_id", "evaluator_version", name="uq_signal_outcomes_signal_version"
        ),
        sa.CheckConstraint(
            "outcome IN ('tp', 'sl', 'ambiguous_sl', 'expired', 'no_trade')",
            name="ck_signal_outcomes_outcome",
        ),
        sa.CheckConstraint(
            "(outcome = 'no_trade' AND exit_time IS NULL AND exit_price IS NULL "
            "AND return_pct IS NULL AND bars_to_exit IS NULL) OR (outcome <> "
            "'no_trade' AND exit_time IS NOT NULL AND exit_price IS NOT NULL "
            "AND return_pct IS NOT NULL AND bars_to_exit IS NOT NULL)",
            name="ck_signal_outcomes_trade_fields",
        ),
    )
    op.create_table(
        "signal_corrections",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("signal_id", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        _f64("created_ts", nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["signal_id"], ["signal_log.id"]),
    )
    op.create_table(
        "bot_users",
        sa.Column(
            "telegram_user_id", sa.BigInteger(), autoincrement=False, nullable=False
        ),
        sa.Column("consent_at", sa.DateTime(), nullable=True),
        sa.Column("consent_text_sha256", sa.String(length=64), nullable=True),
        sa.Column("subscribed", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("telegram_user_id"),
    )
    op.execute(APPEND_ONLY_FUNCTION_SQL)
    for t in APPEND_ONLY_TABLES:
        op.execute(
            f"CREATE TRIGGER {t}_no_update_delete BEFORE UPDATE OR DELETE ON {t} "
            "FOR EACH ROW EXECUTE FUNCTION forbid_append_only_mutation()"
        )
        op.execute(
            f"CREATE TRIGGER {t}_no_truncate BEFORE TRUNCATE ON {t} "
            "FOR EACH STATEMENT EXECUTE FUNCTION forbid_append_only_mutation()"
        )


def downgrade() -> None:
    op.drop_table("bot_users")
    op.drop_table("signal_corrections")
    op.drop_table("signal_outcomes")
    op.drop_table("advisories")
    op.drop_table("signal_log")
    op.execute("DROP FUNCTION IF EXISTS forbid_append_only_mutation()")
