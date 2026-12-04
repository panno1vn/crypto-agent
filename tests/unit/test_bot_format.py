"""
bot/format.py: bảng giá lấy từ dòng signal_log (không từ lời LLM), số lẻ coin
giá nhỏ, /ketqua hiện cả số âm và so mua & giữ.
"""

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from bot.config import BOT_COINS
from bot.format import (
    TELEGRAM_MAX_LEN,
    compute_stats,
    fit_telegram,
    format_price,
    format_results,
    format_signal,
    format_summary,
)

AS_OF = datetime(2026, 10, 27, 14, 0)
NOW = datetime(2026, 10, 27, 14, 36)


def sig(**kw):
    base = dict(
        id=42,
        coin="BTCUSDT",
        as_of=AS_OF,
        strategy_version="v1.0-dev",
        direction="long",
        confidence=Decimal("0.7123"),
        should_trade=True,
        entry_price=Decimal("67234.56000000"),
        stop_loss=Decimal("66000.00000000"),
        take_profit=Decimal("69703.68000000"),
        rr_ratio=Decimal("2.000"),
        risk_level="medium",
        inputs={"candle_open": {"1h": "2026-10-27T13:00:00"}, "close": 67234.56},
    )
    base.update(kw)
    return SimpleNamespace(**base)


def adv(message="BTC có xu hướng tăng. Đây không phải lời khuyên đầu tư.", status="ok"):
    return SimpleNamespace(message=message, explanation_status=status)


def test_coin_bot_khop_coin_cua_dag_advisory():
    from agent.advisory_run import COINS

    assert BOT_COINS == COINS


@pytest.mark.parametrize(
    "value,text",
    [
        (Decimal("67234.56"), "67,234.56"),
        (3456.7, "3,456.70"),
        (145.2345, "145.234"),  # làm tròn nửa chẵn của float, đủ 6 chữ số
        (Decimal("2.34567891"), "2.34568"),
        (Decimal("0.52345678"), "0.523457"),
        (Decimal("0.00012345"), "0.00012345"),
    ],
)
def test_format_price_theo_do_lon(value, text):
    assert format_price(value) == text


@pytest.mark.parametrize("bad", [0, -1, float("nan"), float("inf")])
def test_format_price_gia_khong_hop_le_raise(bad):
    with pytest.raises(ValueError):
        format_price(bad)


def test_long_bang_gia_tu_so_va_phan_tram_dung_dau():
    text = format_signal(sig(), adv(), NOW)
    assert "Vào lệnh:  67,234.56" in text
    assert "Cắt lỗ:    66,000.00 (-1.84%)" in text
    assert "Chốt lời:  69,703.68 (+3.67%)" in text
    assert "R:R        1 : 2.00" in text
    assert "MUA (long) · VÀO LỆNH" in text
    assert "0.7123" in text and "KHÔNG phải xác suất thắng" in text
    assert "v1.0-dev" in text and "sổ #42" in text
    assert "14:00 27/10/2026 UTC (21:00 27/10 giờ VN)" in text
    # nến 1h cuối mở 13:00 → đóng 14:00
    assert "Dữ liệu tới nến 1 giờ đóng lúc 14:00 27/10/2026 UTC" in text


def test_short_xrp_so_le_va_dau_phan_tram_nguoc():
    s = sig(
        coin="XRPUSDT",
        direction="short",
        entry_price=Decimal("0.52340000"),
        stop_loss=Decimal("0.53125100"),
        take_profit=Decimal("0.50769800"),
        rr_ratio=Decimal("2.000"),
    )
    text = format_signal(s, adv(), NOW)
    assert text.startswith("XRP — ")
    assert "BÁN (short)" in text
    assert "Vào lệnh:  0.523400" in text
    assert "Cắt lỗ:    0.531251 (+1.50%)" in text
    assert "Chốt lời:  0.507698 (-3.00%)" in text


def test_bang_gia_dung_truoc_loi_giai_thich_va_khong_lay_tu_loi_llm():
    # Lời LLM "bịa" một mức giá khác — bot vẫn chỉ in giá từ sổ, và phần
    # bảng giá đứng TRƯỚC phần giải thích.
    text = format_signal(
        sig(), adv("Giá vào 70000. Đây không phải lời khuyên đầu tư."), NOW
    )
    assert text.index("BẢNG GIÁ") < text.index("GIẢI THÍCH")
    table = text[text.index("BẢNG GIÁ") : text.index("GIẢI THÍCH")]
    assert "70000" not in table and "70,000" not in table


def test_khong_lenh_thi_khong_co_bang_gia():
    s = sig(
        direction="neutral",
        should_trade=False,
        entry_price=None,
        stop_loss=None,
        take_profit=None,
        rr_ratio=None,
        risk_level=None,
    )
    text = format_signal(s, adv(), NOW)
    assert "BẢNG GIÁ" not in text
    assert "ĐỨNG NGOÀI (neutral) · không vào lệnh" in text


