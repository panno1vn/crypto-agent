#!/usr/bin/env python3
"""
scripts/manual/kiem_key_testnet.py

Kiểm key Ed25519 Demo Trading (Binance USDⓈ-M Futures) bằng 3 lệnh CHỈ ĐỌC:
giờ server, số dư, vị thế. KHÔNG đặt lệnh. Chỉ in 4 ký tự cuối của API key.

Chạy (từ gốc repo, trong .venv):
  python scripts/manual/kiem_key_testnet.py \
      --api-key-file ~/.config/crypto-agent/testnet/vi_cong_khai_api_key \
      --private-key-file ~/.config/crypto-agent/testnet/vi_cong_khai_private.pem

Thoát 0 = key dùng được cho futures demo; khác 0 = in lớp lỗi + mã lỗi Binance.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from binance.exceptions import BinanceAPIException  # noqa: E402

from trader.keys import (  # noqa: E402
    DEMO_FAPI_PREFIX,
    key_tail,
    load_api_key,
    load_private_key_pem,
    make_demo_client,
)

D = Path("~/.config/crypto-agent/testnet")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api-key-file", type=Path, default=D / "vi_cong_khai_api_key")
    ap.add_argument(
        "--private-key-file", type=Path, default=D / "vi_cong_khai_private.pem"
    )
    a = ap.parse_args()

    api_key = load_api_key(a.api_key_file)
    client = make_demo_client(api_key, load_private_key_pem(a.private_key_file))
    print(f"key {key_tail(api_key)} → {DEMO_FAPI_PREFIX}")

    t0 = time.time()
    server_ms = client.futures_time()["serverTime"]
    print(f"[1] giờ server OK, lệch đồng hồ máy ≈ {server_ms / 1000 - t0:+.2f} s")

    try:
        bal = client.futures_account_balance()
        usdt = [b for b in bal if b["asset"] == "USDT"]
        if not usdt:
            print("[2] số dư: KHÔNG có USDT. Mở trang Futures demo 1 lần rồi chạy lại")
            return 2
        u = usdt[0]
        print(
            f"[2] số dư USDT: {u['balance']}, khả dụng {u['availableBalance']} "
            "(ký Ed25519 OK)"
        )
        pos = client.futures_position_information()
        mo = [p for p in pos if float(p["positionAmt"]) != 0]
        print(f"[3] vị thế đang mở: {len(mo)}")
    except BinanceAPIException as e:
        # e.message là thông báo của sàn, không chứa key
        print(f"LỖI Binance code={e.code}: {e.message}")
        if e.code in (-2014, -2015, -1022):
            print("→ key/chữ ký/quyền sai: kiểm public key đã dán, quyền Futures")
        return 1
    print("KẾT LUẬN: key dùng được cho USDⓈ-M Futures demo (chỉ đọc đã thử)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
