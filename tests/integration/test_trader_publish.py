"""trader/publish.collect trên Postgres thật (create_all).

Điều phải giữ:
  - C1 đếm tín hiệu theo CÁC KHOẢNG bật auto-trade (event của store.set_autotrade):
    tín hiệu ra lúc ví tắt không bị tính là sót.
  - Chỉ dữ liệu của strategy_version đang xét (decision của version khác không
    làm C1 báo "NGOÀI bộ lọc").
  - Không có ví công khai → LookupError (không dựng trang rỗng im lặng).
"""

from datetime import timedelta, timezone
from decimal import Decimal as D

import pytest

from tests.integration import test_trader_store as ts
from trader import publish as P
from trader import rules as R
from trader import store as S

AS_OF = ts.AS_OF


def _t(dt) -> float:
    return dt.replace(tzinfo=timezone.utc).timestamp()


@pytest.mark.asyncio
async def test_collect_c1_theo_khoang_bat_va_loc_version(db_session):
    wid = await ts._wallet(db_session)
    for on, at in (
        (True, AS_OF - timedelta(hours=1)),
        (False, AS_OF + timedelta(minutes=30)),
        (True, AS_OF + timedelta(hours=2)),
    ):
        await S.set_autotrade(
            db_session, wid, on, reason="test", trader_version="t1", ts=_t(at)
        )
    s1 = await ts._signal(db_session)  # khoảng bật 1
    await ts._signal(db_session, coin="BTCUSDT", as_of=AS_OF + timedelta(hours=1))
    s3 = await ts._signal(db_session, coin="ETHUSDT", as_of=AS_OF + timedelta(hours=3))
    s_old = await ts._signal(db_session, coin="BNBUSDT", version="v0.9")

    sig1 = (await S.undecided_signals(db_session, wid, "v1.0", AS_OF))[0].signal
    assert sig1.signal_id == s1
    inp = ts._input(sig1)
    await S.record_decision(db_session, wid, inp, R.decide(inp))
    # decision của tín hiệu version khác trên cùng ví
    old = R.SignalIn(s_old, "BNBUSDT", "short", D("100"), D("102"), D("96"), AS_OF)
    inp_old = ts._input(old)
    await S.record_decision(db_session, wid, inp_old, R.decide(inp_old))

    st = await P.collect(
        db_session, "v1.0", now_ts=_t(AS_OF + timedelta(hours=4)), history_days=7
    )
    c1 = st["compliance"]["c1"]
    # BTC (ra lúc ví tắt) không bị tính; BNB (v0.9) không lọt sang
    assert (c1["pushed"], c1["decided"]) == (2, 1)
    assert c1["ok"] is False and f"THIẾU [{s3}]" in c1["detail"]
    assert "NGOÀI" not in c1["detail"]
    assert [t["signal_id"] for t in st["timeline"]] == [s1]
    assert st["wallet"] == {"name": "cong-khai", "autotrade": True}
    assert st["heartbeat"]["beat_at"] is None
    P.validate_status(st)


@pytest.mark.asyncio
async def test_collect_khong_co_vi_cong_khai_thi_raise(db_session):
    await ts._wallet(db_session, "thu", is_public=False)
    with pytest.raises(LookupError, match="ví công khai"):
        await P.collect(db_session, "v1.0", now_ts=_t(AS_OF))
