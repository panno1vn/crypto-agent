"""bot_feedback + bot_command_log: góp ý /gopy và đếm lượt dùng lệnh

Revision ID: f1b3c5d7e902
Revises: a6f2c8e1d470
Create Date: 2026-11-21 16:00:00.000000

Cơ chế người dùng trước khi tuyển qua X (Pan chọn A+B+D 2026-11-21):
B — bot_feedback lưu góp ý, vòng đẩy tin chuyển sang bot cảnh báo;
D — bot_command_log: tên lệnh + thời điểm + HMAC của user id (đếm người hoạt
động mà không lưu id; không nội dung).
Bảng mới, code cũ không đọc → áp trước khi deploy code (docs/context/14 §4b);
quyền của bot_rw cấp ở agent.db_roles.MATRIX (service migrate chạy ngay sau).
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f1b3c5d7e902"
down_revision: Union[str, Sequence[str], None] = "a6f2c8e1d470"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "bot_feedback",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("telegram_user_id", sa.BigInteger(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("forwarded_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["telegram_user_id"],
            ["bot_users.telegram_user_id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_bot_feedback_telegram_user_id"),
        "bot_feedback",
        ["telegram_user_id"],
        unique=False,
    )
    op.create_table(
        "bot_command_log",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("command", sa.String(length=20), nullable=False),
        sa.Column("user_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_bot_command_log_user_hash"),
        "bot_command_log",
        ["user_hash"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_bot_command_log_user_hash"), table_name="bot_command_log")
    op.drop_table("bot_command_log")
    op.drop_index(op.f("ix_bot_feedback_telegram_user_id"), table_name="bot_feedback")
    op.drop_table("bot_feedback")
