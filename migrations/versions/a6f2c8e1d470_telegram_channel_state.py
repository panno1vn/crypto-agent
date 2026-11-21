"""telegram_channel_state: mốc + trạng thái từng kênh Telegram

Revision ID: a6f2c8e1d470
Revises: 3d8e5f1a7c92
Create Date: 2026-11-21 10:00:00.000000

D-2026-11-20d: danh sách kênh lấy từ data_pipeline/telegram/channels.py thay
cho SELECT DISTINCT trên telegram_messages. Kênh mới lưu id tin mới nhất làm
mốc; kênh lỗi chỉ cảnh báo khi đổi trạng thái. Bảng mới, code cũ không đọc →
áp trước khi deploy code (docs/context/14 §4b).
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a6f2c8e1d470"
down_revision: Union[str, Sequence[str], None] = "3d8e5f1a7c92"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "telegram_channel_state",
        sa.Column("channel_name", sa.String(length=100), nullable=False),
        sa.Column("baseline_msg_id", sa.BigInteger(), nullable=True),
        sa.Column("baseline_at", sa.DateTime(), nullable=True),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False),
        sa.Column("since", sa.DateTime(), nullable=False),
        sa.Column("checked_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("channel_name"),
    )


def downgrade() -> None:
    op.drop_table("telegram_channel_state")
