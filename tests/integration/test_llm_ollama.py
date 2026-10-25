"""
tests/integration/test_llm_ollama.py

Gọi Ollama THẬT qua agent/llm_config.py. Skip (có lý do) khi không có
server — CI chưa có Ollama. Dùng qwen2.5:3b cho nhanh (~1,5 s/lần trên GPU).

Chạy từ WSL: OLLAMA_BASE_URL=http://localhost:11434 pytest tests/integration/test_llm_ollama.py
"""

import os

import pytest
import requests

from agent.llm_config import LLMConfig, LLMConfigError, OllamaClient

BASE_URL = os.environ.get("OLLAMA_TEST_URL", "http://localhost:11434")
MODEL = "qwen2.5:3b"


def _models() -> list[str]:
    try:
        return [
            m["name"]
            for m in requests.get(f"{BASE_URL}/api/tags", timeout=3).json()["models"]
        ]
    except requests.RequestException:
        return []


pytestmark = pytest.mark.skipif(
    MODEL not in _models(), reason=f"Không có Ollama với {MODEL} ở {BASE_URL}"
)


def _client(model: str = MODEL) -> OllamaClient:
    return OllamaClient(LLMConfig(provider="ollama", model=model, base_url=BASE_URL))


def test_health_check_tra_noi_dung():
    res = _client().health_check()
    assert res.text
    assert res.prompt_tokens > 0 and res.output_tokens > 0


def test_model_khong_ton_tai_thi_loi_ro():
    with pytest.raises(requests.HTTPError):
        _client("model-khong-ton-tai:1b").health_check()


def test_client_sai_provider_raise():
    with pytest.raises(LLMConfigError):
        OllamaClient(LLMConfig(provider="bedrock", model=MODEL, base_url=BASE_URL))
