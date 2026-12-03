"""
trader/vi.py

CLI quản lý ví testnet (thiết kế file 19 §6, D-2026-12-03b: thêm ví CHỈ qua CLI,
vì gửi private key qua chat là để lộ).

    python -m trader.vi them --ten cong-khai --api-key-file ~/.config/crypto-agent/testnet/vi_cong_khai_api_key \\
        --private-key-file ~/.config/crypto-agent/testnet/vi_cong_khai_private.pem --cong-khai
    python -m trader.vi bat --ten cong-khai
    python -m trader.vi tat --ten cong-khai --ly-do "bảo trì"
    python -m trader.vi ds

`them`: đọc 2 file key (kiểm quyền 600, Ed25519; trader/keys.py) → kiểm bằng
1 lệnh CHỈ ĐỌC trên demo (số dư futures) → mã hoá Fernet → ghi DB, auto-trade
TẮT. Key sai / key mainnet (host demo từ chối) → dừng, không ghi gì.
Chỉ in 4 ký tự cuối của API key.
"""

from __future__ import annotations

import argparse
import asyncio
import time
from pathlib import Path
from typing import Callable

from trader import store
from trader.rules import TRADER_VERSION


def check_key_readonly(api_key: str, private_pem: str) -> str:
    """Gọi sàn demo 1 lệnh chỉ đọc. Trả mô tả số dư (không có gì bí mật)."""
    from trader.exchange import BinanceExchange
    from trader.keys import make_demo_client

    bal = BinanceExchange(make_demo_client(api_key, private_pem)).balance()
    return f"số dư USDT {bal.wallet}, khả dụng {bal.available}"


async def them(
    sf,
    fernet,
    *,
    name: str,
    api_key_file: Path,
    private_key_file: Path,
    is_public: bool,
    check: Callable[[str, str], str] = check_key_readonly,
    now_ts: float,
) -> str:
    from trader.crypto import encrypt
    from trader.keys import key_tail, load_api_key, load_private_key_pem

    api_key = load_api_key(api_key_file)
    pem = load_private_key_pem(private_key_file)
    info = await asyncio.to_thread(check, api_key, pem)  # lỗi → raise, không ghi
    async with sf() as s:
        wid = await store.add_wallet(
            s,
            name=name,
            api_key_enc=encrypt(fernet, api_key),
            private_key_enc=encrypt(fernet, pem),
            key_tail=key_tail(api_key),
            is_public=is_public,
            created_at=store.ts_to_naive_utc(now_ts),
        )
    return (
        f"đã thêm ví {name} (id {wid}, key {key_tail(api_key)}), {info}; auto-trade TẮT"
    )


async def bat_tat(sf, *, name: str, on: bool, reason: str) -> str:
    async with sf() as s:
        w = await store.wallet_by_name(s, name)
        if on and w.autotrade:
            return f"ví {name} đã bật sẵn (không ghi event mới, mốc C1 giữ nguyên)"
        await store.set_autotrade(
            s, w.id, on, reason=reason, trader_version=TRADER_VERSION
        )
    return f"ví {name}: auto-trade {'BẬT' if on else 'TẮT'}"


async def danh_sach(sf) -> list[str]:
    async with sf() as s:
        ws = await store.all_wallets(s)
    return [
        f"{w.id}  {w.name:<16} key {w.key_tail}  "
        f"{'CÔNG KHAI' if w.is_public else 'riêng':<9}  "
        f"auto-trade {'BẬT' if w.autotrade else 'TẮT'}"
        + (f"  (tắt vì: {w.disabled_reason})" if w.disabled_reason else "")
        for w in ws
    ]


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m trader.vi")
    sub = p.add_subparsers(dest="lenh", required=True)
    a = sub.add_parser("them")
    a.add_argument("--ten", required=True)
    a.add_argument("--api-key-file", required=True, type=Path)
    a.add_argument("--private-key-file", required=True, type=Path)
    a.add_argument("--cong-khai", action="store_true")
    b = sub.add_parser("bat")
    b.add_argument("--ten", required=True)
    t = sub.add_parser("tat")
    t.add_argument("--ten", required=True)
    t.add_argument("--ly-do", required=True)
    sub.add_parser("ds")
    return p


async def _main(args) -> None:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from trader.config import load_settings
    from trader.crypto import make_fernet

    settings = load_settings()
    engine = create_async_engine(settings.db_dsn)
    sf = async_sessionmaker(engine, expire_on_commit=False)
    try:
        if args.lenh == "them":
            print(
                await them(
                    sf,
                    make_fernet(settings.enc_key),
                    name=args.ten,
                    api_key_file=args.api_key_file,
                    private_key_file=args.private_key_file,
                    is_public=args.cong_khai,
                    now_ts=time.time(),
                )
            )
        elif args.lenh == "bat":
            print(await bat_tat(sf, name=args.ten, on=True, reason="cli bat"))
        elif args.lenh == "tat":
            print(await bat_tat(sf, name=args.ten, on=False, reason=args.ly_do))
        else:
            print("\n".join(await danh_sach(sf)) or "(chưa có ví)")
    finally:
        await engine.dispose()


def main(argv=None) -> None:
    asyncio.run(_main(_parser().parse_args(argv)))


if __name__ == "__main__":
    main()
