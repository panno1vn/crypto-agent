#!/usr/bin/env python3
"""
scripts/manual/thu_mo_lenh_testnet.py

Chạy tay MỘT vòng mở vị thế trên Binance USDⓈ-M Futures DEMO bằng đúng code sẽ
chạy thật: trader.rules.decide → trader.engine.open_position → BinanceExchange.
Tín hiệu là tín hiệu GIẢ dựng từ mark price hiện tại (entry = mark, SL/TP cách
mark --sl-pct/--tp-pct), không lấy từ sổ.

Mặc định KHÔNG đặt lệnh: chỉ in đầu vào + quyết định. Thêm --dat-that để đặt.
Sau khi mở, script tự kiểm trên sàn: vị thế đúng hướng/khối lượng, SL/TP đang
mở đúng trigger. --dong-sau N: chờ N giây rồi dọn (huỷ SL/TP, đóng reduceOnly).

  python scripts/manual/thu_mo_lenh_testnet.py --symbol SOLUSDT --huong short
  python scripts/manual/thu_mo_lenh_testnet.py --symbol SOLUSDT --huong short \
      --dat-that --dong-sau 60

Chỉ in 4 ký tự cuối của key. Ví dùng id 0 (client id ca-0-<n>-...).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from trader.engine import OPEN, OPEN_NO_TP, client_ids, open_position  # noqa: E402
from trader.exchange import BinanceExchange, fmt  # noqa: E402
from trader.keys import (  # noqa: E402
    DEMO_FAPI_PREFIX,
    key_tail,
    load_api_key,
    load_private_key_pem,
    make_demo_client,
)
from trader.rules import (  # noqa: E402
    ENTER,
    LONG,
    SHORT,
    DecisionInput,
    SignalIn,
    decide,
)

KD = Path("~/.config/crypto-agent/testnet")
WALLET_ID = 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--symbol",
        required=True,
        choices=["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"],
    )
    ap.add_argument("--huong", required=True, choices=[LONG, SHORT])
    ap.add_argument("--sl-pct", type=Decimal, default=Decimal("0.02"))
    ap.add_argument("--tp-pct", type=Decimal, default=Decimal("0.04"))
    ap.add_argument("--dat-that", action="store_true")
    ap.add_argument("--dong-sau", type=int, default=None, metavar="GIAY")
    ap.add_argument("--api-key-file", type=Path, default=KD / "vi_cong_khai_api_key")
    ap.add_argument(
        "--private-key-file", type=Path, default=KD / "vi_cong_khai_private.pem"
    )
    a = ap.parse_args()

    api_key = load_api_key(a.api_key_file)
    ex = BinanceExchange(
        make_demo_client(api_key, load_private_key_pem(a.private_key_file))
    )
    print(f"key {key_tail(api_key)} → {DEMO_FAPI_PREFIX}")
    if ex.is_hedge_mode():
        raise SystemExit("Tài khoản đang Hedge Mode; trader cần One-way Mode")

    sym = a.symbol
    mark = ex.mark_price(sym)
    up, down = mark * (1 + a.sl_pct), mark * (1 - a.sl_pct)
    if a.huong == SHORT:
        sl, tp = up, mark * (1 - a.tp_pct)
    else:
        sl, tp = down, mark * (1 + a.tp_pct)
    now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    sig_id = int(time.time()) % 10**8
    bal = ex.balance()
    inp = DecisionInput(
        signal=SignalIn(sig_id, sym, a.huong, mark, sl, tp, now),
        now=now,
        mark_price=mark,
        equity=bal.wallet,
        available=bal.available,
        open_coins=frozenset(ex.positions()),
        filters=ex.filters(sym),
    )
    dec = decide(inp)
    print("ĐẦU VÀO:", json.dumps(inp.to_json_dict(), ensure_ascii=False))
    print("QUYẾT ĐỊNH:", json.dumps(dec.to_json_dict(), ensure_ascii=False))
    if dec.action != ENTER:
        print(f"Luật bỏ qua ({dec.reason}); không đặt lệnh.")
        return 0
    if not a.dat_that:
        print("Chạy khô (không --dat-that): không đặt lệnh.")
        return 0

    res = open_position(ex, WALLET_ID, inp, dec)
    t0 = res.events[0].ts
    for e in res.events:
        print(
            f"  +{e.ts - t0:6.2f}s {e.kind:16} {json.dumps(e.data, ensure_ascii=False)}"
        )
    print(
        f"KẾT QUẢ: {res.status}; thời gian trần (entry khớp → sàn nhận SL): {res.naked_seconds()}"
    )

    # tự kiểm trên sàn (không tin kết quả hàm vừa trả)
    pos = ex.positions().get(sym)
    want = res.entry.executed_qty * (1 if dec.side == "BUY" else -1)
    algos = {x.client_algo_id: x for x in ex.open_algos(sym)}
    ids = client_ids(WALLET_ID, sig_id)
    checks = {
        "vị thế đúng hướng + khối lượng": pos is not None and pos.amt == want,
        "SL đang mở đúng trigger": ids["sl"] in algos
        and algos[ids["sl"]].trigger_price == dec.sl_trigger,
        "TP đang mở đúng trigger": ids["tp"] in algos
        and algos[ids["tp"]].trigger_price == dec.tp_trigger,
    }
    for k, v in checks.items():
        print(f"  [{'ĐẠT' if v else 'TRƯỢT'}] {k}")
    fill = res.entry.avg_price
    bps = ((fill - mark) / mark * 10000).quantize(Decimal("0.01"))
    # short: khớp THẤP hơn mark là bất lợi; long: khớp CAO hơn là bất lợi
    bat_loi = (fill < mark) if dec.side == "SELL" else (fill > mark)
    print(
        f"  trượt giá entry: khớp {fmt(fill)} vs mark lúc quyết {fmt(mark)} = {fmt(bps)} bps"
        f" ({'bất lợi' if bat_loi else 'có lợi/không đổi'})"
    )
    risk_fill = res.entry.executed_qty * abs(fill - dec.sl_trigger)
    print(
        f"  rủi ro theo giá khớp: {fmt(risk_fill.quantize(Decimal('0.01')))} USDT"
        f" = {fmt((risk_fill / inp.equity * 100).quantize(Decimal('0.001')))} % vốn"
        f" (quyết định theo mark: {fmt(dec.risk_amount.quantize(Decimal('0.01')))} USDT)"
    )

    if a.dong_sau is not None and res.status in (OPEN, OPEN_NO_TP):
        print(f"Chờ {a.dong_sau} s rồi dọn…")
        time.sleep(a.dong_sau)
        # ĐÓNG vị thế TRƯỚC, rồi mới xem SL/TP: để biết sàn có tự huỷ lệnh
        # closePosition còn lại khi vị thế về 0 hay không (docs không nói).
        p = ex.positions().get(sym)
        if p is not None:
            side = "BUY" if p.amt < 0 else "SELL"
            c = ex.market_order(sym, side, abs(p.amt), ids["x"], reduce_only=True)
            print(f"Đã đóng reduceOnly: order {c.order_id}")
        time.sleep(2)
        con = [
            x for x in ex.open_algos(sym) if x.client_algo_id in (ids["sl"], ids["tp"])
        ]
        print(
            f"QUAN SÁT: 2 s sau khi vị thế về 0, SL/TP còn mở trên sàn: {len(con)}/2"
            f" → sàn {'KHÔNG tự huỷ (đối soát phải huỷ)' if con else 'TỰ huỷ'}"
            f" lệnh closePosition còn lại"
        )
        for x in con:
            ex.cancel_algo(x.algo_id)
        print(
            f"Còn lệnh algo mở cho {sym}: {len(ex.open_algos(sym))}; vị thế: {ex.positions().get(sym)}"
        )
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
