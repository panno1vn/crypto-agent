"""
agent/llm_config.py

Ngày 33 — Cấu hình + client LLM cho advisory (tính trước theo lịch).

Vì sao không dùng LangChain ở đây: advisory chỉ cần 1 lời gọi chat/lần, không
có vòng tool. Client HTTP mỏng (`requests`, đã pin) không thêm phụ thuộc mới
vào 2 file requirements và image ARM. LangChain để dành cho ReAct (N36).

Cấu hình đọc từ env, BẮT BUỘC (thiếu là raise lúc load, không default):
  - LLM_PROVIDER: "ollama" (local/dev). "bedrock" (prod AWS, Pan chốt
    2026-10-25) chưa làm — raise rõ ràng, làm ở tuần 7.
  - LLM_MODEL: vd "qwen2.5:7b".
  - OLLAMA_BASE_URL (khi provider=ollama): mỗi môi trường một giá trị —
    container "http://host.docker.internal:11434", WSL "http://localhost:11434"
    (đã kiểm cả hai, docs/GHI_CHU_NGAY33.md).

Số đo dẫn tới các mặc định (MLflow Crypto_Agent_LLM_Day33, prompt 1398 token):
  - qwen2.5:7b GPU nóng p50 5,5 s, max 6,4 s; lạnh 34,6 s → timeout 120 s.
  - Ollama mặc định keep_alive 5 phút → chạy mỗi giờ là nạp lại model mỗi
    lần (lạnh 22-156 s) → keep_alive "1h".
  - Ollama CẮT BỚT prompt vượt num_ctx mà không báo lỗi → kiểm
    prompt_eval_count và raise ContextOverflowError.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass

import requests

SUPPORTED_PROVIDERS = ("ollama",)
PENDING_PROVIDERS = {
    "bedrock": "chưa làm — tuần 7, khi có tài khoản AWS (boto3 Converse)"
}


class LLMConfigError(ValueError):
    """Cấu hình LLM thiếu hoặc sai."""


class ContextOverflowError(RuntimeError):
    """Prompt chạm num_ctx: Ollama đã/đang cắt bớt đầu vào mà không báo."""


@dataclass(frozen=True)
class LLMConfig:
    provider: str
    model: str
    base_url: str
    timeout_s: float = 120.0
    num_ctx: int = 4096
    # 300 cắt ngang 3/20 câu của 7b ở N33 (mất câu disclaimer cuối) → 450.
    num_predict: int = 450
    temperature: float = 0.1
    seed: int = 42
    keep_alive: str = "1h"


@dataclass(frozen=True)
class LLMResult:
    text: str
    model: str
    prompt_tokens: int
    output_tokens: int
    latency_s: float


def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise LLMConfigError(f"Thiếu env {name}")
    return value


def load_llm_config() -> LLMConfig:
    provider = _require("LLM_PROVIDER").lower()
    if provider in PENDING_PROVIDERS:
        raise LLMConfigError(f"LLM_PROVIDER={provider}: {PENDING_PROVIDERS[provider]}")
    if provider not in SUPPORTED_PROVIDERS:
        raise LLMConfigError(
            f"LLM_PROVIDER={provider!r} không hỗ trợ; chọn một trong {SUPPORTED_PROVIDERS}"
        )
    return LLMConfig(
        provider=provider,
        model=_require("LLM_MODEL"),
        base_url=_require("OLLAMA_BASE_URL").rstrip("/"),
    )


def check_context(prompt_tokens: int, cfg: LLMConfig) -> None:
    """
    Raise nếu prompt chạm ngưỡng mà Ollama bắt đầu cắt (num_ctx − num_predict).
    Tách thành hàm thuần để test không cần server.
    """
    limit = cfg.num_ctx - cfg.num_predict
    if prompt_tokens >= limit:
        raise ContextOverflowError(
            f"Prompt {prompt_tokens} token ≥ num_ctx {cfg.num_ctx} − num_predict "
            f"{cfg.num_predict} = {limit}: Ollama cắt bớt đầu vào không báo. "
            "Giảm số/độ dài tin trong ngữ cảnh."
        )


class OllamaClient:
    def __init__(self, cfg: LLMConfig):
        if cfg.provider != "ollama":
            raise LLMConfigError(f"OllamaClient nhận provider={cfg.provider!r}")
        self.cfg = cfg

    def chat(self, system: str, user: str, seed: int | None = None) -> LLMResult:
        """
        seed=None → cfg.seed. Sinh lại sau vi phạm guardrail PHẢI đổi seed:
        temperature 0.1 + cùng seed cho ra gần như y hệt câu vừa bị chặn.
        """
        cfg = self.cfg
        t0 = time.perf_counter()
        resp = requests.post(
            f"{cfg.base_url}/api/chat",
            json={
                "model": cfg.model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "stream": False,
                "keep_alive": cfg.keep_alive,
                "options": {
                    "temperature": cfg.temperature,
                    "seed": cfg.seed if seed is None else seed,
                    "num_ctx": cfg.num_ctx,
                    "num_predict": cfg.num_predict,
                },
            },
            timeout=cfg.timeout_s,
        )
        resp.raise_for_status()
        body = resp.json()
        check_context(int(body["prompt_eval_count"]), cfg)
        text = body["message"]["content"].strip()
        if not text:
            raise RuntimeError(f"LLM {cfg.model} trả nội dung rỗng")
        return LLMResult(
            text=text,
            model=cfg.model,
            prompt_tokens=int(body["prompt_eval_count"]),
            output_tokens=int(body["eval_count"]),
            latency_s=time.perf_counter() - t0,
        )

    def health_check(self) -> LLMResult:
        """Gọi lúc khởi động: cấu hình sai (URL, tên model) lộ ngay, không đợi tới advisory đầu."""
        return self.chat("Trả lời đúng một từ.", "Nói: ok")


def get_llm_client(cfg: LLMConfig | None = None) -> OllamaClient:
    cfg = cfg or load_llm_config()
    return OllamaClient(cfg)
