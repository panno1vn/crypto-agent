"""
agent/preflight_env.py

Kiểm env mà code ĐANG MOUNT vào container cần, trước khi để DAG chạy. Sinh ra
từ sự cố 2026-10-27: merge nợ #18 vào main (thư mục bind-mount vào Airflow =
triển khai luôn) khi container còn tạo từ compose cũ, thiếu POSTGRES_PORT →
mọi DAG đỏ, kể cả dag_monitor nên không có cảnh báo nào.

Liệt kê HẾT lỗi một lần (không dừng ở lỗi đầu) rồi exit 1. Không in giá trị
env — chỉ thông báo lỗi của từng hàm kiểm, vốn chỉ nêu TÊN biến.

Chạy (sau `docker compose up -d airflow`, và sau mỗi lần merge vào main):
    docker exec crypto_airflow python -m agent.preflight_env
"""

from __future__ import annotations

import sys
from typing import Callable

from agent.ledger_publish import publish_config
from agent.monitor import alert_config
from rag.config import get_db_dsn

CHECKS: tuple[tuple[str, Callable[[], object]], ...] = (
    ("Postgres (rag.config.get_db_dsn)", get_db_dsn),
    ("Công bố hash ngày (agent.ledger_publish.publish_config)", publish_config),
    ("Kênh cảnh báo (agent.monitor.alert_config)", alert_config),
)


def run_checks() -> list[str]:
    errors = []
    for name, check in CHECKS:
        try:
            check()
        except (RuntimeError, ValueError) as e:
            errors.append(f"{name}: {e}")
    return errors


def main() -> int:
    errors = run_checks()
    for e in errors:
        print(f"LỖI  {e}")
    if errors:
        print(f"preflight_env: {len(errors)}/{len(CHECKS)} nhóm env sai")
        return 1
    print(f"preflight_env: OK ({len(CHECKS)} nhóm env)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
