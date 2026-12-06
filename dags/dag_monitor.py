# dags/dag_monitor.py
"""
Giám sát (agent/monitor.py, docs/MVP_DESIGN.md §3.7) — mỗi 15 phút.

Check: nến 1h vừa đóng, Telegram nạp tin, tồn đọng sentiment, Chroma ↔
Postgres, signal_log đủ 5 coin, advisories (thiếu / tỉ lệ lỗi), evaluator quá
hạn, hash ngày, nhịp bot Telegram (bot chạy ngoài Airflow: chết / vòng lỗi
liên tục / gửi tin lỗi — tắt bot có chủ đích thì check này đỏ), nhịp trader
testnet B9 (chết / vòng lỗi liên tục; tắt trader có chủ đích cũng đỏ). Đối chiếu
Binance 48 giờ chỉ ở lượt phút 0-14 (mỗi giờ 1 lần,
~20 request). Check ĐỔI trạng thái → gửi cảnh báo (ALERT_CHANNEL); còn check
đỏ → task ĐỎ.

Mỗi lượt chạy hết (kể cả có check đỏ) ping HEARTBEAT_URL (heartbeat ngoài,
healthchecks.io): máy / Docker / Airflow chết → hết ping → dịch vụ ngoài báo.

Env bắt buộc: STRATEGY_VERSION, ALERT_CHANNEL ("telegram" | "log"), HEARTBEAT_URL.
"""

from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.python import PythonOperator

from agent.alerting import on_task_failure


def run_monitor():
    import asyncio
    import os
    from datetime import timezone

    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker

    from agent import monitor as m
    from agent.advisory_run import COINS
    from rag.config import get_db_dsn

    version = os.environ.get("STRATEGY_VERSION", "").strip()
    if not version:
        raise RuntimeError("Thiếu env STRATEGY_VERSION")
    if os.environ.get("ALERT_CHANNEL", "").strip() not in ("telegram", "log"):
        raise RuntimeError("ALERT_CHANNEL phải là 'telegram' hoặc 'log'")
    from agent.alerting import heartbeat_url, ping_heartbeat

    hb_url = heartbeat_url()  # thiếu / sai env → đỏ ngay, trước mọi việc
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    async def _run():
        engine = create_async_engine(
            get_db_dsn().replace("postgresql://", "postgresql+asyncpg://", 1)
        )
        try:
            factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
            async with factory() as s:
                results = [
                    await m.check_ohlcv(s, now, COINS),
                    await m.check_telegram(s, now),
                    await m.check_sentiment_backlog(s, now),
                    await m.check_signal_log(s, now, version, COINS),
                    await m.check_advisories(s, now),
                    await m.check_evaluator(s, now),
                    await m.check_ledger(s, now),
                    await m.check_bot(s, now),
                    await m.check_trader(s, now),
                ]
                pg = (
                    await s.execute(
                        text(
                            "SELECT count(*) FROM telegram_messages "
                            "WHERE message_text IS NOT NULL"
                        )
                    )
                ).scalar_one()
            from rag.vector_store import get_collection

            results.append(m.check_chroma(pg, get_collection(create=False).count()))
            if now.minute < 15:
                from binance import AsyncClient

                from data_pipeline.binance.ohlcv_pipeline import TIMEFRAMES
                from data_pipeline.binance.reconcile import scan, summarize

                since = m.reconcile_since(now)
                client = await AsyncClient.create()
                try:
                    res = await scan(engine, client, COINS, TIMEFRAMES, since=since)
                finally:
                    await client.close_connection()
                results.append(m.check_reconcile(summarize(res), since))
            async with factory() as s:
                changed = await m.save_and_diff(s, results, now)
        finally:
            await engine.dispose()
        print(m.summarize(results))
        if changed:
            m.send_alert(m.format_alert(changed))
        # Heartbeat ngoài = "monitor còn chạy", ping cả khi có check đỏ (đã báo
        # ở trên). DB chết / lỗi trước dòng này → không ping → dịch vụ ngoài báo
        # sau period + grace (healthchecks.io: 15 + 10 phút).
        ping_heartbeat(hb_url)
        red = [r for r in results if not r.ok]
        if red:
            # AlreadyAlerted: cảnh báo đã gửi khi trạng thái đổi (ở trên);
            # on_task_failure bỏ qua để không lặp lại mỗi 15 phút.
            from agent.alerting import AlreadyAlerted

            raise AlreadyAlerted("; ".join(f"{r.name}: {r.detail}" for r in red))

    asyncio.run(_run())


default_args = {
    # task đỏ hẳn → báo qua kênh cảnh báo, không cần DB (sự cố 2026-10-27)
    "on_failure_callback": on_task_failure,
    "owner": "pan",
    "depends_on_past": False,
    "email_on_failure": False,
    "retries": 0,  # chạy lại sau 15 phút; retry chỉ làm nhân đôi cảnh báo
    "execution_timeout": timedelta(minutes=10),
}

with DAG(
    dag_id="dag_monitor",
    default_args=default_args,
    description="Giám sát độ tươi / toàn vẹn, cảnh báo khi đổi trạng thái",
    schedule_interval="*/15 * * * *",
    start_date=datetime(2026, 10, 26),
    catchup=False,
    max_active_runs=1,
    tags=["crypto", "monitor", "mvp"],
) as dag:
    PythonOperator(task_id="run_checks", python_callable=run_monitor)
