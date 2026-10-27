#!/usr/bin/env python3
"""
scripts/verify_ledger_files.py — kiểm chuỗi hash ngày CHỈ bằng file.

Dành cho người ngoài: đặt file này vào repo công khai `crypto-agent-ledger`,
ai cũng chạy được với Python 3.9+ (chỉ thư viện chuẩn, không cần DB, không
cần mã nguồn crypto-agent):

    git clone https://github.com/<owner>/crypto-agent-ledger && cd crypto-agent-ledger
    python3 verify_ledger_files.py .

Kiểm: mỗi file YYYY-MM-DD.json có `prev_hash` = sha256(bytes file ngày trước)
(ngày đầu: 64 số 0), các ngày liền nhau không thủng, tên file = trường `day`,
hashes.txt liệt kê đúng sha256 của từng file. Sửa một ngày cũ làm vỡ mọi ngày
sau. Exit 0 = khớp; 1 = có vấn đề (in ra từng cái).

PHẢI cho kết quả giống agent/ledger_export.verify_files
(tests/unit/test_verify_ledger_files.py kiểm).
"""

import hashlib
import json
import sys
from datetime import date, timedelta
from pathlib import Path

GENESIS = "0" * 64
HASHES_FILE = "hashes.txt"


def verify(out_dir: Path) -> list:
    problems = []
    files = sorted(out_dir.glob("*.json"))
    listed = {}
    hf = out_dir / HASHES_FILE
    if hf.exists():
        for line in hf.read_text().splitlines():
            d, h = line.split()
            listed[d] = h
    prev_hash, prev_day = GENESIS, None
    for p in files:
        content = p.read_bytes()
        doc = json.loads(content)
        day = date.fromisoformat(doc["day"])
        if p.stem != doc["day"]:
            problems.append(f"{p.name}: tên file khác trường day {doc['day']}")
        if prev_day is not None and day != prev_day + timedelta(days=1):
            problems.append(f"thiếu ngày giữa {prev_day} và {day}")
        if doc["prev_hash"] != prev_hash:
            problems.append(f"{p.name}: prev_hash không khớp hash file trước")
        h = hashlib.sha256(content).hexdigest()
        if listed.get(doc["day"]) != h:
            problems.append(
                f"{p.name}: {HASHES_FILE} ghi {listed.get(doc['day'])}, file ra {h}"
            )
        prev_hash, prev_day = h, day
    if set(listed) != {p.stem for p in files}:
        problems.append(f"{HASHES_FILE} và tập file lệch nhau")
    return problems


def main(argv: list) -> int:
    if len(argv) != 2:
        print(f"cách dùng: {argv[0]} <thư mục ledger>", file=sys.stderr)
        return 2
    out_dir = Path(argv[1])
    if not out_dir.is_dir():
        print(f"không thấy thư mục {out_dir}", file=sys.stderr)
        return 2
    n = len(list(out_dir.glob("*.json")))
    problems = verify(out_dir)
    if n == 0:
        problems.append("không có file ngày nào")
    for p in problems:
        print(f"LỖI: {p}")
    if problems:
        return 1
    last = sorted(out_dir.glob("*.json"))[-1]
    print(f"OK: {n} ngày, chuỗi liền, ngày cuối {last.stem}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
