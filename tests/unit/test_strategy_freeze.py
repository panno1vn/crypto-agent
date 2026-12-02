"""
agent/strategy_freeze.py: code hiện tại phải khớp snapshot version mới nhất;
vân tay bỏ qua comment/docstring/định dạng nhưng bắt mọi đổi logic.
"""

import json

import pytest

from agent import strategy_freeze as sf

BASE = '''
"""docstring module"""
import math

THRESHOLD = 0.65  # ngưỡng


def helper(x):
    """docstring hàm"""
    return x * 2


def decide(x):
    return helper(x) > THRESHOLD


def unrelated():
    return "explain"
'''


def reader(src: str):
    return lambda path: src


def fp(unit: str, src: str) -> str:
    return sf.fingerprint(unit, reader(src))


def test_code_hien_tai_khop_snapshot_moi_nhat():
    bad = sf.diff()
    assert bad == [], (
        f"Logic chiến lược lệch snapshot {sf.latest_version()}: {bad}. Đổi chiến "
        "lược → version mới (python -m agent.strategy_freeze snapshot vX.Y); "
        "không đổi hành vi → ghi đè kèm --reason."
    )


def test_snapshot_v1_0_ghim_dung_so_don_vi_frozen():
    data = sf.load_snapshot("v1.0")
    # commit chạy trên server lúc chốt (tag v1.0-dev-20261123); ghi 4545545 trước khi
    # lịch sử được viết lại ở B8 (2026-12-02), cùng cây code
    assert data["ref"] == "1e449c8"
    assert set(data["units"]) == set(sf.FROZEN)


@pytest.mark.parametrize(
    "edit",
    [
        lambda s: s.replace("# ngưỡng", "# comment khác"),
        lambda s: s.replace('"""docstring hàm"""', '"""docstring đã sửa"""'),
        lambda s: s.replace('"""docstring module"""\n', ""),
        lambda s: s.replace("return x * 2", "return (\n        x * 2\n    )"),
    ],
    ids=["comment", "docstring_ham", "bo_docstring_module", "dinh_dang"],
)
def test_khong_doi_hanh_vi_thi_van_tay_giu_nguyen(edit):
    assert fp("m.py", edit(BASE)) == fp("m.py", BASE)


@pytest.mark.parametrize(
    "edit",
    [
        lambda s: s.replace("THRESHOLD = 0.65", "THRESHOLD = 0.6"),
        lambda s: s.replace("x * 2", "x * 3"),
        lambda s: s.replace("> THRESHOLD", ">= THRESHOLD"),
    ],
    ids=["hang_so", "bieu_thuc", "toan_tu"],
)
def test_doi_logic_thi_van_tay_doi(edit):
    assert fp("m.py", edit(BASE)) != fp("m.py", BASE)


def test_khoa_theo_ten_keo_theo_ten_cung_file_dung_toi():
    unit = "m.py::decide"
    # decide dùng helper + THRESHOLD → đổi chúng là đổi vân tay
    assert fp(unit, BASE.replace("x * 2", "x * 3")) != fp(unit, BASE)
    assert fp(unit, BASE.replace("0.65", "0.7")) != fp(unit, BASE)
    # unrelated không nằm trong bao đóng của decide
    assert fp(unit, BASE.replace('"explain"', '"khac"')) == fp(unit, BASE)


def test_ten_khong_ton_tai_thi_raise():
    with pytest.raises(sf.StrategyFreezeError, match="không có tên top-level"):
        fp("m.py::khong_co", BASE)


def test_bo_mot_don_vi_khoi_frozen_bi_bat(monkeypatch):
    removed = sf.FROZEN[0]
    monkeypatch.setattr(sf, "FROZEN", sf.FROZEN[1:])
    assert sf.diff("v1.0") == [removed]


def test_ghi_de_snapshot_bat_buoc_ly_do_va_luu_vet(tmp_path, monkeypatch):
    monkeypatch.setattr(sf, "SNAPSHOT_DIR", tmp_path)
    sf.write_snapshot("v9.0")
    with pytest.raises(sf.StrategyFreezeError, match="--reason"):
        sf.write_snapshot("v9.0")
    sf.write_snapshot("v9.0", reason="thêm log, không đổi hành vi")
    data = json.loads((tmp_path / "v9.0.json").read_text())
    assert data["amendments"][0]["reason"] == "thêm log, không đổi hành vi"
    assert data["amendments"][0]["units"] == []  # code không đổi → không đơn vị nào đổi
    assert sf.latest_version() == "v9.0"


def test_snapshot_tao_bang_python_khac_thi_raise(tmp_path, monkeypatch):
    monkeypatch.setattr(sf, "SNAPSHOT_DIR", tmp_path)
    (tmp_path / "v9.0.json").write_text(json.dumps({"python": "3.99", "units": {}}))
    with pytest.raises(sf.StrategyFreezeError, match="Python 3.99"):
        sf.load_snapshot("v9.0")


@pytest.mark.parametrize("bad", ["1.0", "v1.0-dev", "vX"])
def test_ten_version_sai_dang_thi_raise(bad):
    with pytest.raises(sf.StrategyFreezeError, match="version"):
        sf.snapshot_path(bad)
