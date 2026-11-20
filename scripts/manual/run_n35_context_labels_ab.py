"""
scripts/manual/run_n35_context_labels_ab.py

THÍ NGHIỆM 2026-10-26 (không đổi production): ngữ cảnh advisory v3 (điểm số dạng
số) vs biến thể điểm số thành NHÃN CHỮ (confidence cao/trung bình/thấp,
technical mạnh/vừa/yếu, sentiment ủng hộ/trung tính/ngược). Lý do: advisory
thật #6 BTC (ngữ cảnh v3) viết "Độ tin cậy của tín hiệu là 55.6%" — 0,5563 là
sentiment_score (cùng lớp lỗi gán sai vai trò như chép giá).
20 ca N33 × qwen2.5:3b/7b, lần sinh đầu. Kết quả: GHI_CHU_NGAY35 mục 10.

    OLLAMA_BASE_URL=http://localhost:11434 PYTHONPATH=. python scripts/manual/run_n35_context_labels_ab.py
"""

import json
import os
import re
import sys
from pathlib import Path

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent))  # dùng lại run_n33_quality
load_dotenv()

from run_n33_quality import FIXTURES, _current_messages, _ref_prices  # noqa: E402

from agent.advisory_prompt import ADVISORY_SYSTEM_PROMPT  # noqa: E402
from agent.guardrails import apply_guardrails, strip_disclaimer  # noqa: E402
from agent.llm_config import LLMConfig, OllamaClient  # noqa: E402


def lab_conf(x):
    return "cao" if x >= 0.75 else ("trung bình" if x >= 0.5 else "thấp")


def lab_strength(x):
    return "mạnh" if x >= 0.75 else ("vừa" if x >= 0.5 else "yếu")


def lab_sent(x):
    if x is None:
        return None
    return (
        "ủng hộ hướng tín hiệu"
        if x > 0.55
        else ("ngược hướng tín hiệu" if x < 0.45 else "trung tính")
    )


def to_labels(msg):
    out = []
    for ln in msg.splitlines():
        if ln.startswith("Tín hiệu: "):
            d = json.loads(ln[len("Tín hiệu: ") :])
            d["confidence"] = lab_conf(d["confidence"])
            d["technical_score"] = lab_strength(d["technical_score"])
            d["sentiment_score"] = lab_sent(d["sentiment_score"])
            ln = "Tín hiệu: " + json.dumps(d, ensure_ascii=False)
        out.append(ln)
    return "\n".join(out)


NUM = re.compile(r"\d+(?:[.,]\d+)?\s*%?")


def numbers(text):
    body = strip_disclaimer(text)
    body = re.sub(
        r"(R/R|R:R|tỷ lệ)[^.]*?\d+(?:[.,]\d+)?(?::\d+)?", "", body, flags=re.I
    )
    return NUM.findall(body)


def main() -> None:
    data = json.loads(FIXTURES.read_text())
    refs = _ref_prices(data["fixtures"])
    msgs = _current_messages(data["fixtures"], refs)
    base = os.environ["OLLAMA_BASE_URL"]
    res = {}
    for model in ("qwen2.5:3b", "qwen2.5:7b"):
        cl = OllamaClient(LLMConfig(provider="ollama", model=model, base_url=base))
        cl.health_check()
        for variant in ("v3", "labels"):
            has_num = viol = mislabel = 0
            for fx in data["fixtures"]:
                m = msgs[fx["id"]] if variant == "v3" else to_labels(msgs[fx["id"]])
                t = cl.chat(ADVISORY_SYSTEM_PROMPT, m).text
                s = fx["final_signal"]
                g = apply_guardrails(
                    t,
                    should_trade=s["should_trade"],
                    direction=s["direction"],
                    ref_price=refs[fx["id"]],
                )
                nums = numbers(t)
                has_num += bool(nums)
                viol += bool(g.violations)
                others = [
                    round(v * 100, 1)
                    for v in (s["technical_score"], s["sentiment_score"])
                    if v is not None and abs(v - s["confidence"]) > 0.01
                ]
                low = t.lower()
                if any(
                    re.search(rf"tin cậy[^.]{{0,25}}{o:g}\s*%", low) for o in others
                ):
                    mislabel += 1
            res[(model, variant)] = (has_num, mislabel, viol)
            print(
                f"{model} {variant:6s}: câu có số (trừ R/R) {has_num}/20 | "
                f"gán điểm khác thành 'tin cậy' {mislabel}/20 | "
                f"vi phạm guardrail {viol}/20",
                flush=True,
            )


if __name__ == "__main__":
    main()
