"""
agent/llm_config.py

Ngày 33 — Cấu hình + client LLM cho advisory (tính trước theo lịch).

Vì sao không dùng LangChain ở đây: advisory chỉ cần 1 lời gọi chat/lần, không
có vòng tool. Client HTTP mỏng (`requests`, đã pin) không thêm phụ thuộc mới
vào 2 file requirements và image ARM. LangChain để dành cho ReAct (N36).

Cấu hình đọc từ env, BẮT BUỘC (thiếu là raise lúc load, không default):
  - LLM_PROVIDER: "ollama" (local/dev) hoặc "bedrock" (prod AWS, Pan chốt
    2026-10-25; Converse API, D-2026-11-19c).
  - LLM_MODEL: vd "qwen2.5:7b"; Bedrock là ID inference profile, vd
    "apac.amazon.nova-micro-v1:0".
  - OLLAMA_BASE_URL (khi provider=ollama): mỗi môi trường một giá trị —
    container "http://host.docker.internal:11434", WSL "http://localhost:11434"
    (đã kiểm cả hai, docs/GHI_CHU_NGAY33.md).
  - AWS_REGION (khi provider=bedrock): vd "ap-southeast-1" (D-2026-10-30a).
    Credential KHÔNG đọc ở đây: chuỗi mặc định của boto3 (IAM role trên EC2,
    AWS_ACCESS_KEY_ID/SECRET ở dev) — BedrockClient raise nếu không tìm thấy.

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

SUPPORTED_PROVIDERS = ("ollama", "bedrock")


class LLMConfigError(ValueError):
    """Cấu hình LLM thiếu hoặc sai."""


class ContextOverflowError(RuntimeError):
    """Prompt chạm num_ctx: Ollama đã/đang cắt bớt đầu vào mà không báo."""


class LLMCallError(RuntimeError):
    """
    Lời gọi LLM thất bại (mạng, quyền, quota, model lỗi, câu bị cắt). Là
    RuntimeError → advisory.explain_message ghi `llm_error`, tín hiệu vẫn còn.
    """


@dataclass(frozen=True)
class LLMConfig:
    provider: str
    model: str
    base_url: str = ""  # chỉ Ollama
    region: str = ""  # chỉ Bedrock
    timeout_s: float = 120.0
    num_ctx: int = 4096
    # 300 cắt ngang 3/20 câu của 7b ở N33 (mất câu disclaimer cuối) → 450.
    # Bedrock dùng làm maxTokens; tokenizer khác Qwen → đo lại ở bước đánh giá 3 model.
    num_predict: int = 450
    temperature: float = 0.1
    seed: int = 42
    keep_alive: str = "1h"
    # Bedrock không có seed: lần sinh lại sau vi phạm guardrail đổi temperature.
    # TẠM — chốt bằng tỉ lệ chặn lần 1 vs lần 2 ở bước đánh giá 3 model (luật 5).
    retry_temperature: float = 0.5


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
    if provider not in SUPPORTED_PROVIDERS:
        raise LLMConfigError(
            f"LLM_PROVIDER={provider!r} không hỗ trợ; chọn một trong {SUPPORTED_PROVIDERS}"
        )
    model = _require("LLM_MODEL")
    if provider == "bedrock":
        # Region tường minh, không dựa vào AWS_DEFAULT_REGION/~/.aws/config ngầm:
        # region quyết định model nào có và dữ liệu prompt đi đâu.
        return LLMConfig(provider=provider, model=model, region=_require("AWS_REGION"))
    return LLMConfig(
        provider=provider,
        model=model,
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
        if not cfg.base_url:
            raise LLMConfigError("OllamaClient thiếu base_url")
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


class BedrockClient:
    """
    Bedrock Converse API (D-2026-11-19c): một định dạng request cho mọi họ
    model (Nova, Claude). Cùng giao diện chat() → LLMResult với OllamaClient,
    khác ở 3 điểm:
      - KHÔNG có seed. explain_message sinh lại sau vi phạm guardrail bằng
        seed khác cfg.seed → ở đây hiểu là "lần sinh lại" và dùng
        retry_temperature (temperature 0.1 lặp lại gần như y hệt câu bị chặn).
      - Prompt quá dài bị TỪ CHỐI (ValidationException), không bị cắt im lặng
        như Ollama → không cần check_context.
      - stopReason ≠ "end_turn" (cắt ở maxTokens, bộ lọc nội dung, …) → raise:
        câu cụt mất câu miễn trừ cuối, guardrail không được nhận văn bản dở.
    Lỗi botocore → LLMCallError → advisory ghi llm_error, task không đỏ (tiêu
    chí MVP #3). Thiếu credential → raise khi TẠO client, không đợi lượt gọi.
    """

    def __init__(self, cfg: LLMConfig, boto_client=None):
        if cfg.provider != "bedrock":
            raise LLMConfigError(f"BedrockClient nhận provider={cfg.provider!r}")
        if not cfg.region:
            raise LLMConfigError("BedrockClient thiếu region (env AWS_REGION)")
        self.cfg = cfg
        if boto_client is None:
            # Import lười: llm_config vẫn import được ở môi trường không có boto3.
            import boto3
            from botocore.config import Config

            session = boto3.session.Session(region_name=cfg.region)
            if session.get_credentials() is None:
                raise LLMConfigError(
                    "Không tìm thấy credential AWS (EC2: IAM role; dev: "
                    "AWS_ACCESS_KEY_ID/AWS_SECRET_ACCESS_KEY)"
                )
            boto_client = session.client(
                "bedrock-runtime",
                config=Config(
                    connect_timeout=10,
                    read_timeout=cfg.timeout_s,
                    retries={"max_attempts": 3, "mode": "standard"},
                ),
            )
        self._client = boto_client

    def chat(self, system: str, user: str, seed: int | None = None) -> LLMResult:
        from botocore.exceptions import BotoCoreError, ClientError

        cfg = self.cfg
        regenerate = seed is not None and seed != cfg.seed
        t0 = time.perf_counter()
        try:
            resp = self._client.converse(
                modelId=cfg.model,
                system=[{"text": system}],
                messages=[{"role": "user", "content": [{"text": user}]}],
                inferenceConfig={
                    "maxTokens": cfg.num_predict,
                    "temperature": (
                        cfg.retry_temperature if regenerate else cfg.temperature
                    ),
                },
            )
        except (ClientError, BotoCoreError) as e:
            raise LLMCallError(f"Bedrock {cfg.model}: {type(e).__name__}: {e}") from e
        latency_s = time.perf_counter() - t0
        stop = resp["stopReason"]
        if stop != "end_turn":
            raise LLMCallError(
                f"Bedrock {cfg.model} dừng vì {stop!r}, không phải end_turn "
                f"(maxTokens={cfg.num_predict}, output {resp['usage']['outputTokens']} token)"
            )
        text = "".join(
            block.get("text", "") for block in resp["output"]["message"]["content"]
        ).strip()
        if not text:
            raise RuntimeError(f"LLM {cfg.model} trả nội dung rỗng")
        return LLMResult(
            text=text,
            model=cfg.model,
            prompt_tokens=int(resp["usage"]["inputTokens"]),
            output_tokens=int(resp["usage"]["outputTokens"]),
            latency_s=latency_s,
        )

    def health_check(self) -> LLMResult:
        """Gọi lúc khởi động: model ID sai / chưa bật quyền model lộ ngay."""
        return self.chat("Trả lời đúng một từ.", "Nói: ok")


def get_llm_client(cfg: LLMConfig | None = None) -> OllamaClient | BedrockClient:
    cfg = cfg or load_llm_config()
    if cfg.provider == "bedrock":
        return BedrockClient(cfg)
    return OllamaClient(cfg)
