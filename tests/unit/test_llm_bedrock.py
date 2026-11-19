"""
tests/unit/test_llm_bedrock.py

agent/llm_config.BedrockClient không cần mạng/credential: client boto3 THẬT +
botocore.stub.Stubber. Stubber kiểm tham số gửi đi theo schema thật của
bedrock-runtime (botocore 1.43.124) → sai tên field / sai kiểu là test đỏ.
Phần gọi Bedrock thật: script đánh giá 3 model (cần khóa IAM của Pan).
"""

import boto3
import pytest
from botocore.stub import Stubber

from agent.advisory import explain_message
from agent.llm_config import (
    BedrockClient,
    LLMCallError,
    LLMConfig,
    LLMConfigError,
    OllamaClient,
    get_llm_client,
)

MODEL = "apac.amazon.nova-micro-v1:0"
CFG = LLMConfig(provider="bedrock", model=MODEL, region="ap-southeast-1")
SYSTEM = "Bạn là trợ lý."
USER = "Giải thích tín hiệu."


@pytest.fixture
def stubbed():
    raw = boto3.client(
        "bedrock-runtime",
        region_name="ap-southeast-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
    )
    with Stubber(raw) as stub:
        yield BedrockClient(CFG, boto_client=raw), stub
        stub.assert_no_pending_responses()


def _request(temperature: float) -> dict:
    return {
        "modelId": MODEL,
        "system": [{"text": SYSTEM}],
        "messages": [{"role": "user", "content": [{"text": USER}]}],
        "inferenceConfig": {"maxTokens": 450, "temperature": temperature},
    }


def _response(text: str, stop: str = "end_turn") -> dict:
    return {
        "output": {"message": {"role": "assistant", "content": [{"text": text}]}},
        "stopReason": stop,
        "usage": {"inputTokens": 1398, "outputTokens": 95, "totalTokens": 1493},
        "metrics": {"latencyMs": 812},
    }


def test_request_dung_schema_va_doc_ket_qua(stubbed):
    client, stub = stubbed
    stub.add_response("converse", _response("  Tín hiệu trung tính.  "), _request(0.1))
    res = client.chat(SYSTEM, USER)
    assert (res.text, res.model, res.prompt_tokens, res.output_tokens) == (
        "Tín hiệu trung tính.",
        MODEL,
        1398,
        95,
    )
    assert res.latency_s >= 0


def test_seed_mac_dinh_dung_temperature_goc(stubbed):
    client, stub = stubbed
    stub.add_response("converse", _response("ok"), _request(0.1))
    client.chat(SYSTEM, USER, seed=CFG.seed)


def test_sinh_lai_seed_khac_thi_doi_temperature(stubbed):
    # explain_message lần 2 truyền seed = cfg.seed + 1; Bedrock không có seed
    client, stub = stubbed
    stub.add_response("converse", _response("ok"), _request(CFG.retry_temperature))
    client.chat(SYSTEM, USER, seed=CFG.seed + 1)


@pytest.mark.parametrize(
    "stop", ["max_tokens", "content_filtered", "guardrail_intervened"]
)
def test_dung_khong_phai_end_turn_thi_raise(stubbed, stop):
    client, stub = stubbed
    stub.add_response("converse", _response("câu bị cắt giữa", stop), _request(0.1))
    with pytest.raises(LLMCallError, match=stop):
        client.chat(SYSTEM, USER)


def test_noi_dung_rong_thi_raise(stubbed):
    client, stub = stubbed
    stub.add_response("converse", _response("   "), _request(0.1))
    with pytest.raises(RuntimeError, match="rỗng"):
        client.chat(SYSTEM, USER)


def test_loi_dich_vu_boc_thanh_llm_call_error(stubbed):
    client, stub = stubbed
    stub.add_client_error(
        "converse",
        service_error_code="AccessDeniedException",
        service_message="not authorized",
        http_status_code=403,
        expected_params=_request(0.1),
    )
    with pytest.raises(LLMCallError, match="AccessDeniedException"):
        client.chat(SYSTEM, USER)


def test_mat_quyen_giua_chung_thi_advisory_ghi_llm_error(stubbed):
    # Tiêu chí MVP #3 trên AWS: gỡ policy Bedrock khỏi IAM role → llm_error,
    # explain_message KHÔNG raise (task không đỏ, tín hiệu đã ghi trước đó).
    client, stub = stubbed
    stub.add_client_error(
        "converse",
        service_error_code="AccessDeniedException",
        service_message="not authorized",
        http_status_code=403,
    )
    r = explain_message(
        client, "BTCUSDT", USER, should_trade=False, direction="neutral", ref_price=None
    )
    assert (r.status, r.body, r.model, r.attempts) == ("llm_error", None, MODEL, 1)
    assert "LLMCallError" in r.error


def test_cau_hinh_sai_provider_hoac_thieu_region():
    with pytest.raises(LLMConfigError, match="provider"):
        BedrockClient(LLMConfig(provider="ollama", model=MODEL, base_url="http://x"))
    with pytest.raises(LLMConfigError, match="region"):
        BedrockClient(LLMConfig(provider="bedrock", model=MODEL))
    with pytest.raises(LLMConfigError, match="base_url"):
        OllamaClient(LLMConfig(provider="ollama", model="qwen2.5:3b"))


def test_khong_co_credential_thi_raise_khi_tao_client(monkeypatch, tmp_path):
    for name in (
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_PROFILE",
        "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
        "AWS_CONTAINER_CREDENTIALS_FULL_URI",
        "AWS_WEB_IDENTITY_TOKEN_FILE",
    ):
        monkeypatch.delenv(name, raising=False)
    # không đọc ~/.aws của máy chạy test; không gọi metadata EC2 (ngoài EC2 thì treo chờ timeout)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "credentials"))
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "config"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    with pytest.raises(LLMConfigError, match="credential"):
        BedrockClient(CFG)


def test_get_llm_client_chon_dung_lop(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    assert isinstance(get_llm_client(CFG), BedrockClient)
    ollama = LLMConfig(provider="ollama", model="qwen2.5:3b", base_url="http://x")
    assert isinstance(get_llm_client(ollama), OllamaClient)
