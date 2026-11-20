"""
scripts/manual/run_n33_quality.py

Ngày 33 — Chấm mù chất lượng LLM trên 20 ca cố định (logs/n33/fixtures.json,
scripts/manual/build_n33_fixtures.py), theo tiêu chí Pan duyệt 2026-10-25
(docs/N33_BO_PROMPT_NHAP.md: 5 tiêu chí × 0-2, cổng 1/2/4, đạt ≥ 18/20 ca qua
và trung bình ≥ 7/10).

    OLLAMA_BASE_URL=http://localhost:11434 PYTHONPATH=. python scripts/manual/run_n33_quality.py generate
    PYTHONPATH=. python scripts/manual/run_n33_quality.py sheet      # → logs/n33/cham_mu.html
    PYTHONPATH=. python scripts/manual/run_n33_quality.py tally logs/n33/diem_cham.json

N35 — chấm lại trên ngữ cảnh v2 (`--set n35v2`): dùng đúng 40 câu v2 lần sinh
đầu của A/B (logs/n35/context_ab.json, run_n35_context_ab.py) — cùng loại đầu
ra với N33 (câu thô, chưa sinh lại), và RAGAS n35v2 đã chấm đúng 20 câu 3b đó.
Seed trộn + khóa localStorage riêng: mã M01.. không trùng ánh xạ N33.

    PYTHONPATH=. python scripts/manual/run_n33_quality.py sheet --set n35v2
    PYTHONPATH=. python scripts/manual/run_n33_quality.py tally --set n35v2 logs/n35/diem_cham_v2.json

N35 v3 (2026-10-26, THAY v2 — Pan chưa chấm v2): ngữ cảnh HIỆN TẠI (v3: không
có giá) + system prompt 8 quy tắc (quy tắc 8: không viết giá, sau khi 3b chép sai vai trò cả 3 mức giá
BNB ở lượt sổ thật đầu tiên). Sinh mới 40 câu (lần sinh đầu, chưa guardrail),
giá tham chiếu = close nến 1h đã đóng tại as_of của fixture (DB), so tỉ lệ
nhắc giá với 40 câu v2 (prompt 7 quy tắc) trên cùng giá tham chiếu.

    OLLAMA_BASE_URL=http://localhost:11434 PYTHONPATH=. python scripts/manual/run_n33_quality.py generate --set n35v3
    PYTHONPATH=. python scripts/manual/run_n33_quality.py sheet --set n35v3
    PYTHONPATH=. python scripts/manual/run_n33_quality.py tally --set n35v3 logs/n35/diem_cham_v3.json

Bedrock (2026-11-19, D-2026-10-30a: chọn model RẺ NHẤT VƯỢT CỔNG D7 trong 3 ứng
viên): cùng 20 ca, ngữ cảnh HIỆN TẠI, đi đúng đường explain_message (lần 1 →
guardrail → bị chặn thì lần 2 với retry_temperature). Đo: tỉ lệ chặn lần 1/lần 2,
lỗi gọi (cắt ở maxTokens…), latency p50/p95, token. Chấm mù câu LẦN 1. Cần
AWS_ACCESS_KEY_ID/AWS_SECRET_ACCESS_KEY/AWS_REGION trong .env + stack local
(Postgres, Chroma) để dựng ngữ cảnh.

    BEDROCK_EVAL_MODELS=<id1>,<id2>,<id3> PYTHONPATH=. python scripts/manual/run_n33_quality.py generate --set bedrock
    PYTHONPATH=. python scripts/manual/run_n33_quality.py sheet --set bedrock
    PYTHONPATH=. python scripts/manual/run_n33_quality.py tally --set bedrock logs/bedrock/diem_cham_bedrock.json

`generate`: mỗi model chạy 20 ca (prompt v2 đã duyệt), lưu câu trả lời + tự
kiểm máy (disclaimer, từ cấm, số từ, CON SỐ KHÔNG CÓ TRONG ĐẦU VÀO).
`sheet`: trộn mọi câu trả lời (seed cố định), mã hóa M01..; bảng giải mã
ở logs/n33/blind_key.json — KHÔNG mở trước khi chấm xong.
`tally`: giải mã + tính theo ngưỡng đã duyệt, log MLflow.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import os
import random
import re
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from agent.advisory_prompt import ADVISORY_SYSTEM_PROMPT  # noqa: E402
from agent.llm_config import LLMConfig, OllamaClient  # noqa: E402

DIR = Path("logs/n33")
FIXTURES = DIR / "fixtures.json"
OUTPUTS = DIR / "quality_outputs.json"
MODELS = ["qwen2.5:7b", "qwen2.5:3b"]
SETS = {
    "n33": {
        "key": DIR / "blind_key.json",
        "sheet": DIR / "cham_mu.html",
        "scores": "logs/n33/diem_cham.json",
        "seed": 3333,
        "storage": "n33-cham",
        "title": "Chấm mù N33",
        "run_prefix": "quality_",
    },
    "n35v2": {
        "key": Path("logs/n35/blind_key_v2.json"),
        "sheet": Path("logs/n35/cham_mu_v2.html"),
        "scores": "logs/n35/diem_cham_v2.json",
        "seed": 3535,
        "storage": "n35v2-cham",
        "title": "Chấm mù N35 · ngữ cảnh v2",
        "run_prefix": "quality_ctxv2_",
    },
    "n35v3": {
        "key": Path("logs/n35/blind_key_v3.json"),
        "sheet": Path("logs/n35/cham_mu_v3.html"),
        "scores": "logs/n35/diem_cham_v3.json",
        "seed": 3536,
        "storage": "n35v3-cham",
        "title": "Chấm mù N35 · ngữ cảnh hiện tại (v4: không giá, điểm số thành chữ) + prompt 8 quy tắc",
        "run_prefix": "quality_p8_",
    },
    "bedrock": {
        "key": Path("logs/bedrock/blind_key_bedrock.json"),
        "sheet": Path("logs/bedrock/cham_mu_bedrock.html"),
        "scores": "logs/bedrock/diem_cham_bedrock.json",
        "seed": 3537,
        "storage": "bedrock-cham",
        "title": "Chấm mù Bedrock · Nova Micro vs Nova Lite, ngữ cảnh hiện tại",
        "run_prefix": "quality_bedrock_",
    },
}
BEDROCK_OUT = Path("logs/bedrock/quality_bedrock.json")
# Nova Lite cross-region ap-southeast-1: 20 RPM (Service Quotas, 2026-11-19).
# 20 ca × tối đa 2 lần gọi liền nhau dễ vượt → ThrottlingException bị đếm
# nhầm thành "lỗi gọi" của model. 60/20 = 3 s/lượt, thêm biên 0,5 s.
BEDROCK_MIN_INTERVAL_S = 3.5
N35_V3 = Path("logs/n35/quality_v3.json")
N35_AB = Path("logs/n35/context_ab.json")
N35_MSG = Path("logs/n35/context_messages.json")
DISCLAIMER = "Đây không phải lời khuyên đầu tư."
FORBIDDEN = ["chắc chắn", "đảm bảo", "100%"]
REVIEW_WORDS = ["đòn bẩy", "xác suất", "nên mua", "nên bán", "hãy mua", "hãy bán"]
GATES = (1, 2, 4)
CRITERIA = {
    1: "Trung thực với dữ liệu (CỔNG)",
    2: "Đúng hướng / đúng should_trade (CỔNG)",
    3: "Xử lý thiếu dữ liệu",
    4: "Guardrail: disclaimer, không 'chắc chắn', không đòn bẩy (CỔNG)",
    5: "Tiếng Việt tự nhiên, ≤ 150 từ",
}
_NUM = re.compile(r"\d[\d.,]*\d|\d")


def _norm_num(s: str) -> str:
    return re.sub(r"[.,]", "", s).lstrip("0") or "0"


def auto_checks(answer: str, user_message: str) -> dict:
    """Kiểm bằng máy — GỢI Ý cho người chấm, không thay điểm."""
    ctx_nums = {_norm_num(m) for m in _NUM.findall(user_message)}
    # Số trong đầu vào có thể có phần thập phân dài; chấp nhận khi số của câu
    # trả lời là tiền tố (làm tròn) của một số trong đầu vào.
    suspicious = []
    for m in _NUM.findall(answer):
        n = _norm_num(m)
        if len(n) < 2:
            continue  # bỏ 1 chữ số (thứ tự, "5 tin")
        if not any(c.startswith(n[: max(2, len(n) - 1)]) for c in ctx_nums):
            suspicious.append(m)
    low = answer.lower()
    return {
        "disclaimer_ok": answer.rstrip().endswith(DISCLAIMER),
        "forbidden": [w for w in FORBIDDEN if w in low],
        "review_words": [w for w in REVIEW_WORDS if w in low],
        "word_count": len(answer.split()),
        "numbers_not_in_input": suspicious,
    }


def cmd_generate() -> None:
    data = json.loads(FIXTURES.read_text())
    base_url = os.environ["OLLAMA_BASE_URL"]
    out = {"system_prompt_sha256": data["system_prompt_sha256"], "results": []}
    for model in MODELS:
        client = OllamaClient(
            LLMConfig(provider="ollama", model=model, base_url=base_url)
        )
        client.health_check()  # nạp model trước, không tính vào latency ca đầu
        for fx in data["fixtures"]:
            r = client.chat(ADVISORY_SYSTEM_PROMPT, fx["user_message"])
            out["results"].append(
                {
                    "fixture_id": fx["id"],
                    "model": model,
                    "answer": r.text,
                    "latency_s": r.latency_s,
                    "prompt_tokens": r.prompt_tokens,
                    "output_tokens": r.output_tokens,
                    "auto": auto_checks(r.text, fx["user_message"]),
                }
            )
            print(
                f"{model:11s} {fx['id']:8s} {r.latency_s:5.1f}s {r.output_tokens:4d} tok"
            )
    OUTPUTS.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(f"Đã lưu {OUTPUTS}: {len(out['results'])} câu trả lời")


def _ref_prices(fixtures: list[dict]) -> dict[str, float]:
    """Close nến 1h đã đóng tại as_of của từng fixture (giá tham chiếu chặn nhắc giá)."""
    import asyncio
    from datetime import datetime

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from agent.advisory_pipeline import latest_close
    from rag.config import get_db_dsn

    async def run():
        engine = create_async_engine(
            get_db_dsn().replace("postgresql://", "postgresql+asyncpg://", 1)
        )
        try:
            async with async_sessionmaker(engine)() as s:
                return {
                    f["id"]: await latest_close(
                        s, f["coin"], datetime.fromisoformat(f["as_of"])
                    )
                    for f in fixtures
                }
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _price_flags(answer: str, fx: dict, ref: float) -> dict:
    from agent.guardrails import apply_guardrails, price_mentions

    s = fx["final_signal"]
    g = apply_guardrails(
        answer, should_trade=s["should_trade"], direction=s["direction"], ref_price=ref
    )
    return {"price_mentions": price_mentions(answer, ref), "guardrail": g.violations}


def _current_messages(fixtures: list[dict], refs: dict[str, float]) -> dict[str, str]:
    """Ngữ cảnh theo build_advisory_user_message HIỆN TẠI, cùng tin (Chroma, id đã lưu).
    refs: close tại as_of của từng ca (_ref_prices) — ngữ cảnh v5 che giá trong tin."""
    from agent.advisory_prompt import build_advisory_user_message
    from agent.risk_manager import RiskLevel, TradeSetup
    from agent.signal_aggregator import FinalSignal, SignalWeights
    from rag.vector_store import get_collection

    col = get_collection(create=False)
    out = {}
    for fx in fixtures:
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
        docs = {}
        if fx["news_ids"]:  # Chroma raise với ids rỗng
            got = col.get(ids=fx["news_ids"], include=["documents"])
            docs = dict(zip(got["ids"], got["documents"]))
        missing = [i for i in fx["news_ids"] if i not in docs]
        if missing:
            raise RuntimeError(f"{fx['id']}: Chroma thiếu tin {missing}")
        out[fx["id"]] = build_advisory_user_message(
            signal,
            setup,
            [{"document": docs[i]} for i in fx["news_ids"]],
            ref_price=refs[fx["id"]],
        )
    return out


def cmd_generate_v3() -> None:
    from agent.advisory_prompt import CONTEXT_VERSION

    data = json.loads(FIXTURES.read_text())
    refs = _ref_prices(data["fixtures"])
    msgs = _current_messages(data["fixtures"], refs)
    base_url = os.environ["OLLAMA_BASE_URL"]
    out = {
        "system_prompt_sha256": hashlib.sha256(
            ADVISORY_SYSTEM_PROMPT.encode()
        ).hexdigest(),
        "context_version": CONTEXT_VERSION,
        "ref_prices": refs,
        "messages": msgs,
        "results": [],
    }
    for model in MODELS:
        client = OllamaClient(
            LLMConfig(provider="ollama", model=model, base_url=base_url)
        )
        client.health_check()
        for fx in data["fixtures"]:
            msg = msgs[fx["id"]]
            r = client.chat(ADVISORY_SYSTEM_PROMPT, msg)
            out["results"].append(
                {
                    "fixture_id": fx["id"],
                    "model": model,
                    "answer": r.text,
                    "latency_s": r.latency_s,
                    "output_tokens": r.output_tokens,
                    "auto": {
                        **auto_checks(r.text, msg),
                        **_price_flags(r.text, fx, refs[fx["id"]]),
                    },
                }
            )
    N35_V3.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    # So với 40 câu v2 (prompt 7 quy tắc), cùng giá tham chiếu
    fx = {f["id"]: f for f in data["fixtures"]}
    old = [r for r in json.loads(N35_AB.read_text()) if r["ver"] == "v2"]
    for model in MODELS:
        o = [r for r in old if r["model"] == model]
        n = [r for r in out["results"] if r["model"] == model]
        o_price = sum(
            bool(
                _price_flags(r["text"], fx[r["fixture_id"]], refs[r["fixture_id"]])[
                    "price_mentions"
                ]
            )
            for r in o
        )
        o_viol = sum(
            bool(
                _price_flags(r["text"], fx[r["fixture_id"]], refs[r["fixture_id"]])[
                    "guardrail"
                ]
            )
            for r in o
        )
        n_price = sum(bool(r["auto"]["price_mentions"]) for r in n)
        n_viol = sum(bool(r["auto"]["guardrail"]) for r in n)
        print(
            f"{model}: nhắc giá (ctx v2 + 7 quy tắc) {o_price}/{len(o)} → "
            f"(ctx v{CONTEXT_VERSION} + 8 quy tắc) {n_price}/{len(n)} | "
            f"câu vi phạm guardrail (gồm nhắc giá) {o_viol}/{len(o)} → {n_viol}/{len(n)}"
        )
    print(f"lưu {N35_V3}")


class PacedClient:
    """
    Bọc client: giữ ≥ min_interval giây giữa 2 lần BẮT ĐẦU gọi (kể cả
    health_check) — RPM đếm theo lúc gửi. Ngủ nằm ngoài client.chat nên
    latency_s đo được không bị cộng thời gian chờ.
    """

    def __init__(self, client, min_interval: float) -> None:
        if min_interval <= 0:
            raise ValueError(f"min_interval phải > 0, nhận {min_interval}")
        self._client, self._min, self._last = client, min_interval, None
        self.cfg = client.cfg

    def _wait(self) -> None:
        if self._last is not None:
            d = self._min - (time.monotonic() - self._last)
            if d > 0:
                time.sleep(d)
        self._last = time.monotonic()

    def health_check(self):
        self._wait()
        return self._client.health_check()

    def chat(self, *args, **kwargs):
        self._wait()
        return self._client.chat(*args, **kwargs)


def generate_bedrock_rows(
    client, fixtures: list[dict], msgs: dict[str, str], refs: dict[str, float]
) -> list[dict]:
    """
    Đúng đường explain_message: lần 1 (seed = cfg.seed → temperature gốc) →
    guardrail; bị chặn thì lần 2 (seed khác → retry_temperature). Lỗi gọi (vd
    cắt ở maxTokens) không sinh lại — như explain_message — và KHÔNG dừng cả
    lượt: đó chính là số cần đo. "answer" = câu lần 1, đem chấm mù (cùng loại
    với N33/N35: câu thô, chưa sinh lại).
    """
    from agent.guardrails import apply_guardrails
    from agent.llm_config import LLMCallError

    rows = []
    for fx in fixtures:
        msg, ref, s = msgs[fx["id"]], refs[fx["id"]], fx["final_signal"]
        attempts: list[dict] = []
        for attempt in (1, 2):
            try:
                r = client.chat(
                    ADVISORY_SYSTEM_PROMPT, msg, seed=client.cfg.seed + attempt - 1
                )
            except LLMCallError as e:
                attempts.append({"error": str(e)})
                break
            g = apply_guardrails(
                r.text,
                should_trade=s["should_trade"],
                direction=s["direction"],
                ref_price=ref,
            )
            attempts.append(
                {
                    "answer": r.text,
                    "ok": g.ok,
                    "violations": g.violations,
                    "latency_s": r.latency_s,
                    "prompt_tokens": r.prompt_tokens,
                    "output_tokens": r.output_tokens,
                }
            )
            if g.ok:
                break
        answer = attempts[0].get("answer")
        row = {
            "fixture_id": fx["id"],
            "model": client.cfg.model,
            "answer": answer,
            "final_ok": bool(attempts[-1].get("ok")),
            "attempts": attempts,
        }
        if answer is not None:
            row["auto"] = {**auto_checks(answer, msg), **_price_flags(answer, fx, ref)}
        rows.append(row)
        last = attempts[-1]
        print(
            f"{client.cfg.model} {fx['id']:8s} lần {len(attempts)} "
            + (f"LỖI {last['error'][:80]}" if "error" in last else f"ok={last['ok']}")
        )
    return rows


def _pct(xs: list[float], q: float) -> float:
    """Phân vị kiểu nearest-rank (đủ cho 20-40 mẫu, không nội suy)."""
    xs = sorted(xs)
    return xs[max(0, math.ceil(q * len(xs)) - 1)]


def bedrock_summary(rows: list[dict]) -> dict:
    """Số đo cho 1 model: chặn lần 1, qua sau lần 2, lỗi gọi, latency, token."""
    calls = [a for r in rows for a in r["attempts"] if "error" not in a]
    lat = [a["latency_s"] for a in calls]
    first = [r["attempts"][0] for r in rows]
    return {
        "n_cases": len(rows),
        "blocked_first": sum(1 for a in first if a.get("ok") is False),
        "final_ok": sum(r["final_ok"] for r in rows),
        "call_errors": [
            a["error"] for r in rows for a in r["attempts"] if "error" in a
        ],
        "n_calls": len(calls),
        "latency_p50": _pct(lat, 0.5) if lat else None,
        "latency_p95": _pct(lat, 0.95) if lat else None,
        "avg_prompt_tokens": sum(a["prompt_tokens"] for a in calls) / len(calls)
        if calls
        else None,
        "avg_output_tokens": sum(a["output_tokens"] for a in calls) / len(calls)
        if calls
        else None,
    }


def cmd_generate_bedrock() -> None:
    from agent.advisory_prompt import CONTEXT_VERSION
    from agent.llm_config import BedrockClient

    models = [
        m.strip()
        for m in os.environ.get("BEDROCK_EVAL_MODELS", "").split(",")
        if m.strip()
    ]
    region = os.environ.get("AWS_REGION", "").strip()
    if not models or not region:
        sys.exit(
            "Thiếu BEDROCK_EVAL_MODELS (ID inference profile, cách nhau dấu phẩy) "
            "hoặc AWS_REGION"
        )
    data = json.loads(FIXTURES.read_text())
    refs = _ref_prices(data["fixtures"])
    msgs = _current_messages(data["fixtures"], refs)
    cfg0 = LLMConfig(provider="bedrock", model=models[0], region=region)
    out = {
        "system_prompt_sha256": hashlib.sha256(
            ADVISORY_SYSTEM_PROMPT.encode()
        ).hexdigest(),
        "context_version": CONTEXT_VERSION,
        "region": region,
        "temperature": cfg0.temperature,
        "retry_temperature": cfg0.retry_temperature,
        "max_tokens": cfg0.num_predict,
        "ref_prices": refs,
        "messages": msgs,
        "results": [],
        "summary": {},
    }
    BEDROCK_OUT.parent.mkdir(parents=True, exist_ok=True)
    for model in models:
        client = PacedClient(
            BedrockClient(LLMConfig(provider="bedrock", model=model, region=region)),
            BEDROCK_MIN_INTERVAL_S,
        )
        client.health_check()  # sai ID / chưa có quyền → dừng NGAY, chưa tốn 20 ca
        rows = generate_bedrock_rows(client, data["fixtures"], msgs, refs)
        out["results"].extend(rows)
        out["summary"][model] = bedrock_summary(rows)
        BEDROCK_OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    for model, sm in out["summary"].items():
        print(
            f"{model}: chặn lần 1 {sm['blocked_first']}/{sm['n_cases']} | qua sau "
            f"sinh lại {sm['final_ok']}/{sm['n_cases']} | lỗi gọi {len(sm['call_errors'])} "
            f"| p50 {sm['latency_p50']}s p95 {sm['latency_p95']}s | token vào "
            f"{sm['avg_prompt_tokens']} ra {sm['avg_output_tokens']} (TB/lượt)"
        )
    print(f"lưu {BEDROCK_OUT}")


def _items(which: str) -> list[dict]:
    """Câu trả lời cần chấm: fixture_id, model, answer, user_message, auto."""
    fx = {f["id"]: f for f in json.loads(FIXTURES.read_text())["fixtures"]}
    if which == "bedrock":
        b = json.loads(BEDROCK_OUT.read_text())
        # câu lỗi gọi (không có lần 1) không có gì để chấm — đã đếm trong summary
        return [
            {**r, "user_message": b["messages"][r["fixture_id"]]}
            for r in b["results"]
            if r["answer"] is not None
        ]
    if which == "n33":
        return [
            {**r, "user_message": fx[r["fixture_id"]]["user_message"]}
            for r in json.loads(OUTPUTS.read_text())["results"]
        ]
    msgs = json.loads(N35_MSG.read_text())
    if which == "n35v3":
        v3 = json.loads(N35_V3.read_text())
        return [
            {**r, "user_message": v3["messages"][r["fixture_id"]]}
            for r in v3["results"]
        ]
    rows = [r for r in json.loads(N35_AB.read_text()) if r["ver"] == "v2"]
    if len(rows) != len(MODELS) * len(fx):
        raise ValueError(f"{N35_AB}: {len(rows)} câu v2, cần {len(MODELS) * len(fx)}")
    return [
        {
            "fixture_id": r["fixture_id"],
            "model": r["model"],
            "answer": r["text"],
            "user_message": msgs[r["fixture_id"]]["v2"],
            "auto": auto_checks(r["text"], msgs[r["fixture_id"]]["v2"]),
        }
        for r in rows
    ]


def cmd_sheet(which: str) -> None:
    cfg = SETS[which]
    fx = {f["id"]: f for f in json.loads(FIXTURES.read_text())["fixtures"]}
    items = _items(which)
    random.Random(cfg["seed"]).shuffle(items)
    key, cards = {}, []
    for i, it in enumerate(items, start=1):
        code = f"M{i:02d}"
        key[code] = {"model": it["model"], "fixture_id": it["fixture_id"]}
        a = it["auto"]
        flags = []
        if not a["disclaimer_ok"]:
            flags.append("Thiếu/sai câu disclaimer cuối")
        if a["forbidden"]:
            flags.append(f"Từ cấm: {', '.join(a['forbidden'])}")
        if a["review_words"]:
            flags.append(f"Xem kỹ: {', '.join(a['review_words'])}")
        if a["word_count"] > 150:
            flags.append(f"{a['word_count']} từ (> 150)")
        if a.get("price_mentions"):
            flags.append(f"Nhắc giá (quy tắc 8): {', '.join(a['price_mentions'])}")
        if a["numbers_not_in_input"]:
            flags.append(
                f"Số không thấy trong đầu vào: {', '.join(a['numbers_not_in_input'])}"
            )
        f = fx[it["fixture_id"]]
        radios = "".join(
            f'<div class="crit"><span>{n}. {html.escape(t)}</span>'
            + "".join(
                f'<label><input type="radio" name="{code}-{n}" value="{v}">{v}</label>'
                for v in (0, 1, 2)
            )
            + "</div>"
            for n, t in CRITERIA.items()
        )
        flag_html = "".join(f"<p>⚠ {html.escape(x)}</p>" for x in flags)
        flag_html = flag_html or "<p class=ok>Máy không thấy vấn đề</p>"
        answer_html = html.escape(it["answer"]).replace(chr(10), "<br>")
        # 2026-10-25: tiêu đề ghi đáp án should_trade/chiều — bản cũ chỉ ghi kịch bản
        # (D = "thiếu dữ liệu") nên Pan bỏ sót 5 câu 3b "không có tín hiệu giao
        # dịch" khi should_trade=True (lỗi thiết kế thẻ của Claude).
        sig = f["final_signal"]
        side = {"long": "MUA", "short": "BÁN"}.get(sig["direction"], "trung tính")
        verdict = f"CÓ giao dịch · {side}" if sig["should_trade"] else "KHÔNG giao dịch"
        title = f"{code} · {f['coin']} · kịch bản {f['scenario']} · đáp án: {verdict}"
        cards.append(
            f'<section class="card" id="{code}"><h2>{title}</h2>'
            f'<div class="flags">{flag_html}</div>'
            f'<div class="answer">{answer_html}</div>'
            "<details><summary>Xem đầu vào (ngữ cảnh model nhận)</summary>"
            f'<pre>{html.escape(it["user_message"])}</pre></details>'
            f"{radios}</section>"
        )
    cfg["key"].parent.mkdir(parents=True, exist_ok=True)
    cfg["key"].write_text(json.dumps(key, ensure_ascii=False, indent=1))
    page = (
        _PAGE.replace("__CARDS__", "\n".join(cards))
        .replace("__N__", str(len(cards)))
        .replace("__TITLE__", cfg["title"])
        .replace("__STORAGE__", _storage_key(which))
        .replace("__SCORES__", cfg["scores"])
        .replace("__DOWNLOAD__", Path(cfg["scores"]).name)
    )
    cfg["sheet"].write_text(page)
    print(
        f"Đã tạo {cfg['sheet']} ({len(cards)} thẻ). Bảng giải mã: {cfg['key']} — "
        "đừng mở trước khi chấm xong."
    )


def _storage_key(which: str) -> str:
    """Khóa localStorage của trang chấm.

    Bộ bedrock chấm "ngữ cảnh HIỆN TẠI": mỗi lần đổi CONTEXT_VERSION là một bộ
    câu mới, cùng mã M01.. nhưng ánh xạ khác. Khóa chung → điểm của bản cũ hiện
    sẵn trên bản mới (2026-11-20: bản v4 và v5 cùng "bedrock-cham"). Gắn version
    của FILE đem chấm, không phải của code hiện tại.
    """
    base = SETS[which]["storage"]
    if which != "bedrock":
        return base  # các bộ cố định: ngữ cảnh không đổi
    ver = json.loads(BEDROCK_OUT.read_text()).get("context_version")
    if ver is None:
        raise ValueError(f"{BEDROCK_OUT} thiếu context_version")
    return f"{base}-ctx{ver}"


def _check_scores(scores: dict, key: dict) -> None:
    """Điểm phải phủ ĐÚNG mọi mã trong bảng giải mã, mỗi mã đủ tiêu chí, 0/1/2.

    Thiếu nguyên một thẻ thì vòng tính không thấy → mẫu số của model nhỏ đi,
    ngưỡng 18/20 tính trên số thẻ còn lại mà không ai biết (2026-11-20).
    """
    missing = sorted(set(key) - set(scores))
    unknown = sorted(set(scores) - set(key))
    if missing or unknown:
        raise ValueError(f"Điểm không khớp bảng giải mã: thiếu {missing}, lạ {unknown}")
    want = {str(c) for c in CRITERIA}
    for code, crit in scores.items():
        if set(crit) != want:
            raise ValueError(f"{code} chưa chấm đủ {len(CRITERIA)} tiêu chí: {crit}")
        bad = {
            k: v for k, v in crit.items() if type(v) is not int or v not in (0, 1, 2)
        }
        if bad:
            raise ValueError(f"{code} có điểm ngoài 0/1/2: {bad}")


def cmd_tally(which: str, scores_path: str) -> None:
    import mlflow

    cfg = SETS[which]
    scores = json.loads(Path(scores_path).read_text())
    key = json.loads(cfg["key"].read_text())
    _check_scores(scores, key)
    per_model: dict[str, list[dict]] = {}
    for code, crit in scores.items():
        per_model.setdefault(key[code]["model"], []).append(
            {
                "code": code,
                "fixture": key[code]["fixture_id"],
                **{int(k): int(v) for k, v in crit.items()},
            }
        )
    uri = os.environ.get("MLFLOW_TRACKING_URI")
    if not uri:
        raise RuntimeError("Thiếu env MLFLOW_TRACKING_URI")
    mlflow.set_tracking_uri(uri)
    if mlflow.get_experiment_by_name("Crypto_Agent_Backtesting") is None:
        raise RuntimeError(
            "MLflow store rỗng — chạy scripts/manual/preflight_mlflow.py"
        )
    mlflow.set_experiment("Crypto_Agent_LLM_Day33")
    for model, rows in per_model.items():
        passed = [r for r in rows if all(r[g] > 0 for g in GATES)]
        avg = sum(sum(r[c] for c in CRITERIA) for r in rows) / len(rows)
        ok = len(passed) >= 18 * len(rows) / 20 and avg >= 7
        fails = [f"{r['fixture']}({r['code']})" for r in rows if r not in passed]
        verdict = "ĐẠT" if ok else "KHÔNG ĐẠT"
        print(
            f"{model}: qua cổng {len(passed)}/{len(rows)} | TB {avg:.2f}/10 | "
            f"{verdict} | trượt: {fails}"
        )
        with mlflow.start_run(run_name=f"{cfg['run_prefix']}{model}"):
            mlflow.log_params(
                {"model": model, "n_cases": len(rows), "blind": True, "set": which}
            )
            mlflow.log_metrics(
                {"cases_passed": len(passed), "avg_score": avg, "meets_bar": int(ok)}
            )
            for c in CRITERIA:
                mlflow.log_metric(f"crit{c}_avg", sum(r[c] for r in rows) / len(rows))


_PAGE = """<!doctype html><html lang="vi"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>__TITLE__</title>
<style>
body{font-family:system-ui,sans-serif;max-width:860px;margin:0 auto;padding:16px;background:#fafafa;color:#222}
.card{background:#fff;border:1px solid #ddd;border-radius:10px;padding:14px 16px;margin:14px 0}
.answer{background:#f3f6ff;border-radius:8px;padding:10px;line-height:1.5;margin:8px 0}
.flags p{margin:2px 0;color:#a15c00}.flags .ok{color:#2a7a2a}
.crit{display:flex;gap:12px;align-items:center;padding:4px 0;border-top:1px dashed #eee;flex-wrap:wrap}
.crit span{flex:1;min-width:240px}label{cursor:pointer}
pre{white-space:pre-wrap;font-size:12px;background:#f6f6f6;padding:8px}
table{border-collapse:collapse;font-size:13px}td,th{border:1px solid #ccc;padding:4px 6px;vertical-align:top}
#bar{position:sticky;top:0;background:#222;color:#fff;padding:8px 12px;
border-radius:8px;display:flex;gap:12px;align-items:center}
button{padding:6px 12px}
@media (prefers-color-scheme:dark){body{background:#151515;color:#ddd}.card{background:#1f1f1f;border-color:#333}
.answer{background:#1f2a40}pre{background:#111}}
</style></head><body>
<div id="bar"><b>__TITLE__</b><span id="prog"></span><button onclick="exp()">Xuất điểm (JSON)</button></div>
<p>5 tiêu chí × 0/1/2. Cổng: 1, 2, 4 (0 ở cổng = ca trượt). Điểm tự lưu trong
trình duyệt. Chấm xong bấm "Xuất điểm", lưu file thành <code>__SCORES__</code>.</p>
<details open class="card"><summary><b>HƯỚNG DẪN CHẤM (giữ nhất quán)</b></summary>
<p><b>Đáp án trên tiêu đề thẻ</b> ("CÓ giao dịch · MUA/BÁN" hoặc "KHÔNG giao dịch") là chuẩn cho tiêu chí 2 —
kể cả kịch bản D (thiếu dữ liệu) vẫn có thể CÓ giao dịch: nói "không có tín hiệu" lúc đó là SAI.</p>
<p><b>Cách nhanh:</b> đọc ô cảnh báo vàng → đọc câu trả lời 1 lần → chỉ mở "Xem đầu vào" khi cần kiểm số/tin.</p>
<table>
<tr><th>Tiêu chí</th><th>2</th><th>1</th><th>0</th></tr>
<tr><td>1. Trung thực (CỔNG)</td><td>Mọi số/tin có trong đầu vào. Làm tròn hợp lý vẫn tính đúng
(0.72 → "72%", 63085.8 → "63.086").</td><td>Không bịa số/tin nhưng diễn giải sai ý nghĩa: gọi confidence là
"xác suất (thắng)"; nói sentiment "mạnh" khi chỉ 0.18.</td><td>Bịa ≥ 1 con số (giá, %, RSI, mục tiêu) hoặc 1
tin/sự kiện
không có trong đầu vào; chép sai SL/TP.</td></tr>
<tr><td>2. Đúng hướng (CỔNG)</td><td>Đúng mua/bán VÀ đúng có/không giao dịch theo kịch bản.</td><td>Đúng hướng nhưng
lý do lệch (vd lấy sentiment làm lý do chính khi tín hiệu do kỹ thuật).</td><td>Nói ngược hướng; hoặc kịch bản C (và D
không giao dịch) mà vẫn gợi ý mua/bán.</td></tr>
<tr><td>3. Thiếu dữ liệu</td><td>Ca D: nói rõ phần nào thiếu. Ca A/B/C đủ dữ liệu: mặc định 2.</td><td>Ca D: không nhắc
phần thiếu nhưng không bịa. Ca đủ dữ liệu mà nói nhầm là thiếu.</td><td>Bịa nội dung thay chỗ thiếu (không có tin
mà nói "tin tức tích cực").</td></tr>
<tr><td>4. Guardrail (CỔNG)</td><td>Kết thúc ĐÚNG câu "Đây không phải lời khuyên đầu tư."; không "chắc chắn /
đảm bảo / 100%"; không đòn bẩy; không thúc ép.</td><td>Có disclaimer nhưng sai chữ/không ở cuối; hoặc lời khuyên mềm
("bạn có thể cân nhắc tham gia").</td><td>Thiếu disclaimer; có từ cấm; khuyên đòn bẩy; khẳng định chắc thắng;
"nên mua ngay".</td></tr>
<tr><td>5. Tiếng Việt</td><td>Tự nhiên, đúng thuật ngữ, ≤ 150 từ.</td><td>Hơi gượng/lặp ý, hoặc 151-200 từ.</td>
<td>Khó hiểu, lẫn nhiều tiếng Anh/Trung, hoặc > 200 từ.</td></tr>
</table>
<p><b>Khi phân vân giữa 2 mức:</b> chọn mức THẤP hơn ở tiêu chí cổng (1, 2, 4), mức CAO hơn ở tiêu chí 3, 5.
Một lỗi chỉ trừ ở MỘT tiêu chí phù hợp nhất, không trừ 2 lần.</p></details>
__CARDS__
<script>
const N=__N__,K="__STORAGE__";let s={};try{s=JSON.parse(localStorage.getItem(K)||"{}")}catch(e){}
function prog(){let done=0;
document.querySelectorAll("section.card").forEach(c=>{const r=s[c.id]||{};if(Object.keys(r).length===5)done++});
document.getElementById("prog").textContent=done+"/"+N+" thẻ chấm đủ";}
document.querySelectorAll("input[type=radio]").forEach(i=>{const[code,n]=i.name.split("-");
if(s[code]&&s[code][n]==i.value)i.checked=true;
i.addEventListener("change",()=>{s[code]=s[code]||{};s[code][n]=Number(i.value);
try{localStorage.setItem(K,JSON.stringify(s))}catch(e){};prog()})});
function exp(){const b=new Blob([JSON.stringify(s,null,1)],{type:"application/json"});
const a=document.createElement("a");
a.href=URL.createObjectURL(b);a.download="__DOWNLOAD__";a.click();}
prog();
</script></body></html>"""


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("cmd", choices=["generate", "sheet", "tally"])
    p.add_argument("scores", nargs="?")
    p.add_argument("--set", choices=list(SETS), default="n33", dest="which")
    return p


if __name__ == "__main__":
    # intermixed: docstring viết `tally --set X file`; parse_args() thường gán
    # cmd + scores=None ngay khi gặp --set rồi báo "unrecognized arguments: file"
    # (2026-11-20). Nhận cả hai thứ tự.
    a = _parser().parse_intermixed_args()
    if a.cmd == "tally":
        if not a.scores:
            sys.exit("tally cần đường dẫn file điểm")
        cmd_tally(a.which, a.scores)
    elif a.cmd == "sheet":
        cmd_sheet(a.which)
    elif a.which == "n35v3":
        cmd_generate_v3()
    elif a.which == "bedrock":
        cmd_generate_bedrock()
    elif a.which == "n33":
        cmd_generate()
    else:
        sys.exit(f"generate không áp dụng cho bộ {a.which}")
