"""
scripts/manual/run_no17_sentiment_lag.py

Nợ #17 — sentiment có DỰ BÁO được giá không? N20 chỉ đo cùng kỳ (sentiment
[t, t+4h) ↔ lợi nhuận [t, t+4h)): corr 0.0197, p=0.82 (BTC, 10-25). Ở đây đo
thêm lợi nhuận khung SAU khi sentiment đã đủ: lag 1 (4 giờ tới), lag 6 (24 giờ
tới khung [t+24h, t+28h)). 5 coin × 3 lag = 15 phép kiểm định → ngưỡng
Bonferroni 0,05/15.

Mục đích: tách "sentiment không mang thông tin về giá" khỏi "model sentiment
yếu" (PhoBERT F1 0.64) — nếu cả cùng kỳ lẫn dự báo đều ≈ 0 trên 5 coin, tín
hiệu thị trường yếu là giải thích hợp lý hơn; nếu cùng kỳ có mà dự báo không
có, sentiment chỉ PHẢN ÁNH giá (đi sau giá).

    MLFLOW_TRACKING_URI=http://localhost:5000 PYTHONPATH=. .venv/bin/python scripts/manual/run_no17_sentiment_lag.py
"""

from __future__ import annotations

import asyncio
import os

from dotenv import load_dotenv

load_dotenv()

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from nlp.signal_validation import validate_sentiment_signal  # noqa: E402
from rag.config import get_db_dsn  # noqa: E402

COINS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"]
LAGS = [0, 1, 6]
WINDOW_HOURS = 4
LOOKBACK_DAYS = 200  # phủ toàn bộ dữ liệu sentiment hiện có
EXPERIMENT = "Crypto_Agent_Signal_Validation_No17"
ALPHA = 0.05
BONFERRONI = ALPHA / (len(COINS) * len(LAGS))


async def collect() -> list:
    engine = create_async_engine(
        get_db_dsn().replace("postgresql://", "postgresql+asyncpg://", 1)
    )
    out = []
    try:
        async with async_sessionmaker(engine)() as s:
            for coin in COINS:
                for lag in LAGS:
                    out.append(
                        await validate_sentiment_signal(
                            s,
                            coin=coin,
                            lookback_days=LOOKBACK_DAYS,
                            window_hours=WINDOW_HOURS,
                            lag_buckets=lag,
                        )
                    )
    finally:
        await engine.dispose()
    return out


def main() -> None:
    import mlflow

    uri = os.environ.get("MLFLOW_TRACKING_URI")
    if not uri:
        raise RuntimeError("Thiếu env MLFLOW_TRACKING_URI")
    mlflow.set_tracking_uri(uri)
    if mlflow.get_experiment_by_name("Crypto_Agent_Backtesting") is None:
        raise RuntimeError(
            "MLflow store rỗng — chạy scripts/manual/preflight_mlflow.py"
        )
    mlflow.set_experiment(EXPERIMENT)

    reports = asyncio.run(collect())
    print(
        f"{'coin':8s} lag   n   pearson  p        spearman p        cùng dấu  n_dấu p"
    )
    for r in reports:
        flag = (
            " *"
            if r.p_value < BONFERRONI or (r.spearman_p_value or 1) < BONFERRONI
            else ""
        )
        print(
            f"{r.coin:8s} {r.lag_buckets:3d} {r.sample_size:4d} {r.correlation:+.4f} "
            f"{r.p_value:.4f}  {r.spearman:+.4f}  {r.spearman_p_value:.4f}  "
            f"{r.sign_hit_rate:.3f}    {r.sign_n:4d} {r.sign_p_value:.4f}{flag}"
        )
    print(f"* = p < Bonferroni {BONFERRONI:.4f}")
    for lag in LAGS:
        with mlflow.start_run(run_name=f"sentiment_lag{lag}_w{WINDOW_HOURS}h"):
            mlflow.log_params(
                {
                    "lag_buckets": lag,
                    "window_hours": WINDOW_HOURS,
                    "lookback_days": LOOKBACK_DAYS,
                    "language": "combined",
                    "price_return": "pct_change, khung giá mở lúc t + lag·w",
                    "bonferroni_alpha": BONFERRONI,
                }
            )
            for r in (x for x in reports if x.lag_buckets == lag):
                c = r.coin.replace("USDT", "")
                mlflow.log_metrics(
                    {
                        f"{c}_pearson": r.correlation,
                        f"{c}_pearson_p": r.p_value,
                        f"{c}_spearman": r.spearman,
                        f"{c}_spearman_p": r.spearman_p_value,
                        f"{c}_sign_hit": r.sign_hit_rate,
                        f"{c}_sign_p": r.sign_p_value,
                        f"{c}_n": r.sample_size,
                    }
                )
            print(f"lag {lag}: run {mlflow.active_run().info.run_id}")


if __name__ == "__main__":
    main()