def test_chua_co_giai_thich_va_giai_thich_du_phong():
    assert "Chưa có lời giải thích" in format_signal(sig(), None, NOW)
    text = format_signal(sig(), adv("Dự phòng.", "llm_error"), NOW)
    assert "LLM lỗi" in text and "Dự phòng." in text


def test_tin_hieu_cu_co_canh_bao():
    assert "⚠" not in format_signal(sig(), adv(), NOW)
    old = format_signal(sig(), adv(), datetime(2026, 10, 27, 20, 0))
    assert "⚠ Tín hiệu đã cũ 6.0 giờ" in old


def test_thieu_watermark_thi_raise():
    with pytest.raises(ValueError, match="candle_open"):
        format_signal(sig(inputs={}), adv(), NOW)


def test_summary_moi_coin_mot_dong_va_rong():
    assert "Chưa có tín hiệu" in format_summary([], NOW)
    text = format_summary([sig(), sig(coin="ETHUSDT", should_trade=False)], NOW)
    assert "BTC 14:00 27/10 UTC: MUA (long) · tin cậy 0.71 · VÀO LỆNH" in text
    assert "ETH 14:00 27/10 UTC" in text and "không lệnh" in text


def test_fit_telegram_cat_dung_gioi_han():
    assert fit_telegram("ngắn") == "ngắn"
    long = fit_telegram("x" * 5000)
    assert len(long) == TELEGRAM_MAX_LEN and long.endswith("(đã cắt bớt)")


def out(outcome, ret, f24, bh, direction="long", ver="e2"):
    return SimpleNamespace(
        evaluator_version=ver,
        outcome=outcome,
        return_pct=None if ret is None else Decimal(str(ret)),
        fwd_return_24h=Decimal(str(f24)),
        bh_return_pct=None if bh is None else Decimal(str(bh)),
        direction=direction,
    )


def test_ketqua_chua_co_du_lieu_noi_ro():
    text = format_results(compute_stats([]), "v1.0-dev")
    assert "Chưa có tín hiệu nào" in text and "v1.0-dev" in text


def test_ketqua_hien_so_am_va_so_mua_giu():
    rows = [
        out("tp", 3.8, 1.0, 4.0),
        out("sl", -2.2, -1.5, -3.0),
        out("ambiguous_sl", -2.2, 0.5, 1.0, "short"),
        out("expired", -0.7, -0.2, 0.2),
        out("no_trade", None, 0.3, None, "neutral"),
        out("no_trade", None, -0.4, None, "short"),
    ]
    [st] = compute_stats(rows)
    assert st.n_evaluated == 6 and st.n_trades == 4
    assert st.avg_return_pct == pytest.approx((3.8 - 2.2 - 2.2 - 0.7) / 4)
    assert st.bh_avg_pct == pytest.approx((4.0 - 3.0 + 1.0 + 0.2) / 4)
    # có hướng: 5 (bỏ neutral); đúng 24h: long+1.0, long-1.5 sai, short+0.5 sai,
    # long-0.2 sai, short-0.4 đúng → 2/5
    assert (st.n_direction_hit_24h, st.n_directional) == (2, 5)
    text = format_results([st], "v1.0-dev")
    assert "-0.33%" in text  # lợi nhuận TB âm hiện nguyên, có dấu
    assert "+0.55%" in text  # mua & giữ cùng khoảng từng lệnh
    assert "chốt lời 1 · cắt lỗ 1 · cắt lỗ (cùng nến" in text
    assert "Tỉ lệ chốt lời: 25.0%" in text
    assert "2/5" in text


def test_ketqua_tach_theo_evaluator_version_va_outcome_la_raise():
    stats = compute_stats([out("tp", 1, 1, 1, ver="e2"), out("sl", -1, 1, 1, ver="e1")])
    assert [s.evaluator_version for s in stats] == ["e1", "e2"]
    with pytest.raises(ValueError, match="outcome lạ"):
        compute_stats([out("win", 1, 1, 1)])


def test_ketqua_e1_khong_co_bh_thi_noi_chua_tinh():
    [st] = compute_stats([out("tp", 3.8, 1.0, None, ver="e1")])
    assert st.bh_avg_pct is None
    assert "So sánh mua và giữ: cách chấm này chưa tính." in format_results(
        [st], "v1.0-dev"
    )


def test_ketqua_bh_thieu_mot_phan_thi_raise():
    with pytest.raises(ValueError, match="bh_return_pct thiếu"):
        compute_stats([out("tp", 3.8, 1.0, 2.0), out("sl", -2.2, 1.0, None)])


def test_ketqua_chi_tin_hieu_khong_lenh():
    [st] = compute_stats([out("no_trade", None, 0.3, None)])
    assert st.n_trades == 0 and st.avg_return_pct is None
    assert "Chưa có lệnh nào được chấm" in format_results([st], "v1.0-dev")


