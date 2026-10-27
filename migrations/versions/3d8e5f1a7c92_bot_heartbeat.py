"""bot_heartbeat: nhịp sống của bot Telegram cho dag_monitor

Revision ID: 3d8e5f1a7c92
Revises: b2e7d4a91c35
Create Date: 2026-10-27 16:10:00.000000

Bot chạy ngoài Airflow (docker-compose.bot.yml) nên on_failure_callback không
phủ: bot chết hay gửi tin lỗi thì không ai biết. Vòng đẩy tin ghi một dòng mỗi
60 s; dag_monitor (check "bot") đọc và cảnh báo khi đổi trạng thái. Bảng mới,
code cũ không đọc → áp trước khi deploy code (docs/context/14 §4b).
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "3d8e5f1a7c92"
down_revision: Union[str, Sequence[str], None] = "b2e7d4a91c35"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "bot_heartbeat",
        sa.Column("name", sa.String(length=50), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("beat_at", sa.DateTime(), nullable=False),
        sa.Column("last_ok_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.String(length=100), nullable=True),
        sa.Column("failed_sends", sa.BigInteger(), nullable=False),
        sa.Column("last_failed_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("name"),
    )


def downgrade() -> None:
    op.drop_table("bot_heartbeat")
