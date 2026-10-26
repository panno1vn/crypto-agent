"""
scripts/manual/run_n34_agent_output.py

Ngày 34 — "AgentOutput nhất quán qua 20 prompt": chạy 20 ca cố định của N33
(logs/n33/fixtures.json) qua explain_message → guardrail → build_agent_output.
Mỗi ca phải ra một AgentOutput hợp lệ (Pydantic raise nếu sai bất biến).

Model: LLM_MODEL (Pan chốt qwen2.5:3b làm model local, 2026-10-25).

    LLM_PROVIDER=ollama LLM_MODEL=qwen2.5:3b OLLAMA_BASE_URL=http://localhost:11434 \\
    MLFLOW_TRACKING_URI=http://localhost:5000 PYTHONPATH=. \\
    python scripts/manual/run_n34_agent_output.py
"""

from __future__ import annotations

import json
import os
from collections import Counter
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from agent.advisory import explain_message  # noqa: E402
from agent.agent_output import build_agent_output  # noqa: E402
from agent.llm_config import get_llm_client  # noqa: E402
from agent.risk_manager import RiskLevel, TradeSetup  # noqa: E402
from agent.signal_aggregator import FinalSignal, SignalWeights  # noqa: E402

FIXTURES = Path("logs/n33/fixtures.json")
OUT = Path("logs/n34/agent_outputs.json")
STRATEGY_VERSION = "v1.0-dev"


def _signal(d: dict) -> FinalSignal:
    return FinalSignal(**{**d, "weights_used": SignalWeights(**d["weights_used"])})


def _setup(d: dict | None) -> TradeSetup | None:
    return (
        None
        if d is None
        else TradeSetup(**{**d, "risk_level": RiskLevel(d["risk_level"])})
    )


def main() -> None:
    data = json.loads(FIXTURES.read_text())
    client = get_llm_client()
    client.health_check()
    outputs, statuses, attempts = [], Counter(), Counter()
    for fx in data["fixtures"]:
        signal, setup = _signal(fx["final_signal"]), _setup(fx["trade_setup"])
        expl = explain_message(
            client,
            signal.coin,
            fx["user_message"],
            should_trade=signal.should_trade,
            direction=signal.direction,
            # Fixture N33 không lưu giá đóng cửa: ca có lệnh dùng entry, ca không
            # lệnh không kiểm nhắc giá (quy tắc 8 có từ 2026-10-26, sau N34).
            ref_price=None if setup is None else setup.entry_price,
        )
        out = build_agent_output(
            signal,
            setup,
            datetime.fromisoformat(fx["as_of"]),
            expl,
            prompt_sha256=data["system_prompt_sha256"],
            strategy_version=STRATEGY_VERSION,
        )
        statuses[out.explanation_status] += 1
        attempts[expl.attempts] += 1
        outputs.append(
            {
                "fixture_id": fx["id"],
                "attempts": expl.attempts,
                "violations": expl.violations,
                "output": out.model_dump(mode="json"),
            }
        )
        print(
            f"{fx['id']:7s} {out.explanation_status:17s} lần={expl.attempts} {expl.violations}"
        )
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(outputs, ensure_ascii=False, indent=1))
    print(
        f"\n{len(outputs)}/{len(data['fixtures'])} AgentOutput hợp lệ | status {dict(statuses)} | "
        f"số lần sinh {dict(attempts)} | lưu {OUT}"
    )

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
    with mlflow.start_run(run_name=f"agent_output_{client.cfg.model}"):
        mlflow.log_params(
            {
                "model": client.cfg.model,
                "n_cases": len(outputs),
                "prompt_sha256": data["system_prompt_sha256"],
                "strategy_version": STRATEGY_VERSION,
                "max_attempts": 2,
            }
        )
        mlflow.log_metrics(
            {
                "n_valid": len(outputs),
                **{f"n_{k}": v for k, v in statuses.items()},
                "n_regenerated": sum(v for k, v in attempts.items() if k > 1),
            }
        )


if __name__ == "__main__":
    main()
