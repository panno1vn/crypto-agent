"""
scripts/manual/run_n35_context_ab.py

A/B khuôn ngữ cảnh v1 (chỉ JSON) vs v2 (thêm dòng "Kết luận của hệ thống")
trên 20 ca cố định N33, cùng phiên, cùng model, cùng seed.

  - v1 = user_message lưu trong logs/n33/fixtures.json (ngữ cảnh lúc Pan chấm)
  - v2 = build_advisory_user_message hiện tại, từ cùng FinalSignal/TradeSetup và
    CÙNG tin (lấy nguyên văn từ Chroma theo id đã lưu)

Đo LẦN SINH ĐẦU (chưa sinh lại) bằng guardrail tự động: phủ nhận tín hiệu, sai
chiều, khẳng định khi không có, khuyên mua/bán, chữ Trung/Nhật/Hàn, từ cấm.

    OLLAMA_BASE_URL=http://localhost:11434 PYTHONPATH=. python scripts/manual/run_n35_context_ab.py
"""

from __future__ import annotations

import json
import os
from collections import Counter
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from agent.advisory_prompt import (  # noqa: E402
    ADVISORY_SYSTEM_PROMPT,
    build_advisory_user_message,
)
from agent.guardrails import apply_guardrails  # noqa: E402
from agent.llm_config import LLMConfig, OllamaClient  # noqa: E402
from agent.risk_manager import RiskLevel, TradeSetup  # noqa: E402
from agent.signal_aggregator import FinalSignal, SignalWeights  # noqa: E402
from rag.vector_store import get_collection  # noqa: E402

FIXTURES = Path("logs/n33/fixtures.json")
OUT = Path("logs/n35/context_ab.json")
MESSAGES = Path("logs/n35/context_messages.json")  # ngữ cảnh v1/v2 cho RAGAS
MODELS = ["qwen2.5:3b", "qwen2.5:7b"]


def _news_block(message: str) -> list[str]:
    lines = message.splitlines()
    start = next(
        (i for i, ln in enumerate(lines) if ln.startswith("Tin liên quan")), None
    )
    end = next(i for i, ln in enumerate(lines) if ln.startswith("Hãy giải thích"))
    return [] if start is None else lines[start:end]


def main(messages_only: bool = False) -> None:
    data = json.loads(FIXTURES.read_text())
    col = get_collection(create=False)
    cases = []
    for fx in data["fixtures"]:
        s = fx["final_signal"]
        signal = FinalSignal(
            **{**s, "weights_used": SignalWeights(**s["weights_used"])}
        )
        t = fx["trade_setup"]
        setup = (
            None
            if t is None
            else TradeSetup(**{**t, "risk_level": RiskLevel(t["risk_level"])})
        )
        by_id = {}
        if fx["news_ids"]:  # Chroma raise với ids rỗng (ca XRP-D: 0 tin)
            got = col.get(ids=fx["news_ids"], include=["documents"])
            by_id = dict(zip(got["ids"], got["documents"]))
        missing = [i for i in fx["news_ids"] if i not in by_id]
        if missing:
            raise RuntimeError(f"{fx['id']}: Chroma thiếu tin {missing}")
        news = [{"document": by_id[i]} for i in fx["news_ids"]]
        v2 = build_advisory_user_message(signal, setup, news)
        # Cùng tin: khối "Tin liên quan" của v1 (đã lưu) phải trùng v2
        if _news_block(fx["user_message"]) != _news_block(v2):
            raise RuntimeError(
                f"{fx['id']}: khối tin v1/v2 lệch — không còn là A/B công bằng"
            )
        cases.append((fx, signal, {"v1": fx["user_message"], "v2": v2}))

    MESSAGES.parent.mkdir(parents=True, exist_ok=True)
    MESSAGES.write_text(
        json.dumps(
            {fx["id"]: msgs for fx, _, msgs in cases}, ensure_ascii=False, indent=1
        )
    )
    if messages_only:
        print(f"lưu {MESSAGES} ({len(cases)} ca), không gọi LLM")
        return
    base = os.environ["OLLAMA_BASE_URL"]
    rows, tally = [], Counter()
    for model in MODELS:
        client = OllamaClient(LLMConfig(provider="ollama", model=model, base_url=base))
        client.health_check()
        for fx, signal, msgs in cases:
            for ver, msg in msgs.items():
                r = client.chat(ADVISORY_SYSTEM_PROMPT, msg)
                v = apply_guardrails(
                    r.text, should_trade=signal.should_trade, direction=signal.direction
                ).violations
                rows.append(
                    {
                        "model": model,
                        "ver": ver,
                        "fixture_id": fx["id"],
                        "violations": v,
                        "text": r.text,
                    }
                )
                tally[(model, ver, "câu vi phạm")] += bool(v)
                for x in v:
                    tally[(model, ver, x)] += 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    for model in MODELS:
        for ver in ("v1", "v2"):
            d = {k[2]: c for k, c in tally.items() if k[0] == model and k[1] == ver}
            print(
                f"{model} {ver}: {d.get('câu vi phạm', 0)}/{len(cases)} câu vi phạm | "
                + ", ".join(
                    f"{k}={c}" for k, c in sorted(d.items()) if k != "câu vi phạm"
                )
            )
    print(f"lưu {OUT}")


if __name__ == "__main__":
    import sys

    main(messages_only="--messages-only" in sys.argv)
