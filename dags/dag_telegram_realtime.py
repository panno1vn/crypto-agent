# dags/dag_telegram_realtime.py
from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.python import PythonOperator

from agent.alerting import on_task_failure


def run_telegram_sync():
    """
    Gọi scraper thật — trước đây chỉ print(), là nguyên nhân gốc của
    khoảng trống 47 ngày vừa lấp (xem docs/GHI_CHU_NGAY20.md).

    ⚠️ ĐỌC TRƯỚC KHI BẬT DAG NÀY:
    realtime_listener.py chạy nền riêng (nghe real-time qua Telethon)
    và DAG này KHÔNG được dùng chung 1 session Telethon — 2 client cùng
    lúc mở 1 file session SQLite dễ xung đột ("database is locked").
    Dùng tên session RIÊNG ("crypto_session_dag_catchup", khác
    "crypto_session" mà listener đang dùng).

    DAG này là LƯỚI AN TOÀN (catch-up), KHÔNG thay thế realtime_listener.py
    — nếu listener chết âm thầm (đúng sự cố 22/06→08/08, không ai biết
    suốt 47 ngày vì chạy tay, không có gì giám sát), DAG chạy mỗi 15
    phút sẽ tự bắt kịp phần bị bỏ lỡ thay vì im lặng mất dữ liệu.

    Danh sách kênh: data_pipeline/telegram/channels.py (D-2026-11-20d) —
    KHÔNG còn SELECT DISTINCT trên telegram_messages (server bắt đầu với DB
    rỗng → không đọc kênh nào). Watermark, mốc kênh mới, cảnh báo kênh lỗi:
    data_pipeline/telegram/channel_sync.py.

    Resume từ DB (MAX(id) mỗi kênh + mốc) — KHÔNG dùng checkpoint file
    (checkpoints/telegram/*.json), vì file đó dùng cho mục đích khác (đánh
    dấu đã quét NGƯỢC tới đâu ở lần backfill sâu ban đầu).
    """
    import asyncio
    import os

    from dotenv import load_dotenv
    from telethon import TelegramClient

    from agent.alerting import send_alert
    from data_pipeline.telegram.channel_sync import run_sync
    from data_pipeline.telegram.channels import active_usernames
    from rag.config import get_db_dsn

    load_dotenv()

    API_ID = int(os.environ["TELEGRAM_API_ID"])
    API_HASH = os.environ["TELEGRAM_API_HASH"]
    # Nợ #18: thiếu POSTGRES_* → raise (trước đây default localhost — trong
    # container là chính container airflow, không phải Postgres).
    DB_DSN = get_db_dsn()

    async def _sync():
        client = TelegramClient("crypto_session_dag_catchup", API_ID, API_HASH)
        async with client:
            await run_sync(client, DB_DSN, active_usernames(), alert=send_alert)

    print("Bắt đầu đồng bộ dữ liệu Telegram (catch-up)...")
    asyncio.run(_sync())
    print("Đồng bộ hoàn tất!")


default_args = {
    # task đỏ hẳn → báo qua kênh cảnh báo, không cần DB (sự cố 2026-10-27)
    "on_failure_callback": on_task_failure,
    "owner": "pan",
    "depends_on_past": False,
    "email_on_failure": False,
    "retries": 1,
    "retry_delay": timedelta(minutes=2),  # Nếu lỗi, đợi 2 phút chạy lại
}

with DAG(
    dag_id="telegram_realtime_sync",
    default_args=default_args,
    description="Đồng bộ tin nhắn Telegram mỗi 15 phút (lưới an toàn cho realtime_listener.py)",
    schedule_interval="*/15 * * * *",
    start_date=datetime(2024, 1, 1),
    catchup=False,
    # (2026-10-08) 2 run cùng lúc (trigger tay + scheduled) cùng mở file
    # session SQLite "crypto_session_dag_catchup" → "database is locked".
    max_active_runs=1,
    tags=["crypto", "telegram"],
) as dag:
    task_sync_telegram = PythonOperator(
        task_id="sync_messages",
        python_callable=run_telegram_sync,
    )

    task_sync_telegram
