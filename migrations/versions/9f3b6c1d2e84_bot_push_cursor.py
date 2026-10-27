"""bot_push_cursor: mốc đẩy tin của bot Telegram

Revision ID: 9f3b6c1d2e84
Revises: 5c1e8a2d7f40
Create Date: 2026-10-26 23:30:00.000000

docs/MVP_DESIGN.md §3.6: bot đọc advisories mới mỗi 60 giây (id > mốc), đẩy
tín hiệu should_trade cho người đã /dongy + /theodoi. Mốc lưu trong DB để bot
khởi động lại không gửi lại lịch sử và không bỏ sót tin. Bảng thường (không
append-only): mốc phải tiến lên được.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "9f3b6c1d2e84"
down_revision: Union[str, Sequence[str], None] = "5c1e8a2d7f40"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "bot_push_cursor",
        sa.Column("name", sa.String(length=50), nullable=False),
        sa.Column("last_advisory_id", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("name"),
    )


def downgrade() -> None:
    op.drop_table("bot_push_cursor")
