"""
dags/dag_calculate_indicators.py

Ngày 13 — DAG tính indicators cho toàn bộ 5 coin x 4 timeframe.
"""

from datetime import datetime

from airflow import DAG
from airflow.operators.python import PythonOperator

from agent.alerting import on_task_failure


def run_pipeline():
    import asyncio

    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker

    from data_pipeline.logger import get_logger
    from rag.config import get_db_dsn
    from technical_analysis.indicator_pipeline import calculate_and_save_all

    logger = get_logger(__name__)

    # Nợ #18: thiếu POSTGRES_* → raise (không default 'postgres'/5432/crypto_agent)
    DB_DSN = get_db_dsn().replace("postgresql://", "postgresql+asyncpg://", 1)

    async def _run():
        engine = create_async_engine(DB_DSN)
        session_factory = sessionmaker(
            engine, class_=AsyncSession, expire_on_commit=False
        )
        try:
            await calculate_and_save_all(session_factory)
        finally:
            await engine.dispose()

    try:
        asyncio.run(_run())
    except Exception:
        logger.error("[DAG] dag_calculate_indicators thất bại.", exc_info=True)
        raise


with DAG(
    "dag_calculate_indicators",
    # task đỏ hẳn → báo qua kênh cảnh báo, không cần DB (sự cố 2026-10-27)
    default_args={"on_failure_callback": on_task_failure},
    schedule_interval=None,
    start_date=datetime(2024, 1, 1),
    catchup=False,
    tags=["technical_analysis"],
) as calc_dag:
    calc_task = PythonOperator(
        task_id="calc_and_save",
        python_callable=run_pipeline,
    )
