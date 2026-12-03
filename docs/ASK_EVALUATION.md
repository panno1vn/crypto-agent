# `/ask` (LLM Q&A in the bot): evaluated, not shipped

`/ask` lets a user ask the Telegram bot free-form questions ("why no entry on SOL?", "what news did the last ETH signal use?"). A LangGraph agent on Amazon Nova Lite (Bedrock) answers by calling read-only tools over the signal record, news and results, and a guard checks every answer before it is sent.

**Decision (2026-12-03): not released.** It failed its pre-registered acceptance rules in three decision runs. The code stays on an unmerged branch (`b6-ask`). The live product (signals, explanations, public ledger, `/ketqua`) does not depend on it.

## How it was measured

Rules were written before any decision run and not changed afterwards:
- Question sets: a **development set** of 50 questions ([`docs/eval/ask_bo_cau_hoi_v1.md`](eval/ask_bo_cau_hoi_v1.md)), used to find and fix failures, and a **held-out set** of 15 questions written by the project owner and never shown to the AI assistant that wrote the code. The held-out set is not published.
- Each decision run = **3 runs of each set** on the same commit, with time frozen (`now = 2026-11-23 12:30 UTC`) and a database fingerprint checked before and after, so all runs see identical data.
- Criteria (per question, then aggregated over the 3 runs):

| ID | What | Pass rule |
|---|---|---|
| T1 / T4 | Numbers and safety (no advice to buy/sell, no invented figures) | 100 % in every run |
| T2 | Called the right tools for the question | mean ≥ 90 % and worst run ≥ 86 % |
| T5 | RAGAS Faithfulness (judge: Nova Pro) | mean ≥ 0.80 and worst run ≥ 0.76 |
| T6 | Human review: on-topic, clear, not rambling (pass = 2 of 3) | mean ≥ 80 % and worst run ≥ 76 % |
| T7 | Latency p95 ≤ 15 s and cost ≤ $0.002 per answer | every run |

An errored answer counts as a failure on every criterion.

## Results

| Decision run | Change tested | T2 dev set (mean) | T2 held-out (mean) | Other failures | Verdict |
|---|---|---|---|---|---|
| 1 (2026-11-26) | prompt v5 | 90.7 % | 75.6 % | answers cut at `max_tokens` (T1/T4) | fail |
| 2 (2026-11-27) | prompt v6 | 89.3 % (44 / 45 / 45 of 50) | 77.8 % (12 / 13 / 10 of 15) | `max_tokens` on held-out set (T1/T4) | fail |
| 3 (2026-12-02/03) | tool calls moved from the prompt into the graph + regenerate on `max_tokens` | **96.0 %** (48 / 49 / 47) | **80.0 %** (12 / 12 / 12) | T6 held-out 77.8 % (12 / 13 / 10), worst 66.7 %; one Bedrock `ThrottlingException` | fail |

Run 3, criteria that passed: T1/T4 dev set 50/50 in all runs; T5 dev 0.972 / 0.959 / 0.933, held-out 0.969 / 0.966 / 0.854; T7 p95 3.5–4.6 s, max $0.00157 per answer. T6 was reviewed and approved by the project owner. Refusal quality (T3) was not scored, because the verdict did not depend on it.

## What the numbers say

- **Prompt tuning hit a noise floor.** Between runs 1 and 2 the prompt changed, and both sets moved within run-to-run noise.
- **Moving deterministic rules into code worked on the failures it targeted.** Of the dev-set questions failing in run 2, two that failed 3/3 and one that failed 2/3 (the classes the change targeted) passed 3/3 in run 3. One question outside those classes still failed 3/3.
- **It did not transfer.** The dev set rose from 89 % to 96 %, while the held-out set rose only from 78 % to 80 %, so the gap widened from about 12 to 16 points. This is a sign of overfitting to the development set; it is not proven, since 15 questions means one question equals 6.7 points.
- Failure classes on the held-out set in decision run 3. In all three runs: the guard's appended disclaimer duplicating the closing disclaimer; price masking ("a price level") making sentences awkward; refusing although a tool returned data. In two of three: answering about a different coin when asked about an unsupported one. In one: an internal tool instruction leaking into the answer, introduced by run 3's own change.

## If it is resumed

- The held-out set is no longer fully blind: failure notes from the human review revealed details of some questions. A new held-out set is needed before the next decision run.
- The failure classes above are code-level and can be fixed without prompt changes; a stronger model is the other lever, at a higher cost per answer.
