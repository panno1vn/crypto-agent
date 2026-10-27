# dags/dag_advisory.py
"""
Advisory theo giờ (docs/MVP_DESIGN.md §3.1, Pan duyệt 2026-10-26).

    log_signals (không LLM) → explain_signals (LLM + guardrail)

- as_of = data_interval_end làm tròn xuống giờ: lịch "35 * * * *" chạy lúc
  HH:35 cho mốc HH:00 (chờ tin cuối giờ qua Telegram → sentiment → embed;
  phút 35 là đề xuất, chốt sau đợt chạy 48 giờ).
- Tín hiệu ghi signal_log TRƯỚC LLM; LLM lỗi → advisories ghi status
  "llm_error", sổ không thủng. Retry an toàn (agent/advisory_run.py).
- Env bắt buộc (thiếu → task đỏ): STRATEGY_VERSION (có trong
  agent/strategy_registry.py và khớp cấu hình đang nạp), LLM_PROVIDER,
  LLM_MODEL, OLLAMA_BASE_URL.

Import trong hàm: scheduler parse file này thường xuyên, không nạp torch/
SQLAlchemy mỗi lần parse.
"""

from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.python import PythonOperator

from agent.alerting import on_task_failure


def _strategy_version() -> str:
    import os

    version = os.environ.get("STRATEGY_VERSION", "").strip()
    if not version:
        raise RuntimeError("Thiếu env STRATEGY_VERSION (vd v1.0-dev trước 16/11)")
    return version


def _session_factory():
    # Container Airflow = SQLAlchemy 1.4 (pin của Airflow 2.8): KHÔNG có
    # async_sessionmaker (2.0) — dùng sessionmaker(class_=AsyncSession) như
    # dag_calculate_indicators. Lỗi thật lượt đầu 2026-10-26 12:51 UTC.
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker

    from rag.config import get_db_dsn

    engine = create_async_engine(
        get_db_dsn().replace("postgresql://", "postgresql+asyncpg://", 1)
    )
    return engine, sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def run_log_signals(data_interval_end=None, **_):
    import asyncio
    from pathlib import Path

    import agent
    from agent.advisory_run import hour_floor, log_signals
    from agent.ledger import code_version
    from agent.strategy_registry import verify_strategy

    version = _strategy_version()
    strategy_hash = verify_strategy(version)
    code = code_version(Path(agent.__file__).resolve().parent.parent)
    as_of = hour_floor(data_interval_end)

    async def _run():
        engine, factory = _session_factory()
        try:
            await log_signals(
                factory,
                as_of=as_of,
                strategy_version=version,
                strategy_hash=strategy_hash,
                code_version=code,
            )
        finally:
            await engine.dispose()

    asyncio.run(_run())


def run_explain_signals(data_interval_end=None, **_):
    import asyncio

    from agent.advisory_run import explain_signals, hour_floor
    from agent.llm_config import get_llm_client

    version = _strategy_version()
    client = get_llm_client()  # thiếu env LLM_* → raise
    as_of = hour_floor(data_interval_end)

    async def _run():
        engine, factory = _session_factory()
        try:
            n = await explain_signals(
                factory, client, as_of=as_of, strategy_version=version
            )
            print(f"Giải thích {n} tín hiệu cho mốc {as_of}")
        finally:
            await engine.dispose()

    asyncio.run(_run())


default_args = {
    # task đỏ hẳn → báo qua kênh cảnh báo, không cần DB (sự cố 2026-10-27)
    "on_failure_callback": on_task_failure,
    "owner": "pan",
    "depends_on_past": False,
    "email_on_failure": False,
    # OHLCV sync trễ / Chroma chưa sẵn: thử lại vài lần trước khi đỏ hẳn
    "retries": 3,
    "retry_delay": timedelta(minutes=5),
    "execution_timeout": timedelta(minutes=30),
}

with DAG(
    dag_id="dag_advisory",
    default_args=default_args,
    description="Tín hiệu 5 coin mỗi giờ → signal_log (append-only) → giải thích LLM",
    schedule_interval="35 * * * *",
    start_date=datetime(2026, 10, 26),
    catchup=False,
    max_active_runs=1,
    tags=["crypto", "advisory", "mvp"],
) as dag:
    # Cả 2 task nạp embedder + reranker (tin xác nhận / retriever) → pool 1 slot
    # chung với sentiment/embed (MVP_DESIGN §3.1, đo RAM ở đợt 48 giờ).
    log_task = PythonOperator(
        task_id="log_signals", python_callable=run_log_signals, pool="ml_models"
    )
    explain_task = PythonOperator(
        task_id="explain_signals", python_callable=run_explain_signals, pool="ml_models"
    )
    log_task >> explain_task
