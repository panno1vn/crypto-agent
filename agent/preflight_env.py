"""
agent/preflight_env.py

Kiểm env mà code ĐANG MOUNT vào container cần, trước khi để DAG chạy. Sinh ra
từ sự cố 2026-10-27: merge nợ #18 vào main (thư mục bind-mount vào Airflow =
triển khai luôn) khi container còn tạo từ compose cũ, thiếu POSTGRES_PORT →
mọi DAG đỏ, kể cả dag_monitor nên không có cảnh báo nào.

Cùng sáng đó lộ thêm: ./ledger (bind-mount) thuộc uid 1000 của host, Airflow
chạy uid 50000 → PermissionError khi ghi file hash ngày đầu tiên. Hôm trước
DAG vẫn "success" vì chưa có ngày nào cần xuất — nên kiểm quyền ghi ở đây.

Liệt kê HẾT lỗi một lần (không dừng ở lỗi đầu) rồi exit 1. Không in giá trị
env — chỉ thông báo lỗi của từng hàm kiểm, vốn chỉ nêu TÊN biến.

Chạy (sau `docker compose up -d airflow`, và sau mỗi lần merge vào main):
    docker exec crypto_airflow python -m agent.preflight_env
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Callable

from agent.alerting import alert_config, heartbeat_url
from agent.ledger_publish import publish_config
from agent.llm_config import get_llm_client
from rag.config import get_db_dsn

# = tên TelegramClient("crypto_session_dag_catchup") trong
# dags/dag_telegram_realtime.py (tên tương đối → file ở thư mục làm việc của
# task = AIRFLOW_HOME, nơi compose bind-mount file session).
# tests/unit/test_preflight_env.py kiểm hai chỗ còn khớp.
TELEGRAM_SESSION_FILE = "crypto_session_dag_catchup.session"


def telegram_session_file() -> Path:
    """
    Bind mount một FILE mà nguồn trên host không tồn tại → Docker tạo THƯ MỤC
    rỗng ở cả hai đầu, container vẫn chạy (kiểm 2026-11-20 trên Docker Desktop,
    kể cả long syntax `create_host_path: false`). Telethon gặp session không
    dùng được thì tạo session RỖNG rồi treo chờ OTP (bẫy đã biết, CLAUDE.md).
    """
    home = (os.environ.get("AIRFLOW_HOME") or "").strip()
    if not home:
        raise RuntimeError("Thiếu env AIRFLOW_HOME (chạy preflight TRONG container)")
    path = Path(home) / TELEGRAM_SESSION_FILE
    if not path.is_file():
        kind = "là THƯ MỤC" if path.is_dir() else "không tồn tại"
        raise RuntimeError(
            f"{path} {kind} — file session nguồn trên host thiếu khi tạo container"
        )
    if path.stat().st_size == 0:
        raise RuntimeError(f"{path} rỗng — session chưa đăng nhập")
    return path


def ledger_dir_writable() -> Path:
    raw = (os.environ.get("LEDGER_DIR") or "").strip()
    if not raw:
        raise RuntimeError("Thiếu env LEDGER_DIR")
    path = Path(raw)
    if not path.is_dir():
        raise RuntimeError(f"LEDGER_DIR={raw} không phải thư mục")
    if not os.access(path, os.W_OK | os.X_OK):
        raise RuntimeError(
            f"LEDGER_DIR={raw} không ghi được với uid {os.getuid()} "
            f"(chủ thư mục uid {path.stat().st_uid}) — xem docs/context/14 §2"
        )
    return path


CHECKS: tuple[tuple[str, Callable[[], object]], ...] = (
    ("Postgres (rag.config.get_db_dsn)", get_db_dsn),
    ("Công bố hash ngày (agent.ledger_publish.publish_config)", publish_config),
    ("Kênh cảnh báo (agent.alerting.alert_config)", alert_config),
    ("Thư mục hash ngày (LEDGER_DIR ghi được)", ledger_dir_writable),
    ("Heartbeat ngoài (agent.alerting.heartbeat_url)", heartbeat_url),
    # Chỉ dựng client, KHÔNG gọi mạng: bedrock → đủ AWS_REGION + tìm thấy
    # credential (IAM role trên EC2); ollama → đủ OLLAMA_BASE_URL. Trước
    # 2026-11-20 thiếu credential chỉ lộ ở lượt advisory đầu tiên (llm_error).
    ("LLM (agent.llm_config.get_llm_client)", get_llm_client),
    ("File session Telegram (AIRFLOW_HOME)", telegram_session_file),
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
