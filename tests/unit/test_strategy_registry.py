"""
tests/unit/test_strategy_registry.py

strategy_hash ghim chiến lược v1.0 (docs/MVP_DESIGN.md §3.3). Đổi bất kỳ tham
số nào mà không thêm version → verify_strategy raise, dag_advisory đỏ.
"""

import copy

import pytest

from agent import strategy_registry as sr


def test_v1_0_khop_cau_hinh_dang_nap():
    p = sr.strategy_params()
    # Ghim tường minh: .env đổi trọng số thì test đỏ ở đây, không chỉ ở hash.
    assert p["weights"] == {"technical": 0.85, "sentiment": 0.15, "news": 0.0}
    assert p["min_confidence_to_trade"] == 0.65
    assert sr.verify_strategy("v1.0") == sr.STRATEGIES["v1.0"]


@pytest.mark.parametrize(
    "path,value",
    [
        (("weights", "sentiment"), 0.16),
        (("min_confidence_to_trade",), 0.66),
        (("news_confirmation", "min_message_count"), 2),
        (("risk_config", "medium", "sl_atr_mult"), 1.6),
        (("tf_weights", "1d"), 0.41),
        (("risk_level",), "low"),
    ],
)
def test_doi_mot_tham_so_doi_hash(path, value):
    p = copy.deepcopy(sr.strategy_params())
    d = p
    for k in path[:-1]:
        d = d[k]
    d[path[-1]] = value
    assert sr.strategy_hash(p) != sr.strategy_hash()


def test_hash_khong_phu_thuoc_thu_tu_khoa():
    p = sr.strategy_params()
    reordered = dict(reversed(list(p.items())))
    assert sr.strategy_hash(reordered) == sr.strategy_hash(p)


def test_version_khong_co_thi_raise():
    with pytest.raises(sr.StrategyVersionError, match="không có trong registry"):
        sr.verify_strategy("v9.9")


def test_cau_hinh_lech_version_thi_raise(monkeypatch):
    params = copy.deepcopy(sr.strategy_params())
    params["weights"]["sentiment"] = 0.05
    monkeypatch.setattr(sr, "strategy_params", lambda: params)
    with pytest.raises(sr.StrategyVersionError, match="thêm version mới"):
        sr.verify_strategy("v1.0")
