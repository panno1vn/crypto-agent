# dags/dag_evaluator.py
"""
Chấm kết quả tín hiệu đã ghi sổ (agent/evaluator.py, docs/MVP_DESIGN.md §3.4).

Mỗi giờ phút 50: mọi dòng signal_log đủ 72 giờ (+1 giờ biên sync OHLCV) mà
chưa có signal_outcomes của EVALUATOR_VERSION → chấm, ghi 1 lần. Tín hiệu
thiếu nến không chặn tín hiệu khác, nhưng task ĐỎ để lộ lỗ dữ liệu.

Import trong hàm (scheduler parse file thường xuyên).
"""

from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.python import PythonOperator

from agent.alerting import on_task_failure


def run_evaluate():
    import asyncio
    from datetime import timezone

    # SQLAlchemy 1.4 trong container: sessionmaker(class_=AsyncSession),
    # KHÔNG async_sessionmaker (tests/unit/test_sqlalchemy14_guard.py).
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker

    from agent.evaluator import evaluate_due
    from rag.config import get_db_dsn

    now = datetime.now(timezone.utc).replace(tzinfo=None)

    async def _run():
        engine = create_async_engine(
            get_db_dsn().replace("postgresql://", "postgresql+asyncpg://", 1)
        )
        try:
            factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
            n = await evaluate_due(factory, now)
            print(f"Chấm {n} tín hiệu (now={now})")
        finally:
            await engine.dispose()

    asyncio.run(_run())


default_args = {
    # task đỏ hẳn → báo qua kênh cảnh báo, không cần DB (sự cố 2026-10-27)
    "on_failure_callback": on_task_failure,
    "owner": "pan",
    "depends_on_past": False,
    "email_on_failure": False,
    "retries": 1,
    "retry_delay": timedelta(minutes=10),
    "execution_timeout": timedelta(minutes=20),
}

with DAG(
    dag_id="dag_evaluator",
    default_args=default_args,
    description="Chấm tín hiệu đủ 72 giờ → signal_outcomes (append-only)",
    schedule_interval="50 * * * *",
    start_date=datetime(2026, 10, 26),
    catchup=False,
    max_active_runs=1,
    tags=["crypto", "evaluator", "mvp"],
) as dag:
    PythonOperator(task_id="evaluate_due", python_callable=run_evaluate)
