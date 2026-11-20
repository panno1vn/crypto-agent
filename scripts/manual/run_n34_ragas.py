"""
scripts/manual/run_n34_ragas.py

Ngày 34 — RAGAS (phần dời từ N26): Faithfulness + Answer Relevancy, judge LOCAL.

2 lệnh, 2 venv (D6, Pan duyệt 2026-10-25: RAGAS ở venv riêng):
    .venv-eval/bin/python scripts/manual/run_n34_ragas.py run n34   # 20 message AgentOutput (3b)
    .venv-eval/bin/python scripts/manual/run_n34_ragas.py run n33   # 40 câu Pan đã chấm mù
    .venv-eval/bin/python scripts/manual/run_n34_ragas.py run n35v1|n35v2  # A/B ngữ cảnh (3b)
    .venv-eval/bin/python scripts/manual/run_n34_ragas.py run bedrock  # 3 model Bedrock, câu lần 1
    MLFLOW_TRACKING_URI=... PYTHONPATH=. .venv/bin/python scripts/manual/run_n34_ragas.py log n34  # n34 + n33
    MLFLOW_TRACKING_URI=... PYTHONPATH=. .venv/bin/python scripts/manual/run_n34_ragas.py log n35  # A/B v1/v2

Cấu hình (ghi kèm mọi con số — KHÔNG so trực tiếp với paper dùng GPT-4 làm judge):
  - Judge: qwen2.5:7b qua endpoint OpenAI-compatible của Ollama, temperature 0.
    Cùng họ Qwen với model được chấm (3b) → có thể thiên vị cùng họ.
  - Embedding: bge-m3 qua Ollama.
  - Answer Relevancy: bản gốc = cosine × (không noncommittal). Ollama bỏ qua n=3
    ("LLM returned 1 generations instead of requested 3") nên MỘT lần judge cho
    noncommittal=1 là điểm về 0 — mà guardrail BẮT câu trả lời dè dặt. Vì vậy
    báo TÁCH: `relevancy_cosine` (cosine thuần) + tỷ lệ noncommittal.
  - "n33": đối chiếu Faithfulness của judge với tiêu chí 1 (trung thực) Pan
    chấm mù — không bắt Pan chấm thêm.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

N33_OUT = Path("logs/n33/quality_outputs.json")
N33_FIX = Path("logs/n33/fixtures.json")
N33_SCORES = Path("logs/n33/diem_cham.json")
N33_KEY = Path("logs/n33/blind_key.json")
N34_OUT = Path("logs/n34/agent_outputs.json")
N35_AB = Path("logs/n35/context_ab.json")
N35_MSG = Path("logs/n35/context_messages.json")
BEDROCK_OUT = Path("logs/bedrock/quality_bedrock.json")
RES_DIR = Path("logs/n34")
OLLAMA_V1 = "http://localhost:11434/v1"
JUDGE = "qwen2.5:7b"
EMBED = "bge-m3"
QUESTION = "Giải thích tín hiệu giao dịch này cho người dùng."
_SKIP_LINES = ("NGỮ CẢNH", "Tin liên quan:")


def _contexts(user_message: str) -> list[str]:
    return [
        ln
        for ln in user_message.splitlines()
        if ln.strip() and ln not in _SKIP_LINES and not ln.startswith("Hãy giải thích")
    ]


def _body(text: str) -> str:
    """Bỏ câu disclaimer cuối — không phải nhận định về dữ liệu, không chấm faithfulness."""
    from agent.guardrails import (  # thuần Python, chạy được ở .venv-eval
        strip_disclaimer,
    )

    return strip_disclaimer(text)


def _samples(which: str) -> list[dict]:
    fx = {f["id"]: f for f in json.loads(N33_FIX.read_text())["fixtures"]}
    if which == "n34":
        return [
            {
                "id": o["fixture_id"],
                "model": o["output"]["model"],
                "contexts": _contexts(fx[o["fixture_id"]]["user_message"]),
                "response": _body(o["output"]["message"]),
            }
            for o in json.loads(N34_OUT.read_text())
        ]
    if which == "n33":
        return [
            {
                "id": r["fixture_id"],
                "model": r["model"],
                "contexts": _contexts(fx[r["fixture_id"]]["user_message"]),
                "response": _body(r["answer"]),
            }
            for r in json.loads(N33_OUT.read_text())["results"]
        ]
    if (
        which == "bedrock"
    ):  # câu LẦN 1 (cùng câu đem chấm mù); câu lỗi gọi không có gì để chấm
        b = json.loads(BEDROCK_OUT.read_text())
        return [
            {
                "id": r["fixture_id"],
                "model": r["model"],
                "contexts": _contexts(b["messages"][r["fixture_id"]]),
                "response": _body(r["answer"]),
            }
            for r in b["results"]
            if r["answer"] is not None
        ]
    if which.startswith("n35"):  # n35v1 / n35v2: câu 3b của A/B ngữ cảnh, cùng phiên
        ver = which[3:]
        msgs = json.loads(N35_MSG.read_text())
        return [
            {
                "id": r["fixture_id"],
                "model": r["model"],
                "contexts": _contexts(msgs[r["fixture_id"]][ver]),
                "response": _body(r["text"]),
            }
            for r in json.loads(N35_AB.read_text())
            if r["model"] == "qwen2.5:3b" and r["ver"] == ver
        ]
    raise ValueError(f"bộ không hợp lệ: {which}")


def cmd_run(which: str) -> None:
    from dataclasses import dataclass, field

    import ragas
    from langchain_openai import ChatOpenAI, OpenAIEmbeddings
    from ragas import EvaluationDataset, evaluate
    from ragas.dataset_schema import SingleTurnSample
    from ragas.embeddings import LangchainEmbeddingsWrapper
    from ragas.llms import LangchainLLMWrapper
    from ragas.metrics import Faithfulness, ResponseRelevancy
    from ragas.run_config import RunConfig

    @dataclass
    class RelevancyCosine(ResponseRelevancy):
        name: str = "relevancy_cosine"
        strictness: int = 1  # Ollama chỉ trả 1 generation
        noncommittal_log: list = field(default_factory=list)

        def _calculate_score(self, answers, row):
            self.noncommittal_log.append(int(all(a.noncommittal for a in answers)))
            gen = [a.question for a in answers]
            if all(q == "" for q in gen):
                return float("nan")
            return float(self.calculate_similarity(row["user_input"], gen).mean())

    llm = LangchainLLMWrapper(
        ChatOpenAI(base_url=OLLAMA_V1, api_key="ollama", model=JUDGE, temperature=0)
    )
    emb = LangchainEmbeddingsWrapper(
        OpenAIEmbeddings(
            base_url=OLLAMA_V1,
            api_key="ollama",
            model=EMBED,
            check_embedding_ctx_length=False,
        )
    )
    samples = _samples(which)
    rel = RelevancyCosine()
    metrics = [Faithfulness()] + ([rel] if which != "n33" else [])
    ds = EvaluationDataset(
        [
            SingleTurnSample(
                user_input=QUESTION,
                retrieved_contexts=s["contexts"],
                response=s["response"],
            )
            for s in samples
        ]
    )
    t0 = time.time()
    res = evaluate(
        ds,
        metrics=metrics,
        llm=llm,
        embeddings=emb,
        run_config=RunConfig(timeout=600, max_workers=2),
        show_progress=False,
    )
    df = res.to_pandas()
    rows = []
    for s, (_, r) in zip(samples, df.iterrows()):
        rows.append(
            {
                "id": s["id"],
                "model": s["model"],
                "faithfulness": r.get("faithfulness"),
                "relevancy_cosine": r.get("relevancy_cosine"),
            }
        )
    out = {
        "set": which,
        "ragas_version": ragas.__version__,
        "judge": JUDGE,
        "embedding": EMBED,
        "n": len(rows),
        "noncommittal_flags": rel.noncommittal_log,
        "seconds": time.time() - t0,
        "rows": rows,
    }
    RES_DIR.mkdir(parents=True, exist_ok=True)
    (RES_DIR / f"ragas_{which}.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1, default=float)
    )
    print(
        f"{which}: {len(rows)} mẫu, {out['seconds']:.0f} s → {RES_DIR / f'ragas_{which}.json'}"
    )


def _mean(xs: list) -> float:
    xs = [x for x in xs if x is not None and x == x]
    return sum(xs) / len(xs) if xs else float("nan")


def _mlflow():
    import os

    import mlflow

    uri = os.environ.get("MLFLOW_TRACKING_URI")
    if not uri:
        raise RuntimeError("Thiếu env MLFLOW_TRACKING_URI")
    mlflow.set_tracking_uri(uri)
    if mlflow.get_experiment_by_name("Crypto_Agent_Backtesting") is None:
        raise RuntimeError(
            "MLflow store rỗng — chạy scripts/manual/preflight_mlflow.py"
        )
    mlflow.set_experiment("Crypto_Agent_Agent_Day34")
    return mlflow


def _summary(res: dict) -> dict:
    faith = [r["faithfulness"] for r in res["rows"]]
    rel = [r["relevancy_cosine"] for r in res["rows"]]
    nc = res["noncommittal_flags"]
    return {
        "faithfulness_mean": _mean(faith),
        "relevancy_cosine_mean": _mean(rel),
        "noncommittal_rate": sum(nc) / len(nc) if nc else float("nan"),
        "n_faith_nan": sum(1 for x in faith if x is None or x != x),
    }


def cmd_log_n35() -> None:
    """A/B ngữ cảnh v1/v2 (3b, cùng judge/ca/phiên): 1 run mỗi phiên bản."""
    mlflow = _mlflow()
    for ver in ("v1", "v2"):
        res = json.loads((RES_DIR / f"ragas_n35{ver}.json").read_text())
        summary = _summary(res)
        print(f"N35 ngữ cảnh {ver}:", {k: round(v, 3) for k, v in summary.items()})
        with mlflow.start_run(run_name=f"ragas_n35_context_{ver}"):
            mlflow.log_params(
                {
                    "judge": res["judge"],
                    "embedding": res["embedding"],
                    "ragas_version": res["ragas_version"],
                    "relevancy": "cosine thuần, noncommittal báo riêng",
                    "set": f"n35 A/B ngữ cảnh {ver}, qwen2.5:3b, 20 ca N33",
                    "context_version": ver,
                    "n": res["n"],
                }
            )
            mlflow.log_metrics(summary)


def cmd_log() -> None:
    mlflow = _mlflow()

    n34 = json.loads((RES_DIR / "ragas_n34.json").read_text())
    summary34 = _summary(n34)
    print("N34 (3b, AgentOutput):", {k: round(v, 3) for k, v in summary34.items()})

    n33 = json.loads((RES_DIR / "ragas_n33.json").read_text())
    scores, key = json.loads(N33_SCORES.read_text()), json.loads(N33_KEY.read_text())
    pan = {(v["model"], v["fixture_id"]): scores[c]["1"] for c, v in key.items()}
    pairs = [
        (pan[(r["model"], r["id"])], r["faithfulness"])
        for r in n33["rows"]
        if r["faithfulness"] is not None and r["faithfulness"] == r["faithfulness"]
    ]
    by_pan = {
        p: _mean([f for q, f in pairs if q == p]) for p in sorted({p for p, _ in pairs})
    }
    per_model = {
        m: _mean([r["faithfulness"] for r in n33["rows"] if r["model"] == m])
        for m in sorted({r["model"] for r in n33["rows"]})
    }
    print(
        "N33 faithfulness theo điểm tiêu chí 1 của Pan:",
        {k: round(v, 3) for k, v in by_pan.items()},
        "| theo model:",
        {k: round(v, 3) for k, v in per_model.items()},
    )

    params = {
        "judge": n34["judge"],
        "embedding": n34["embedding"],
        "ragas_version": n34["ragas_version"],
        "relevancy": "cosine thuần, noncommittal báo riêng",
    }
    with mlflow.start_run(run_name="ragas_n34_3b"):
        mlflow.log_params(
            {**params, "set": "n34 AgentOutput qwen2.5:3b", "n": n34["n"]}
        )
        mlflow.log_metrics(summary34)
    with mlflow.start_run(run_name="ragas_n33_vs_pan"):
        mlflow.log_params({**params, "set": "n33 40 câu Pan chấm mù", "n": n33["n"]})
        mlflow.log_metrics(
            {
                **{f"faith_when_pan_c1_{k}": v for k, v in by_pan.items()},
                **{f"faith_{m.replace(':', '_')}": v for m, v in per_model.items()},
            }
        )


if __name__ == "__main__":
    if sys.argv[1:] == ["log", "n34"]:
        cmd_log()
    elif sys.argv[1:] == ["log", "n35"]:
        cmd_log_n35()
    elif len(sys.argv) == 3 and sys.argv[1] == "run":
        cmd_run(sys.argv[2])
    else:
        sys.exit("dùng: run n34|n33|n35v1|n35v2|bedrock  hoặc  log n34|n35")
