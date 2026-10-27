# dags/dag_ledger_daily.py
"""
Hash ngày của sổ tín hiệu (agent/ledger_export.py, docs/MVP_DESIGN.md §3.5).

00:30 UTC: xuất mọi ngày còn thiếu tới HÔM QUA (UTC) thành LEDGER_DIR/
YYYY-MM-DD.json + hashes.txt, ghi ledger_days; rồi kiểm lại toàn chuỗi với DB
(verify_db). Ngày cuối đã xuất không khớp DB → task ĐỎ, không nối tiếp.
Sau cùng công bố (agent/ledger_publish.py, M3): LEDGER_PUBLISH=git → commit +
push LEDGER_DIR (clone repo ledger công khai) bằng deploy key; =none → chỉ ghi
file (chọn tường minh khi chưa có repo). Chỉ công bố SAU khi verify_db khớp.

Env bắt buộc: LEDGER_DIR, LEDGER_PUBLISH (+ LEDGER_SSH_KEY,
LEDGER_SSH_KNOWN_HOSTS khi =git). SQLAlchemy 1.4 trong container: sessionmaker(class_=
AsyncSession) (tests/unit/test_sqlalchemy14_guard.py).
"""

from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.python import PythonOperator

from agent.alerting import on_task_failure


def run_ledger_daily():
    import asyncio
    import os
    from datetime import timezone
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker

    from agent.ledger_export import export_through, verify_db
    from agent.ledger_publish import publish_config, publish_from_env
    from rag.config import get_db_dsn

    out = os.environ.get("LEDGER_DIR", "").strip()
    if not out:
        raise RuntimeError("Thiếu env LEDGER_DIR")
    publish_config()  # env công bố sai/thiếu → đỏ NGAY, trước khi ghi ledger_days
    yesterday = datetime.now(timezone.utc).date() - timedelta(days=1)

    async def _run():
        engine = create_async_engine(
            get_db_dsn().replace("postgresql://", "postgresql+asyncpg://", 1)
        )
        try:
            factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
            days = await export_through(factory, Path(out), until=yesterday)
            n = await verify_db(factory, Path(out))
            print(f"Xuất {len(days)} ngày mới {days}; chuỗi {n} ngày khớp DB")
        finally:
            await engine.dispose()

    asyncio.run(_run())
    print(f"Công bố: {publish_from_env()}")


default_args = {
    # task đỏ hẳn → báo qua kênh cảnh báo, không cần DB (sự cố 2026-10-27)
    "on_failure_callback": on_task_failure,
    "owner": "pan",
    "depends_on_past": False,
    "email_on_failure": False,
    "retries": 2,
    "retry_delay": timedelta(minutes=10),
    "execution_timeout": timedelta(minutes=20),
}

with DAG(
    dag_id="dag_ledger_daily",
    default_args=default_args,
    description="Hash ngày nối chuỗi của sổ tín hiệu → LEDGER_DIR + ledger_days",
    schedule_interval="30 0 * * *",
    start_date=datetime(2026, 10, 26),
    catchup=False,
    max_active_runs=1,
    tags=["crypto", "ledger", "mvp"],
) as dag:
    PythonOperator(task_id="export_and_verify", python_callable=run_ledger_daily)
