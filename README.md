# crypto-agent

**A crypto market-intelligence system that runs 24/7 for real users and publishes a tamper-evident record of every signal it makes — including the losing ones.**

It ingests Vietnamese and English Telegram channels plus Binance OHLCV, scores sentiment with a fine-tuned PhoBERT and FinBERT, retrieves related news with a multilingual RAG pipeline, combines everything with multi-timeframe technical analysis into hourly signals for 5 coins, explains each signal in Vietnamese with an LLM (Amazon Bedrock), and delivers it through a Telegram bot. Every signal goes into an append-only ledger whose daily hash chain is pushed to a public GitHub repository.

> 🇻🇳 Tóm tắt tiếng Việt ở [cuối trang](#tóm-tắt-tiếng-việt).

| | |
|---|---|
| **Status** | Running on AWS (EC2 `t4g.large`, Singapore) since 2026-11-21. **Live since 2026-12-01:** the forward-test record **`v1.0`** starts with the 06:00 UTC signal of 2026-12-01 and runs to 2027-02-28. |
| **Public ledger** | [panno1vn/crypto-agent-ledger](https://github.com/panno1vn/crypto-agent-ledger) — daily, hash-chained, anyone can re-verify with [`scripts/verify_ledger_files.py`](scripts/verify_ledger_files.py) (Python standard library only: `python3 verify_ledger_files.py <ledger folder>`) |
| **Results page** | [panno1vn.github.io/crypto-agent](https://panno1vn.github.io/crypto-agent/) — forward-test results, recomputed every day from the hash-chained ledger only |
| **Live trader** | [panno1vn.github.io/crypto-agent/live](https://panno1vn.github.io/crypto-agent/live/) — the signals executed on Binance Futures **Testnet** (no real money), refreshed every 15 s |
| **Bot** | [@crypto_agent_tinhieu_bot](https://t.me/crypto_agent_tinhieu_bot) — closed beta, free, max 50 users, Vietnamese |
| **Scope** | Signals + explanations only. No fees, no custody, no trading on behalf of users. **Not financial advice.** |

---

## Why this project

Most trading-bot portfolios show a backtest. Backtests are easy to overfit and impossible to audit. This project instead commits, in advance, to a **forward test with a public, verifiable record**: the strategy is frozen at `v1.0` on 2026-12-01, every hourly signal is written to an append-only table before its explanation is generated, and each UTC day is hash-chained and published at 00:30 UTC the next day — long before that day's signals reach their 72-hour evaluation. Changing the strategy means a new version label, never an edit. (What this does and does not guarantee is spelled out under [Known limitations](#known-limitations).)

The engineering goal is a system that a real user can rely on at 3 a.m.: it fails loudly, it is monitored from outside, its backups are restore-tested every night, and every incident has a written post-mortem.

## Architecture

```mermaid
flowchart LR
  subgraph Sources
    TG[Telegram<br/>19 channels vi/en]
    BN[Binance OHLCV<br/>5 coins x 4 TF]
  end
  subgraph Airflow["Airflow (Docker, EC2)"]
    ING[ingest<br/>Telegram every 15 min<br/>Binance hourly]
    SEN[sentiment every 10 min<br/>PhoBERT / FinBERT]
    EMB[embed every 30 min<br/>multilingual mpnet]
    ADV[advisory HH:35<br/>TA + sentiment + news<br/>→ signal → LLM explanation]
    EVA[evaluator HH:50<br/>72 h outcome]
    LED[ledger 00:30 UTC<br/>export + hash + git push]
    MON[monitor every 15 min]
  end
  PG[(Postgres<br/>append-only ledger)]
  CH[(ChromaDB)]
  BR[Amazon Bedrock<br/>Nova Lite]
  BOT[Telegram bot]
  GH[(Public GitHub<br/>ledger repo)]
  BAK[backup 01:10 UTC<br/>pg_dump → restore test]
  S3[(S3, versioned)]
  ALR[Alert bot +<br/>healthchecks.io]

  TG --> ING --> PG
  BN --> ING
  PG --> SEN --> PG
  PG --> EMB --> CH
  PG --> ADV
  CH --> ADV
  ADV <--> BR
  ADV --> PG
  PG --> EVA --> PG
  PG --> LED --> GH
  PG --> BOT
  PG --> BAK --> S3
  MON --> ALR
  BAK -. heartbeat .-> ALR
```

**Life of one signal** (times in UTC):

```mermaid
sequenceDiagram
  autonumber
  participant B as Binance
  participant A as Advisory DAG (HH:35)
  participant P as Postgres (append-only)
  participant L as Bedrock (Nova Lite)
  participant T as Telegram bot
  participant G as Public ledger (GitHub)
  participant E as Evaluator (HH:50)
  B->>P: hourly sync stores the 1 h candle that closed at HH:00
  A->>P: read closed candles, sentiment, related news
  A->>A: code computes direction, confidence, SL / TP
  A->>P: INSERT signal_log (before any LLM call)
  A->>L: explanation prompt (prices masked)
  L-->>A: text
  A->>A: guardrails (no prices, no contradiction)
  A->>P: INSERT advisories
  T->>P: polls new advisories
  T-->>T: pushes trade signals to subscribers
  Note over P,G: next day 00:30
  P->>G: day exported, hash-chained, fast-forward push
  Note over E,P: 72 h + 1 h margin after the signal
  E->>P: INSERT signal_outcomes (TP / SL / expired)
```

**Signal logic (`v1.0`, frozen):**
- Technical analysis: 20 indicators on 4 timeframes, weighted confluence vote `1d 0.40 / 4h 0.30 / 1h 0.20 / 15m 0.10`, computed only on **closed** candles.
- Aggregator: `technical 0.85 / sentiment 0.15 / news 0.00`, confidence capped at 0.85; a trade is suggested only when confidence > 0.65. Stop-loss / take-profit from ATR (risk level MEDIUM).
- LLM explanation: Bedrock Converse API, Amazon Nova Lite (`ap-southeast-1`). The LLM **never writes prices** — prices inside retrieved news are masked before the prompt, and code-based guardrails reject any output that mentions a price or contradicts the system's decision.
- Evaluation: each signal is scored after 72 h on 15-minute candles (SL hit / TP hit / expired), plus 4 h / 24 h / 72 h forward returns for every signal.

**Tech stack:** Python 3.11 · Apache Airflow 2.8 · PostgreSQL 15 (SQLAlchemy, Alembic) · ChromaDB · PyTorch / Hugging Face (`vinai/phobert-base-v2` fine-tuned, `ProsusAI/finbert`, `paraphrase-multilingual-mpnet-base-v2`, `cross-encoder/mmarco-mMiniLMv2-L12-H384-v1`) · Amazon Bedrock · python-telegram-bot · Docker Compose · AWS EC2 (Graviton/arm64), SSM Parameter Store, S3 · MLflow · pytest.

## Results so far (measured, with sources)

Every number below points to an MLflow run, a committed document, or a database query. Numbers that failed their target are reported as failed.

### Models and retrieval

| Component | Result | Target | Source |
|---|---|---|---|
| PhoBERT sentiment, Vietnamese crypto text (3 classes) | **F1 macro 0.6385** | 0.70 — **missed** | MLflow `Crypto_Agent_PhoBERT_Sentiment_v3`; [docs/PHOBERT_KNOWN_LIMITATIONS.md](docs/PHOBERT_KNOWN_LIMITATIONS.md) |
| Does Telegram sentiment predict price? (5 coins × lag 0 / 4 h / 24 h, Pearson + Spearman) | **No.** No test significant after Bonferroni (15 tests, α = 0.0033); all \|r\| < 0.1. BTC (n = 971) had power to detect \|r\| ≥ 0.12 | — | [docs/WEEK5.md §3.5](docs/WEEK5.md); MLflow `Crypto_Agent_Signal_Validation_No17` |
| Reranker choice: multilingual `mmarco` vs English `ms-marco-MiniLM` on off-topic negative controls | mmarco < 0.14 on all controls; ms-marco scored one off-topic query 0.9959 | reject confident false positives | [docs/benchmark_reranker.json](docs/benchmark_reranker.json), [round 2](docs/benchmark_reranker_round2.json) |
| LLM explanation, Nova Lite (20 fixed cases) | **RAGAS Faithfulness 0.912** (20/20 scored); guardrail rejections on first generation **0/20**; blind human review 20/20 passed | Faithfulness ≥ 0.70 | MLflow run `1a9650609f944f4abd61ec284a6d6d9a` (blind review); judge = local `qwen2.5:7b`, not GPT-4 |

### Strategy (backtest, clean data)

The ablation was re-run after finding two bugs: unclosed candles were being frozen into the database (1,218 candles disagreed with Binance), and the backtest could see the current day's 1d candle and the running 4h candle (**look-ahead**). Fixing them removed most of the previously reported profit.

| Window (2026) | TA only | TA + sentiment | TA + sentiment + news | Buy & hold |
|---|---|---|---|---|
| 06-06 → 08-16 | −7.68 % | −7.60 % | −8.72 % | −1.06 % |
| 06-06 → 10-07 | +9.30 % | +9.09 % | +11.13 % | **+42.79 %** |

- Look-ahead had inflated returns by +7.7 and +18.9 percentage points.
- Adding sentiment is **indistinguishable from TA-only**; the strategy **underperforms buy & hold** in both windows.
- `v1.0` still ships with these weights, because the project's goal is an honest, verifiable forward record — not a tuned backtest. The forward results will be published as they come, positive or negative.

Source: [docs/WEEK5.md §3.1](docs/WEEK5.md); MLflow `Crypto_Agent_Ablation_Day32` (run IDs listed there); baseline methodology in [docs/BACKTEST_BASELINE.md](docs/BACKTEST_BASELINE.md).

### Forward test (live)

Started 2026-12-01 (first `v1.0` signal at 06:00 UTC). Each signal is scored (take-profit, stop-loss or expiry) once 72 hours of price data exist after it, so the first `v1.0` results appear from 2026-12-04. Weekly reports are listed below; the 8- and 12-week results will be added here. The raw record is public in the [ledger repository](https://github.com/panno1vn/crypto-agent-ledger) (pre-launch rows are labelled `v1.0-dev` and are excluded from results).

| Week (UTC) | Report (Vietnamese) |
|---|---|
| 2026-11-30 → 2026-12-07 | [#1](docs/bao-cao/2026-12-07_tuan_v1.0.md) |
| 2026-12-07 → 2026-12-14 | [#2](docs/bao-cao/2026-12-14_tuan_v1.0.md) |
| 2026-12-14 → 2026-12-21 | [#3](docs/bao-cao/2026-12-21_tuan_v1.0.md) |
| 2026-12-21 → 2026-12-28 | [#4](docs/bao-cao/2026-12-28_tuan_v1.0.md) — 4 weeks |

Cumulative to 2026-12-28 (report #4, four weeks), after a 0.1 % fee per side:

| Counting | Trades | Take-profit rate | Avg. return per trade | Buy & hold, same windows |
|---|---|---|---|---|
| Per signal (as `/ketqua` shows) | 1,495 | 34.2 % | −0.29 % | −0.06 % |
| Per non-overlapping position | 148 | 38.5 % | +0.01 % | −0.41 % |

Four weeks of correlated hourly signals is still far too little to conclude anything (see [Known limitations](#known-limitations)); the two counting methods even disagree in sign. Every expected (hour, coin) signal was present in every week (690/690 in the partial first week, 840/840 in each week after), and the independent SQL re-check of the evaluator found 0 mismatches over all 4,225 scored signals (report #4, including pre-launch `v1.0-dev` rows).

Reports are generated by [`scripts/bao_cao_tuan.py`](scripts/bao_cao_tuan.py) with read-only queries, and every report re-checks the evaluator against an independent SQL re-implementation ([`scripts/manual/doi_chieu_evaluator.sql`](scripts/manual/doi_chieu_evaluator.sql)). Results are counted two ways: **per signal** (what the bot's `/ketqua` shows) and **per non-overlapping position** (one open position per coin at a time), because hourly signals repeat and would otherwise inflate the sample size.

## Engineering for reliability

| Concern | How it is handled |
|---|---|
| Tamper-evidence | `signal_log`, `advisories`, `signal_outcomes`, `signal_corrections` are append-only (Postgres triggers). Each UTC day is exported to canonical JSON, hash-chained to the previous day, and pushed to a public repo with **fast-forward only** (the code never force-pushes; a foreign commit on the remote stops publication). |
| Strategy freeze | Two layers. **Parameters:** every parameter that affects a signal is hashed (`strategy_hash`); the signal DAG refuses to run if the loaded config does not match the hash pinned for its version label. **Logic:** an AST fingerprint of every code unit on the signal path is compared with a committed snapshot (`agent/strategy_freeze.py`, `agent/strategy_snapshots/v1.0.json`); a unit test in CI fails if any of those units changes, and writing a new snapshot requires a recorded reason. |
| Fail loudly | Required configuration is validated at startup (`agent.preflight_env`), including that external tools the code shells out to actually exist in the container. Missing values raise; no silent defaults. |
| Least privilege | Separate Postgres roles for the app, the bot and Airflow's metadata. The EC2 role can only read its own SSM path, write (not read or delete) backups to S3, and invoke only the Bedrock model it uses. The ledger deploy key can write to the ledger repo only. |
| Backups | Nightly `pg_dump`, **restored into a scratch container and verified** before upload to a versioned S3 bucket. |
| Monitoring | 11 checks every 15 minutes — candle freshness and reconciliation with Binance, Telegram freshness, sentiment backlog, Chroma/Postgres sync, hourly signals written, LLM explanation errors, evaluator, daily ledger, bot heartbeat, testnet trader heartbeat — with alerts to a Telegram bot; external dead-man's switch via healthchecks.io for both the monitor and the backup job. |
| Reproducible deploys | Only tagged commits are deployed. `deploy/bootstrap.py` brings the stack up in a fixed order and stops at the first failed check. Secrets live in SSM Parameter Store and are rendered to `.env` with a strict match against what Compose requires. |
| Capacity | Instance size chosen by measurement: over 49.8 h on `t4g.large`, minimum free RAM 4.9 GB of 7.8 GB, average CPU 8.4 %, no swap, no CPU steal. |
| Privacy | The bot stores the minimum (see its terms). Command usage is counted with an HMAC of the user ID, not the ID itself. |

The repository has **1,476 automated tests** — 1,257 unit and 219 integration tests against a real Postgres (ChromaDB tests use an in-memory client). GitHub Actions runs lint, secret scanning and all of them on every push to `main` and every pull request, except one integration test that needs a locally built Docker image.

## Known limitations

- **The strategy has no demonstrated edge.** It underperforms buy & hold in backtests, with few trades per window; the sentiment weight is a product choice, not a measured improvement.
- **Signals are not independent observations.** A trade signal is re-issued every hour while conditions hold, and the 5 coins move together. In pre-launch data (`v1.0-dev`, not part of the record), the first 40 evaluated signals — all stop-losses in one price rebound on 2026-11-21 — were only 10 non-overlapping positions (2 per coin), and those came from just two market moves that hit all 5 coins at once. Any win rate over a few weeks rests on very few independent events.
- **Confidence is coarse.** It piles up at the 0.85 cap (171 of 405 pre-launch signals on 2026-11-24; the same "cap block" appeared in the backtest), and it is a score, not a probability of winning.
- **Tamper-evidence starts when a day's hash is published**, at 00:30 UTC the next day — up to about 24.5 h after a signal, and a stop-loss can be hit inside that window. Until then the record is protected only inside the database (append-only triggers, separate roles), and the operator holds the database superuser credentials. After publication, any edit breaks the public hash chain.
- **Paper results, not fills.** Entry is the close of the last closed 1 h candle; results assume a 0.1 % fee per side and no slippage. A user who reads the message minutes later sees a different price.
- **Sentiment is weak:** PhoBERT F1 0.64 (target 0.70); it confuses positive *tone* with positive *price impact*. Telegram sentiment showed no predictive power for price, so it is used as context for the explanation rather than as a forecast.
- **English sentiment is unmeasured.** FinBERT (`ProsusAI/finbert`, used for English messages) is off-the-shelf and has not been evaluated on this project's data, although 13 of the 19 channels are English-language ([`channels.py`](data_pipeline/telegram/channels.py)). Its accuracy on crypto Telegram posts is unknown.
- **The labelled training data is not published.** The PhoBERT dataset consists of messages from third-party Telegram channels, some containing personal contact details, so it was removed from the entire git history before this repository was made public. The sentiment metrics above cannot be reproduced from this repository alone.
- **Retrieval evaluation is small and partly circular** (n = 10–18; ground truth derived from the same metadata used for filtering), so it validates the filter rather than semantic quality.
- **LLM evaluation uses a local 7B judge** and 20 cases; scores are not comparable with papers that use GPT-4 as judge.
- **Free-form Q&A (`/ask`) was built but not released.** It failed its pre-registered acceptance rules in three decision runs: on a 15-question held-out set the right tools were called in 80 % of answers (target 90 %), versus 96 % on the 50-question development set, a sign of overfitting to the development set. Details: [docs/ASK_EVALUATION.md](docs/ASK_EVALUATION.md).
- **Single instance, no high availability.** A host failure means restoring from the nightly backup.
- Telegram ingestion depends on one user-account session; channels can disappear or change.
- Only 5 coins (BTC, ETH, SOL, BNB, XRP) and an hourly cadence.

## Running locally

Requirements: Docker with Compose, Python 3.11.

```bash
cp .env.example .env              # fill in values; every required variable is checked at startup
docker compose up -d --build      # Postgres, Airflow, ChromaDB, MLflow
docker compose -f docker-compose.yml -f docker-compose.bot.yml up -d --build bot   # optional: Telegram bot

python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
pytest                            # integration tests need the Postgres container
```

Production uses `docker-compose.prod.yml` on an arm64 EC2 host: secrets from SSM (`python3 -m deploy.ssm_env .env`), then `python3 -u -m deploy.bootstrap --env-file .env`.

## Repository layout

| Path | Contents |
|---|---|
| `data_pipeline/` | Telegram and Binance ingestion, DB models |
| `nlp/` | PhoBERT / FinBERT sentiment |
| `rag/` | Embedding, ChromaDB, reranking, news–technical confirmation |
| `technical_analysis/` | Indicators and multi-timeframe confluence |
| `agent/` | Signal aggregator, risk manager, advisory pipeline, guardrails, evaluator, ledger, monitoring, strategy registry |
| `bot/` | Telegram bot |
| `trader/` | Executes the signals sent to users on Binance USDⓈ-M Futures **testnet** (demo money) for one public wallet, to show the strategy is executed as specified (running since 2026-12-16): entry rules, exchange adapter, order sequence (stop-loss failure → emergency close), reconciliation with the exchange every 60 s, per-trade compliance checks, and the publisher behind the [live page](https://panno1vn.github.io/crypto-agent/live/) |
| `dags/` | Airflow DAGs |
| `deploy/` | Bootstrap, SSM rendering, backups, resource measurement |
| `scripts/` | Weekly report, ledger verification for outsiders, one-off analysis scripts (`scripts/manual/`) |
| `migrations/` | Alembic migrations |
| `docs/` | Weekly reports, backtest baseline, model limitations |

## Contact

Built and operated by Pan — yeuemnhieu3377@gmail.com · GitHub [panno1vn](https://github.com/panno1vn)

---

## Tóm tắt tiếng Việt

**crypto-agent** là hệ thống phân tích thị trường crypto chạy 24/7 cho người dùng thật, và **công khai sổ ghi mọi tín hiệu**, kể cả tín hiệu thua.

- **Làm gì:** thu tin từ 19 kênh Telegram (tiếng Việt và tiếng Anh) và nến Binance. Chấm sentiment bằng PhoBERT (tự fine-tune) và FinBERT. Tìm tin liên quan bằng RAG đa ngôn ngữ. Kết hợp với phân tích kỹ thuật đa khung thời gian để ra tín hiệu mỗi giờ cho 5 coin. Giải thích tín hiệu bằng tiếng Việt qua LLM (Amazon Bedrock), gửi cho người dùng qua bot Telegram.
- **Điểm khác biệt:** chiến lược đóng băng ở `v1.0` từ 1/12/2026. Mọi tín hiệu được ghi vào bảng chỉ cho ghi thêm trước khi LLM viết lời giải thích. Hash của từng ngày được đẩy lên [repo công khai](https://github.com/panno1vn/crypto-agent-ledger) lúc 00:30 UTC hôm sau, rất lâu trước khi tín hiệu của ngày đó được chấm sau 72 giờ. Ai cũng tự kiểm lại được. Giới hạn: trong khoảng tối đa ~24,5 giờ trước khi hash được công bố, sổ chỉ được bảo vệ trong database. Ghi kết quả thật từ 1/12/2026 tới 28/2/2027.
- **Kết quả trung thực:** PhoBERT F1 0,6385 (trượt mục tiêu 0,70). Sentiment Telegram không dự báo được giá. Backtest trên dữ liệu sạch (đã sửa lỗi nhìn trước tương lai) **thua buy & hold**. Giải thích của LLM đạt Faithfulness 0,912.
- **Vận hành:** fail loudly (thiếu cấu hình là dừng ngay), phân quyền tối thiểu, sao lưu mỗi đêm có thử khôi phục, giám sát 15 phút một lần kèm cảnh báo Telegram và healthchecks, deploy theo tag, có 1.476 test tự động chạy trên CI mỗi lần push.
- **Hỏi đáp tự do (`/ask`) đã làm nhưng không phát hành:** trượt luật nghiệm thu viết trước, qua 3 lần đo quyết định. Trên bộ kiểm chứng 15 câu, bot gọi đúng công cụ ở 80 % câu trả lời (mục tiêu 90 %), trong khi bộ phát triển 50 câu đạt 96 %. Chi tiết: [docs/ASK_EVALUATION.md](docs/ASK_EVALUATION.md).
- **Giới hạn đã biết:** tín hiệu theo giờ lặp lại và 5 coin đi cùng nhau, nên số lệnh không phải số phép thử độc lập (dữ liệu trước go-live: 40 tín hiệu chỉ là 10 vị thế không chồng nhau). Kết quả là kết quả giấy (phí 0,1 %/chiều, không tính trượt giá).
- **Trang web:** [kết quả](https://panno1vn.github.io/crypto-agent/) (tính lại mỗi ngày, chỉ từ sổ hash) và [trader trực tiếp](https://panno1vn.github.io/crypto-agent/live/) (chạy tín hiệu trên Binance Futures Testnet, không phải tiền thật).
- **Báo cáo tuần:** [#1 (30/11–07/12)](docs/bao-cao/2026-12-07_tuan_v1.0.md), [#2 (07/12–14/12)](docs/bao-cao/2026-12-14_tuan_v1.0.md), [#3 (14/12–21/12)](docs/bao-cao/2026-12-21_tuan_v1.0.md), [#4 (21/12–28/12)](docs/bao-cao/2026-12-28_tuan_v1.0.md). Cộng dồn 4 tuần tới 28/12, sau phí: theo sổ 1.495 lệnh, TB −0,29 %/lệnh (mua & giữ −0,06 %); theo vị thế không chồng 148 lệnh, TB +0,01 % (mua & giữ −0,41 %). Vẫn quá ít để kết luận.
- **Phạm vi:** closed beta miễn phí, tối đa 50 người, chỉ có tín hiệu và giải thích. Không thu phí, không giữ tiền, không giao dịch thay người dùng. **Không phải lời khuyên đầu tư.**
- **Liên hệ:** yeuemnhieu3377@gmail.com
