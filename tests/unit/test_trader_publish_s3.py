"""
tests/unit/test_trader_publish_s3.py — đẩy status.json lên S3 (file 19 D5).

Client S3 là boto3 THẬT, chặn mạng bằng botocore Stubber (không gọi AWS):
kiểm đúng tham số put_object, đếm lỗi liên tiếp, và dạng STATUS_S3_URI.
"""

import json
import logging

import boto3
import pytest
from botocore.stub import Stubber

from tests.unit.test_trader_publish import _ok_status
from trader import publish as P

URI = "s3://crypto-agent-status-test/live/status.json"
LOG = logging.getLogger("test_publish_s3")


def _client():
    return boto3.client(
        "s3",
        region_name="ap-southeast-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
    )


def _put_params(body):
    return {
        "Bucket": "crypto-agent-status-test",
        "Key": "live/status.json",
        "Body": body,
        "ContentType": "application/json; charset=utf-8",
        "CacheControl": f"max-age={P.CACHE_S}",
    }


@pytest.mark.parametrize(
    "uri, expect",
    [
        (URI, ("crypto-agent-status-test", "live/status.json")),
        ("s3://b-1.x/status.json", ("b-1.x", "status.json")),
    ],
)
def test_parse_s3_uri_hop_le(uri, expect):
    assert P.parse_s3_uri(uri) == expect


@pytest.mark.parametrize(
    "uri",
    [
        "",
        None,
        "s3://bucket",  # thiếu key
        "s3://bucket/",  # key rỗng
        "s3://bucket/status.txt",  # không phải .json
        "https://bucket.s3.amazonaws.com/status.json",
        "s3://Bucket_Hoa/status.json",  # tên bucket sai luật
        "s3://bucket/a b.json",  # khoảng trắng
    ],
)
def test_parse_s3_uri_sai_dang_thi_raise(uri):
    with pytest.raises(ValueError, match="STATUS_S3_URI"):
        P.parse_s3_uri(uri)


def test_status_bytes_cung_noi_dung_file_local(tmp_path):
    st = _ok_status()
    body = P.write_local(tmp_path / "status.json", st)
    assert body == (tmp_path / "status.json").read_bytes() == P.status_bytes(st)
    assert json.loads(body) == st


def test_status_bytes_kiem_schema_truoc():
    bad = _ok_status()
    bad.pop("timeline")
    with pytest.raises(P.StatusSchemaError):
        P.status_bytes(bad)


def test_put_dung_tham_so():
    c = _client()
    body = P.status_bytes(_ok_status())
    with Stubber(c) as stub:
        stub.add_response("put_object", {}, _put_params(body))
        up = P.S3Uploader(c, URI, LOG)
        assert up.put(body) is True
        stub.assert_no_pending_responses()
    assert up.failures == 0


def test_loi_lien_tiep_toi_nguong_thi_raise_thanh_cong_thi_dem_lai():
    c = _client()
    body = b"{}"
    with Stubber(c) as stub:
        up = P.S3Uploader(c, URI, LOG, max_failures=3)
        # 2 lỗi → chưa raise; 1 thành công → đếm lại 0
        for _ in range(2):
            stub.add_client_error("put_object", "InternalError", http_status_code=500)
        stub.add_response("put_object", {}, _put_params(body))
        assert up.put(body) is False and up.put(body) is False
        assert up.failures == 2
        assert up.put(body) is True and up.failures == 0
        # 3 lỗi LIÊN TIẾP → lần thứ 3 raise
        for _ in range(3):
            stub.add_client_error("put_object", "AccessDenied", http_status_code=403)
        assert up.put(body) is False and up.put(body) is False
        with pytest.raises(P.S3PublishError, match="3 lần"):
            up.put(body)
        stub.assert_no_pending_responses()


def test_uploader_tu_choi_uri_sai():
    with pytest.raises(ValueError, match="STATUS_S3_URI"):
        P.S3Uploader(_client(), "s3://bucket/status.txt", LOG)


def test_make_s3_uploader_thieu_region_thi_raise(monkeypatch):
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
    with pytest.raises(RuntimeError, match="AWS_DEFAULT_REGION"):
        P.make_s3_uploader(URI, LOG)
