"""
tests/unit/test_run_n33_quality.py

3 chốt cho script chấm mù (2026-11-20, sau buổi chấm Bedrock v5):
- tally phải raise khi file điểm thiếu/thừa NGUYÊN một thẻ (trước: bỏ qua im
  lặng → mẫu số của model nhỏ đi, ngưỡng 18/20 tính sai);
- khóa localStorage của bộ bedrock gắn context_version của file đem chấm
  (trước: v4 và v5 cùng "bedrock-cham" → điểm bản cũ hiện sẵn trên bản mới);
- CLI nhận `tally --set X file` (cách docstring viết) lẫn `tally file --set X`.
"""

import json

import pytest

from scripts.manual import run_n33_quality as q

KEY = {
    "M01": {"model": "a", "fixture_id": "BTC-A"},
    "M02": {"model": "b", "fixture_id": "BTC-A"},
}


def _full(v: int = 2) -> dict:
    return {str(c): v for c in q.CRITERIA}


def test_check_scores_du_the_khong_raise():
    q._check_scores({"M01": _full(), "M02": _full(0)}, KEY)


def test_check_scores_thieu_nguyen_the_raise():
    with pytest.raises(ValueError, match=r"thiếu \['M02'\]"):
        q._check_scores({"M01": _full()}, KEY)


def test_check_scores_ma_la_raise():
    with pytest.raises(ValueError, match=r"lạ \['M99'\]"):
        q._check_scores({"M01": _full(), "M02": _full(), "M99": _full()}, KEY)


def test_check_scores_thieu_tieu_chi_raise():
    partial = _full()
    del partial["3"]
    with pytest.raises(ValueError, match="chưa chấm đủ"):
        q._check_scores({"M01": _full(), "M02": partial}, KEY)


@pytest.mark.parametrize("bad", [3, -1, True, "2", 1.5])
def test_check_scores_diem_ngoai_0_1_2_raise(bad):
    crit = _full()
    crit["1"] = bad
    with pytest.raises(ValueError, match="ngoài 0/1/2"):
        q._check_scores({"M01": _full(), "M02": crit}, KEY)


def test_storage_key_bedrock_theo_context_version(tmp_path, monkeypatch):
    out = tmp_path / "quality_bedrock.json"
    monkeypatch.setattr(q, "BEDROCK_OUT", out)
    out.write_text(json.dumps({"context_version": 4}))
    v4 = q._storage_key("bedrock")
    out.write_text(json.dumps({"context_version": 5}))
    v5 = q._storage_key("bedrock")
    assert v5 == "bedrock-cham-ctx5"
    assert v4 != v5


def test_storage_key_bedrock_thieu_version_raise(tmp_path, monkeypatch):
    out = tmp_path / "quality_bedrock.json"
    out.write_text(json.dumps({"results": []}))
    monkeypatch.setattr(q, "BEDROCK_OUT", out)
    with pytest.raises(ValueError, match="context_version"):
        q._storage_key("bedrock")


def test_storage_key_bo_co_dinh_giu_nguyen():
    # bộ đã chấm xong: đổi khóa = mất điểm đang lưu trong trình duyệt
    assert q._storage_key("n33") == "n33-cham"
    assert q._storage_key("n35v3") == "n35v3-cham"


@pytest.mark.parametrize(
    "argv",
    [
        ["tally", "--set", "bedrock", "diem.json"],  # thứ tự docstring viết
        ["tally", "diem.json", "--set", "bedrock"],
    ],
)
def test_parser_nhan_ca_hai_thu_tu(argv):
    a = q._parser().parse_intermixed_args(argv)
    assert (a.cmd, a.scores, a.which) == ("tally", "diem.json", "bedrock")


def test_parse_args_thuong_hong_voi_thu_tu_docstring():
    # Lý do phải dùng parse_intermixed_args: parse_args() báo
    # "unrecognized arguments: diem.json" (argparse exit 2).
    with pytest.raises(SystemExit):
        q._parser().parse_args(["tally", "--set", "bedrock", "diem.json"])