# Cách A (2026-11-19): bot hiển thị giá lúc tín hiệu từ sổ cho MỌI tín hiệu
def test_gia_luc_tin_hieu_hien_ca_khi_khong_vao_lenh():
    s = sig(
        should_trade=False,
        direction="neutral",
        entry_price=None,
        stop_loss=None,
        take_profit=None,
        rr_ratio=None,
        risk_level=None,
    )
    out = format_signal(s, adv(), NOW)
    assert "Giá lúc đó (close nến 1 giờ trên): 67,234.56 USDT" in out
    assert "BẢNG GIÁ" not in out  # không lệnh thì không có bảng giá


def test_gia_luc_tin_hieu_coin_gia_nho():
    s = sig(
        coin="XRPUSDT",
        inputs={"candle_open": {"1h": "2026-10-27T13:00:00"}, "close": 0.523456},
    )
    assert "Giá lúc đó (close nến 1 giờ trên): 0.523456 USDT" in format_signal(
        s, adv(), NOW
    )


@pytest.mark.parametrize(
    "bad", [{}, {"close": None}, {"close": "67234"}, {"close": True}]
)
def test_thieu_hoac_sai_close_thi_raise(bad):
    inputs = {"candle_open": {"1h": "2026-10-27T13:00:00"}, **bad}
    with pytest.raises(ValueError, match="close"):
        format_signal(sig(inputs=inputs), adv(), NOW)


# ---------------------------------------------------------------- trader B9


def _brief(**kw):
    b = dict(name="cong-khai", key_tail="ZD6J", is_public=True, autotrade=True,
             disabled_reason=None)  # fmt: skip
    b.update(kw)
    return SimpleNamespace(**b)


def test_format_wallets():
    from bot.format import format_wallets

    snap = SimpleNamespace(
        ts=datetime(2026, 12, 4, 16, 0, tzinfo=timezone.utc).timestamp(),
        wallet_balance=Decimal("4980.0804"),
        available_balance=Decimal("2019.3851"),
        unrealized_pnl=Decimal("-342.3856"),
    )
    out = format_wallets([
        SimpleNamespace(brief=_brief(), live=5, last_snapshot=snap),
        SimpleNamespace(brief=_brief(name="thu", key_tail="AB12", is_public=False,
                        autotrade=False, disabled_reason="NAKED"),
                        live=0, last_snapshot=None),
    ])  # fmt: skip
    assert "• cong-khai (key ZD6J, CÔNG KHAI): auto-trade BẬT; 5 vị thế đang mở" in out
    assert "số dư ví 4,980.08 USDT, khả dụng 2,019.39, lãi/lỗ chưa chốt -342.39" in out
    assert "thu (key AB12, riêng): auto-trade TẮT (lý do: NAKED)" in out
    assert "(ảnh chụp 23:00 04/12 giờ VN)" in out
    assert "chưa có ảnh chụp số dư" in out and "tiền ảo" in out
    assert "Chưa có ví" in format_wallets([])


def _ds(**kw):
    d = dict(
        wallet="cong-khai", day=datetime(2026, 12, 4).date(), partial=False,
        strategy_version="v1.0",
        c1={"ok": True, "detail": "x", "pushed": 17, "decided": 17},
        skipped={"da_co_vi_the": 10, "qua_han": 2}, entered=5, still_open=1,
        closed={"tp": 3, "sl": 1}, aborted=0, checked=4, fully_passed=4,
        failed_signal_ids=[], naked_total_s=1.152,
        balance_first=SimpleNamespace(ts=1764864000.0, wallet_balance=Decimal("5000")),
        balance_last=SimpleNamespace(ts=1764946800.0, wallet_balance=Decimal("4995.12")),
    )  # fmt: skip
    d.update(kw)
    return SimpleNamespace(**d)


def test_format_day_stats():
    from bot.format import format_day_stats

    out = format_day_stats(_ds())
    assert out.startswith("Ví cong-khai, ngày 2026-12-04 UTC · sổ v1.0")
    assert "có quyết định 17 ✓" in out
    assert (
        "• Vào lệnh 5 · bỏ qua 12 (coin đã có vị thế 10, tín hiệu quá 2 giờ 2)" in out
    )
    assert "đã đóng 4 · chốt lời (TP) 3, cắt lỗ (SL) 1" in out
    assert "Tỉ lệ chốt lời: 3/4 = 75%" in out
    assert "Qua đủ C2–C9: 4/4" in out and "1.15 s" in out
    assert "5,000.00 → 4,995.12 USDT (-4.88)" in out
    assert "Lãi/lỗ theo sàn (realized − phí − funding): chưa thu." in out

    bad = format_day_stats(
        _ds(c1={"ok": False, "detail": "THIẾU [3]", "pushed": 2, "decided": 1},
            closed={}, balance_first=None, balance_last=None, partial=True,
            failed_signal_ids=[3, 4])  # fmt: skip
    )
    assert "(ngày chưa hết)" in bad and "✗ THIẾU [3]" in bad
    assert "chưa có lệnh đóng" in bad and "chưa có ảnh chụp trong ngày" in bad
    assert "signal có kiểm trượt: 3, 4" in bad
