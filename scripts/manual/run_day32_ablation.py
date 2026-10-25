"""
scripts/manual/run_day32_ablation.py

Ngày 32 — Chạy backtest ablation 3 nhánh trên DB thật, log vào MLflow.
Logic nằm ở agent/ablation.py (có unit test); script này chỉ nối DB,
cache và MLflow.

Chạy ở LOCAL (cần Postgres có OHLCV + telegram_messages đã có sentiment,
và MLflow):

    MLFLOW_TRACKING_URI=http://localhost:5000 PYTHONPATH=. \\
    python scripts/manual/run_day32_ablation.py \\
        --start 2026-05-01 --end 2026-08-15 \\
        --coins BTCUSDT ETHUSDT SOLUSDT BNBUSDT XRPUSDT

Cố định endpoint: --start/--end là BẮT BUỘC, không có mặc định kiểu "90 ngày
tới bây giờ" (chạy hôm sau ra cửa sổ khác, không so sánh được). Chọn cửa
sổ nằm TRONG khoảng có sentiment, xem query ở docs/GHI_CHU_NGAY32.md.

Cache: chuỗi thành phần mỗi coin lưu ở --cache-dir (CSV). Chạy lại với
ngưỡng/quantile khác không cần gọi lại DB. Đổi start/end/recompute thì
tên file cache đổi theo, không dùng nhầm cache cũ. Dữ liệu đổi mà tham số giữ
nguyên (backfill, re-tag coin) thì fingerprint (.fingerprint.json cạnh cache)
lệch → raise, phải --refresh. Cache tạo trước 2026-10-25 không có fingerprint:
chỉ đọc khi có --allow-legacy-cache (tái tạo run cũ).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from agent.ablation import (
    SIDES_BOTH,
    build_component_series,
    default_branches,
    describe_distribution,
    read_components_csv,
    run_branch,
    sentiment_coverage,
    write_components_csv,
)
from agent.signal_aggregator import load_signal_weights
from data_pipeline.logger import get_logger
from data_pipeline.symbols import to_base_symbol
from rag.config import (
    NEWS_CONFIRMATION_LOWER_THRESHOLD,
    NEWS_CONFIRMATION_MIN_MESSAGE_COUNT,
    NEWS_CONFIRMATION_UPPER_THRESHOLD,
    NEWS_CONFIRMATION_WINDOW_HOURS,
    get_db_dsn,
)

logger = get_logger(__name__)

EXPERIMENT = "Crypto_Agent_Ablation_Day32"


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(
            f"Thiếu env {name} (vd http://localhost:5000 khi chạy từ WSL)"
        )
    return value


# Dấu vân tay dữ liệu đầu vào của cache. Tên file cache chỉ gồm tham số, nên
# khi DỮ LIỆU đổi (backfill, re-tag coin nợ #16 2026-10-25) mà tham số giữ
# nguyên, cache cũ được dùng lại im lặng và ablation ra đúng số cũ.
_FP_TELEGRAM_SQL = text(
    "SELECT count(*) AS n, count(sentiment_score) AS n_sent, "
    "coalesce(round(sum(sentiment_score), 3), 0)::text AS s "
    "FROM telegram_messages "
    "WHERE CAST(:coin AS varchar) = ANY(coins_mentioned) "
    "AND created_at >= :since AND created_at < :until"
)
_FP_OHLCV_SQL = text(
    "SELECT count(*) FROM ohlcv WHERE coin = :pair "
    "AND open_time >= :since AND open_time < :until"
)
_FP_OHLCV_LOOKBACK = timedelta(days=60)  # EMA50 khung 1d cần ~50 nến trước start


async def _data_fingerprint(engine, coin: str, args) -> dict:
    async with engine.connect() as conn:
        tg = (
            await conn.execute(
                _FP_TELEGRAM_SQL,
                {
                    "coin": to_base_symbol(coin),
                    "since": args.start - timedelta(hours=args.sentiment_window_hours),
                    "until": args.end,
                },
            )
        ).one()
        n_ohlcv = (
            await conn.execute(
                _FP_OHLCV_SQL,
                {
                    "pair": coin,
                    "since": args.start - _FP_OHLCV_LOOKBACK,
                    "until": args.end,
                },
            )
        ).scalar_one()
    return {"tg_n": tg.n, "tg_n_sent": tg.n_sent, "tg_sum": tg.s, "ohlcv_n": n_ohlcv}


def _cache_path(cache_dir: Path, coin: str, args) -> Path:
    key = (
        f"{coin}_{args.start:%Y%m%d}_{args.end:%Y%m%d}"
        f"_r{args.recompute_every}_w{args.sentiment_window_hours:g}"
    )
    return cache_dir / f"components_{key}.csv"


async def _load_components(coin: str, args) -> pd.DataFrame:
    path = _cache_path(Path(args.cache_dir), coin, args)
    fp_path = path.with_suffix(".fingerprint.json")
    engine = create_async_engine(
        get_db_dsn().replace("postgresql://", "postgresql+asyncpg://", 1)
    )
    try:
        fingerprint = await _data_fingerprint(engine, coin, args)
        if path.exists() and not args.refresh:
            if not fp_path.exists():
                if not args.allow_legacy_cache:
                    raise RuntimeError(
                        f"Cache {path} không có fingerprint (tạo trước 2026-10-25) — "
                        "không biết dữ liệu còn khớp. --refresh để dựng lại, hoặc "
                        "--allow-legacy-cache để cố ý đọc (tái tạo run cũ)."
                    )
                logger.warning(f"[ABLATION] Đọc cache CŨ không fingerprint {path}")
                return read_components_csv(path)
            cached = json.loads(fp_path.read_text())
            if cached != fingerprint:
                raise RuntimeError(
                    f"Dữ liệu đã đổi so với cache {path}: {cached} != {fingerprint}. "
                    "--refresh (kèm --cache-dir mới nếu cần giữ cache cũ)."
                )
            logger.info(f"[ABLATION] Dùng cache {path} (fingerprint khớp)")
            return read_components_csv(path)

        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            df = await build_component_series(
                session,
                coin,
                args.start,
                args.end,
                sentiment_window_hours=args.sentiment_window_hours,
                recompute_every_candles=args.recompute_every,
            )
    finally:
        await engine.dispose()
    path.parent.mkdir(parents=True, exist_ok=True)
    write_components_csv(df, path)
    fp_path.write_text(json.dumps(fingerprint))
    return df


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--start", required=True, type=datetime.fromisoformat)
    p.add_argument("--end", required=True, type=datetime.fromisoformat)
    p.add_argument(
        "--coins",
        nargs="+",
        default=["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"],
    )
    p.add_argument("--recompute-every", type=int, default=4)
    p.add_argument(
        "--sentiment-window-hours", type=float, default=NEWS_CONFIRMATION_WINDOW_HOURS
    )
    p.add_argument("--calib-frac", type=float, default=0.5)
    p.add_argument("--entry-quantile", type=float, default=0.75)
    p.add_argument("--exit-quantile", type=float, default=0.25)
    p.add_argument("--sl-pct", type=float, default=0.02)
    p.add_argument("--tp-pct", type=float, default=0.04)
    p.add_argument("--fees", type=float, default=0.001)
    p.add_argument("--sides", choices=["both", "long"], default="both")
    p.add_argument("--cache-dir", default="data/ablation_cache")
    p.add_argument("--refresh", action="store_true", help="bỏ qua cache, gọi lại DB")
    p.add_argument(
        "--allow-legacy-cache",
        action="store_true",
        help="cho đọc cache không có fingerprint (chỉ để tái tạo run cũ)",
    )
    args = p.parse_args()

    import mlflow

    mlflow.set_tracking_uri(_require_env("MLFLOW_TRACKING_URI"))
    # Store rỗng = MLflow đang chạy trên tmpfs, run sẽ mất khi restart
    # (bug 2026-10-09, xem scripts/manual/preflight_mlflow.py).
    if mlflow.get_experiment_by_name("Crypto_Agent_Backtesting") is None:
        raise RuntimeError(
            "MLflow không có experiment lịch sử Crypto_Agent_Backtesting — "
            "store rỗng, chạy scripts/manual/preflight_mlflow.py"
        )
    mlflow.set_experiment(EXPERIMENT)

    components = {c: asyncio.run(_load_components(c, args)) for c in args.coins}
    branches = default_branches(load_signal_weights())
    sides = SIDES_BOTH if args.sides == "both" else ("long",)

    common_params = {
        "start": args.start.isoformat(),
        "end": args.end.isoformat(),
        "coins": ",".join(args.coins),
        "recompute_every": args.recompute_every,
        "sentiment_window_hours": args.sentiment_window_hours,
        "calib_frac": args.calib_frac,
        "entry_quantile": args.entry_quantile,
        "exit_quantile": args.exit_quantile,
        "sl_pct": args.sl_pct,
        "tp_pct": args.tp_pct,
        "fees": args.fees,
        "sides": args.sides,
        "news_upper_threshold": NEWS_CONFIRMATION_UPPER_THRESHOLD,
        "news_lower_threshold": NEWS_CONFIRMATION_LOWER_THRESHOLD,
        "news_min_message_count": NEWS_CONFIRMATION_MIN_MESSAGE_COUNT,
    }

    summary_rows = []
    for branch in branches:
        with mlflow.start_run(run_name=branch.name):
            mlflow.log_params(common_params)
            mlflow.log_params(
                {
                    "branch": branch.name,
                    "w_technical": branch.weights.technical,
                    "w_sentiment": branch.weights.sentiment,
                    "w_news": branch.weights.news,
                }
            )
            total_trades = 0
            returns = []
            for coin, df in components.items():
                cov = sentiment_coverage(df, NEWS_CONFIRMATION_MIN_MESSAGE_COUNT)
                dist = describe_distribution(
                    df["strength"].where(df["direction"].isin(sides), 0.0)
                )
                res = run_branch(
                    df,
                    branch,
                    upper_threshold=NEWS_CONFIRMATION_UPPER_THRESHOLD,
                    lower_threshold=NEWS_CONFIRMATION_LOWER_THRESHOLD,
                    min_message_count=NEWS_CONFIRMATION_MIN_MESSAGE_COUNT,
                    calib_frac=args.calib_frac,
                    entry_quantile=args.entry_quantile,
                    exit_quantile=args.exit_quantile,
                    sl_pct=args.sl_pct,
                    tp_pct=args.tp_pct,
                    fees=args.fees,
                    sides=sides,
                )
                numeric = {
                    f"{coin}_{k}": v
                    for k, v in res.items()
                    if isinstance(v, (int, float))
                }
                numeric[f"{coin}_sentiment_coverage"] = cov
                numeric.update({f"{coin}_strength_{k}": v for k, v in dist.items()})
                mlflow.log_metrics(numeric)
                total_trades += res["total_trades"]
                returns.append(res["total_return"])
                summary_rows.append(
                    {
                        "branch": branch.name,
                        "coin": coin,
                        "trades": res["total_trades"],
                        "long_sig": res["long_entry_signals"],
                        "short_sig": res["short_entry_signals"],
                        "return_%": round(res["total_return"], 3),
                        "win_%": round(res["win_rate"], 2),
                        "sharpe": round(res["sharpe_ratio"], 3),
                        "entry_th": round(res["entry_threshold"], 4),
                        "coverage": round(cov, 3),
                    }
                )
            mlflow.log_metrics(
                {
                    "total_trades_all": total_trades,
                    "mean_total_return": sum(returns) / len(returns),
                }
            )
            run_id = mlflow.active_run().info.run_id
            print(f"[{branch.name}] run_id={run_id} trades={total_trades}")

    print(pd.DataFrame(summary_rows).to_string(index=False))


if __name__ == "__main__":
    main()
