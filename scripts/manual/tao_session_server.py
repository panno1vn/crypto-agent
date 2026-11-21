"""
scripts/manual/tao_session_server.py

Tạo file session Telethon cho tài khoản Telegram RIÊNG của server (D3,
D-2026-11-20c), rồi kiểm tài khoản đó đọc được mọi kênh trong
data_pipeline/telegram/channels.py.

Chạy TRÊN EC2, trong image airflow (có Telethon 1.44), không chạy trên laptop:
đăng nhập lần đầu từ đúng IP sẽ dùng lâu dài (tài khoản mới đăng nhập từ VN rồi
dùng ở Singapore dễ bị Telegram nghi), và file session (= quyền đăng nhập) không
phải chép qua mạng. Lệnh đầy đủ: docs/context/15_huong_dan_dung_ec2.md.

Cần env TELEGRAM_API_ID, TELEGRAM_API_HASH (của tài khoản SERVER). Hỏi số điện
thoại + mã OTP (+ mật khẩu 2 lớp nếu có) qua bàn phím. Không in giá trị secret.
Không ghi đè session có sẵn: tạo lại phải xóa file cũ có chủ đích.

Exit 0: đăng nhập + đọc được mọi kênh. Exit 1: thiếu env / session đã có / có
kênh không đọc được (session vẫn được giữ — sửa danh sách kênh rồi chạy bootstrap).
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys
from pathlib import Path


def _env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"LỖI  thiếu env {name} (tài khoản Telegram của server)")
    return value


async def _check_channels(client, channels: list[str]) -> list[str]:
    bad = []
    for ch in channels:
        try:
            latest = [m.id async for m in client.iter_messages(ch, limit=1)]
            print(
                f"  OK   {ch}: tin mới nhất id={latest[0] if latest else 'kênh rỗng'}"
            )
        except Exception as e:  # in tên lớp lỗi để biết sửa gì; không nuốt: exit 1
            print(f"  LỖI  {ch}: {type(e).__name__}: {e}")
            bad.append(ch)
    return bad


async def main(out: Path) -> int:
    from telethon import TelegramClient

    from data_pipeline.telegram.channels import active_usernames

    if out.suffix != ".session":
        raise SystemExit(f"LỖI  {out} phải có đuôi .session")
    if out.exists():
        raise SystemExit(
            f"LỖI  {out} đã có — không ghi đè. Tạo lại thì xóa file cũ có chủ đích."
        )
    api_id = int(_env("TELEGRAM_API_ID"))
    api_hash = _env("TELEGRAM_API_HASH")
    print(f"API_HASH dài {len(api_hash)} ký tự (không in giá trị)")

    client = TelegramClient(str(out), api_id, api_hash)
    await client.start(
        phone=lambda: input("Số điện thoại tài khoản SERVER (dạng +84...): "),
        code_callback=lambda: input("Mã đăng nhập Telegram vừa gửi: "),
        password=lambda: getpass.getpass("Mật khẩu 2 lớp (Enter nếu không có): "),
    )
    try:
        me = await client.get_me()
        print(f"Đăng nhập: id={me.id} username={me.username or '(không có)'}")
        channels = active_usernames()
        print(f"Kiểm {len(channels)} kênh:")
        bad = await _check_channels(client, channels)
    finally:
        await client.disconnect()
    print(f"Session: {out}")
    if bad:
        print(f"{len(bad)} kênh không đọc được: {bad}")
        return 1
    print(f"Đọc được {len(channels)}/{len(channels)} kênh.")
    return 0


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--out", type=Path, required=True, help="đường dẫn file .session")
    sys.exit(asyncio.run(main(p.parse_args().out)))
