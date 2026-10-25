"""
scripts/manual/measure_n33_resources.py

Ngày 33 — nợ #7 (RAM/VRAM) + ngân sách latency LLM, đo trên máy thật, log
MLflow experiment `Crypto_Agent_LLM_Day33`.

3 lệnh, chạy ở 3 PROCESS RIÊNG (không giữ cùng lúc model PyTorch và model
Ollama chạy CPU: WSL 12 GB, còn trống ~7 GB; 7b CPU ~5 GB + embedder/reranker/
PhoBERT ~2-3 GB có thể làm WSL kill nhầm Postgres/Airflow). Định cỡ EC2 thì
cộng các phần lại.

    PYTHONPATH=. python scripts/manual/measure_n33_resources.py prompt
    PYTHONPATH=. python scripts/manual/measure_n33_resources.py python-models
    PYTHONPATH=. python scripts/manual/measure_n33_resources.py ollama

`prompt` dựng 1 prompt advisory từ dữ liệu THẬT (top-5 tin BTC từ retriever +
tín hiệu mẫu) và lưu logs/n33/prompt.json — mọi cấu hình Ollama đo trên cùng
đầu vào này. CPU "giả lập EC2" = num_thread=4 (4 vCPU); CPU laptop i9 nhanh
hơn và băng thông RAM khác EC2, nên số CPU ở đây là CẬN DƯỚI của latency EC2.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import time
import uuid
from pathlib import Path

import psutil
import requests
from dotenv import load_dotenv

load_dotenv()

from data_pipeline.logger import get_logger  # noqa: E402

logger = get_logger(__name__)

OUT_DIR = Path("logs/n33")
PROMPT_FILE = OUT_DIR / "prompt.json"
EXPERIMENT = "Crypto_Agent_LLM_Day33"
# Mỗi môi trường một giá trị: container dùng host.docker.internal:11434 (Docker
# Desktop chuyển qua Windows rồi localhost-forwarding vào WSL — đã kiểm 10-25),
# chạy từ WSL dùng localhost:11434. Bắt buộc truyền, không default.
OLLAMA = os.environ["OLLAMA_BASE_URL"]
N_WARM = 5
NUM_PREDICT = 300
NUM_CTX = 4096
# Dư RAM tối thiểu khi chạy CPU: dưới mức này bỏ qua cấu hình thay vì để WSL OOM.
RAM_MARGIN_GB = 1.5

CONFIGS = [
    {"name": "7b_gpu", "model": "qwen2.5:7b", "options": {}},
    {
        "name": "7b_cpu4",
        "model": "qwen2.5:7b",
        "options": {"num_gpu": 0, "num_thread": 4},
    },
    {"name": "3b_gpu", "model": "qwen2.5:3b", "options": {}},
    {
        "name": "3b_cpu4",
        "model": "qwen2.5:3b",
        "options": {"num_gpu": 0, "num_thread": 4},
    },
]

SYSTEM_PROMPT = (
    "Bạn là trợ lý phân tích crypto. Chỉ dùng dữ liệu trong phần NGỮ CẢNH, "
    "không bịa số liệu hay tin tức. Giải thích tín hiệu bằng tiếng Việt, "
    "tối đa 150 từ. Không dùng các từ 'chắc chắn', 'đảm bảo'. Luôn kết thúc "
    "bằng: 'Đây không phải lời khuyên đầu tư.'"
)


def _require_mlflow():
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
    return mlflow


def _rss_mb(pid: int | None = None) -> float:
    return psutil.Process(pid or os.getpid()).memory_info().rss / 2**20


def _vram_used_mb() -> int:
    out = subprocess.run(
        ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return int(out.strip().splitlines()[0])


def _ollama_rss_mb() -> float:
    total = 0.0
    for p in psutil.process_iter(["name", "cmdline"]):
        try:
            if "ollama" in (p.info["name"] or "") or any(
                "ollama" in c for c in (p.info["cmdline"] or [])[:1]
            ):
                total += p.memory_info().rss / 2**20
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return total


# ---------------------------------------------------------------------------
def cmd_prompt() -> None:
    from rag.retriever import search_telegram_news, warm_up

    warm_up()
    hits = search_telegram_news(
        query="Tin tức về BTC",
        coin="BTC",
        hours_ago=72,
        top_k=5,
        require_coin_mentioned=True,
    )
    if not hits:
        raise RuntimeError("Retriever trả 0 tin BTC trong 72 giờ — kiểm dữ liệu trước")
    # Giá vào lệnh lấy từ nến 1h mới nhất thật — giá bịa (vd 67.850 khi tin nói
    # BTC ~80.600) làm prompt tự mâu thuẫn, nhiễu cả latency lẫn bài kiểm bịa số.
    import asyncio

    import asyncpg

    from rag.config import get_db_dsn

    async def _last_close() -> float:
        conn = await asyncpg.connect(get_db_dsn())
        try:
            return float(
                await conn.fetchval(
                    "SELECT close FROM ohlcv WHERE coin = 'BTCUSDT' AND timeframe = '1h' "
                    "ORDER BY open_time DESC LIMIT 1"
                )
            )
        finally:
            await conn.close()

    entry = round(asyncio.run(_last_close()), 1)
    signal = {
        "coin": "BTCUSDT",
        "direction": "long",
        "confidence": 0.72,
        "should_trade": True,
        "technical_score": 0.81,
        "sentiment_score": 0.18,
        "sentiment_available": True,
        "news_status": "neutral",
        "trade_setup": {
            "entry_price": entry,
            "stop_loss": round(entry * 0.975, 1),
            "take_profit": round(entry * 1.05, 1),
            "rr_ratio": 2.0,
            "risk_level": "medium",
        },
    }
    news = "\n".join(f"[{i + 1}] {h['document']}" for i, h in enumerate(hits))
    user = (
        f"NGỮ CẢNH\nTín hiệu: {json.dumps(signal, ensure_ascii=False)}\n"
        f"Tin liên quan:\n{news}\n\nHãy giải thích tín hiệu này cho người dùng."
    )
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    PROMPT_FILE.write_text(
        json.dumps(
            {
                "system": SYSTEM_PROMPT,
                "user": user,
                "n_news": len(hits),
                "news_ids": [f"{h['metadata']['channel']}:{h['msg_id']}" for h in hits],
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            },
            ensure_ascii=False,
            indent=1,
        )
    )
    print(f"Đã lưu {PROMPT_FILE}: {len(user)} ký tự, {len(hits)} tin")


# ---------------------------------------------------------------------------
def cmd_python_models() -> None:
    mlflow = _require_mlflow()
    steps = {}
    base = _rss_mb()
    t0 = time.perf_counter()
    from rag.retriever import warm_up

    warm_up()
    steps["embedder_reranker"] = (_rss_mb() - base, time.perf_counter() - t0)

    from nlp.multilingual_analyzer import MultilingualSentimentAnalyzer

    an = MultilingualSentimentAnalyzer(lazy_load=True)
    for name, text in [
        (
            "phobert",
            "Bitcoin tăng mạnh sau khi quỹ ETF ghi nhận dòng vốn kỷ lục trong tuần",
        ),
        ("finbert", "Bitcoin rallies as spot ETF inflows hit a weekly record high"),
    ]:
        before, t0 = _rss_mb(), time.perf_counter()
        an.analyze(text)
        steps[name] = (_rss_mb() - before, time.perf_counter() - t0)

    with mlflow.start_run(run_name="python_models_ram"):
        mlflow.log_metric("rss_base_mb", base)
        for k, (mb, sec) in steps.items():
            mlflow.log_metric(f"{k}_rss_delta_mb", mb)
            mlflow.log_metric(f"{k}_load_s", sec)
        mlflow.log_metric("rss_total_mb", _rss_mb())
    for k, (mb, sec) in steps.items():
        print(f"{k:18s} +{mb:7.0f} MB  nạp {sec:5.1f} s")
    print(f"RSS cuối process: {_rss_mb():.0f} MB (gốc {base:.0f} MB)")


# ---------------------------------------------------------------------------
def _unload_all() -> None:
    for name in {c["model"] for c in CONFIGS}:
        requests.post(
            f"{OLLAMA}/api/generate", json={"model": name, "keep_alive": 0}, timeout=60
        )
    time.sleep(3)


def _generate(model: str, options: dict, prompt: dict) -> dict:
    # Nonce ở ĐẦU system prompt: Ollama giữ KV cache của prompt trước, cùng
    # prefix thì bỏ qua prefill. Lần đo đầu (2026-10-25) gửi y hệt prompt 5 lần
    # → prefill 1386 token "mất" 0,02-0,15 s kể cả CPU — advisory thật mỗi lần
    # một prompt khác nên không bao giờ được hưởng cache này.
    nonce = f"[req {uuid.uuid4().hex[:8]}] "
    r = requests.post(
        f"{OLLAMA}/api/chat",
        json={
            "model": model,
            "messages": [
                {"role": "system", "content": nonce + prompt["system"]},
                {"role": "user", "content": prompt["user"]},
            ],
            "stream": False,
            "keep_alive": "10m",
            "options": {
                "temperature": 0.1,
                "seed": 42,
                "num_predict": NUM_PREDICT,
                "num_ctx": NUM_CTX,
                **options,
            },
        },
        timeout=1800,
    )
    r.raise_for_status()
    return r.json()


def cmd_ollama() -> None:
    mlflow = _require_mlflow()
    print(f"Ollama: {OLLAMA}")
    prompt = json.loads(PROMPT_FILE.read_text())
    sizes = {
        m["name"]: m["size"]
        for m in requests.get(f"{OLLAMA}/api/tags", timeout=30).json()["models"]
    }
    results = {}
    for cfg in CONFIGS:
        _unload_all()
        is_cpu = cfg["options"].get("num_gpu") == 0
        avail_gb = psutil.virtual_memory().available / 2**30
        need_gb = sizes[cfg["model"]] / 2**30 + RAM_MARGIN_GB
        if is_cpu and avail_gb < need_gb:
            print(
                f"BỎ QUA {cfg['name']}: RAM trống {avail_gb:.1f} GB < cần {need_gb:.1f} GB"
            )
            results[cfg["name"]] = "skipped_ram"
            continue
        vram0, ram0 = _vram_used_mb(), psutil.virtual_memory().available
        t0 = time.perf_counter()
        cold = _generate(cfg["model"], cfg["options"], prompt)
        cold_s = time.perf_counter() - t0
        ps = requests.get(f"{OLLAMA}/api/ps", timeout=30).json()["models"]
        loaded = next(m for m in ps if m["name"] == cfg["model"])
        vram_mb = _vram_used_mb() - vram0
        ollama_rss = _ollama_rss_mb()
        min_avail = psutil.virtual_memory().available
        warm = []
        for _ in range(N_WARM):
            t0 = time.perf_counter()
            r = _generate(cfg["model"], cfg["options"], prompt)
            warm.append((time.perf_counter() - t0, r))
            min_avail = min(min_avail, psutil.virtual_memory().available)
        lat = sorted(x for x, _ in warm)
        p50 = statistics.median(lat)
        p95 = lat[-1]  # N_WARM=5: p95 ≈ max, ghi rõ
        tok_s = statistics.median(
            r["eval_count"] / (r["eval_duration"] / 1e9) for _, r in warm
        )
        prefill_s = statistics.median(r["prompt_eval_duration"] / 1e9 for _, r in warm)
        prefill_tok_s = statistics.median(
            r["prompt_eval_count"] / (r["prompt_eval_duration"] / 1e9) for _, r in warm
        )
        res = {
            "cold_s": cold_s,
            "p50_s": p50,
            "max_s": p95,
            "gen_tok_s": tok_s,
            "prefill_s": prefill_s,
            "prefill_tok_s": prefill_tok_s,
            "prompt_tokens": cold["prompt_eval_count"],
            "out_tokens_median": statistics.median(r["eval_count"] for _, r in warm),
            "size_vram_mb": loaded["size_vram"] / 2**20,
            "vram_delta_mb": vram_mb,
            "ollama_rss_mb": ollama_rss,
            "ram_drop_mb": (ram0 - min_avail) / 2**20,
            "advisory_5coin_s": 5 * p50,
        }
        results[cfg["name"]] = res
        with mlflow.start_run(run_name=cfg["name"]):
            mlflow.log_params(
                {
                    "model": cfg["model"],
                    "quant": "Q4_K_M",
                    "mode": "cpu" if is_cpu else "gpu",
                    "num_thread": cfg["options"].get("num_thread", "auto"),
                    "num_ctx": NUM_CTX,
                    "num_predict": NUM_PREDICT,
                    "n_warm": N_WARM,
                    "prompt_news_ids": ",".join(prompt["news_ids"]),
                }
            )
            mlflow.log_metrics(res)
        print(
            f"{cfg['name']:8s} lạnh {cold_s:6.1f}s | nóng p50 {p50:6.1f}s max {p95:6.1f}s | "
            f"{tok_s:5.1f} tok/s | prefill {prefill_s:5.1f}s ({res['prompt_tokens']} tok) | "
            f"VRAM {res['size_vram_mb']:.0f} MB | RSS ollama {ollama_rss:.0f} MB | "
            f"5 coin ≈ {res['advisory_5coin_s']:.0f}s"
        )
        print("   mẫu:", warm[0][1]["message"]["content"][:220].replace("\n", " "))
    _unload_all()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "ollama_results.json").write_text(
        json.dumps(results, indent=1, ensure_ascii=False)
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("cmd", choices=["prompt", "python-models", "ollama"])
    a = p.parse_args()
    {"prompt": cmd_prompt, "python-models": cmd_python_models, "ollama": cmd_ollama}[
        a.cmd
    ]()
