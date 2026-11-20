"""
deploy/dump_check.py — manifest của bản sao lưu và phép so khi thử khôi phục.

"Có bản sao lưu" chỉ tính khi đã KHÔI PHỤC được và so khớp (bài học sao lưu
dưới RLS, kho kiến thức 2026-10-19). backup_db.sh đếm dòng TRƯỚC khi dump; bản
khôi phục phải có:
- đủ mọi bảng của manifest, mỗi bảng >= số dòng lúc đếm (dump chụp SAU lúc
  đếm, bảng dự án chỉ thêm dòng → nhiều hơn được, ít hơn = mất dữ liệu);
- cùng số trigger (10 trigger append-only: thiếu = sổ mất lớp 1 khi khôi phục);
- cùng phiên bản alembic.

Dùng (backup_db.sh / verify_dump.sh gọi, PYTHONPATH = thư mục repo):
    python3 -m deploy.dump_check manifest <counts.csv> <triggers> <alembic> \
        <sha256> <size> <pg_image> <pg_dump_version> <db>   > manifest.json
    python3 -m deploy.dump_check compare <manifest.json> <restored_counts.csv> \
        <triggers> <alembic>
"""

from __future__ import annotations

import json
import sys
import time
from typing import Dict, List


def parse_counts(text: str) -> Dict[str, int]:
    """Đầu ra `psql -tA -F,` của SQL_COUNTS (deploy/_lib.sh): `bảng,số` mỗi dòng."""
    counts: Dict[str, int] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        table, n = line.rsplit(",", 1)
        counts[table] = int(n)
    if not counts:
        raise ValueError("không đếm được bảng nào")
    return counts


def build_manifest(
    counts: Dict[str, int],
    triggers: int,
    alembic: str,
    sha256: str,
    size: int,
    pg_image: str,
    pg_dump_version: str,
    db: str,
) -> dict:
    if len(sha256) != 64:
        raise ValueError(f"sha256 sai dạng: {sha256!r}")
    if not alembic:
        raise ValueError("không có phiên bản alembic (DB chưa migrate?)")
    return {
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "db": db,
        "sha256": sha256,
        "size_bytes": size,
        "pg_image": pg_image,
        "pg_dump_version": pg_dump_version,
        "alembic": alembic,
        "triggers": triggers,
        "counts": counts,
    }


def compare(
    manifest: dict, restored: Dict[str, int], triggers: int, alembic: str
) -> List[str]:
    errors = []
    for table, n in sorted(manifest["counts"].items()):
        got = restored.get(table)
        if got is None:
            errors.append(f"bản khôi phục thiếu bảng {table}")
        elif got < n:
            errors.append(f"{table}: khôi phục {got} dòng < {n} lúc đếm (mất dữ liệu)")
    if triggers != manifest["triggers"]:
        errors.append(
            f"trigger: khôi phục {triggers} ≠ {manifest['triggers']} lúc sao lưu"
        )
    if alembic != manifest["alembic"]:
        errors.append(f"alembic: khôi phục {alembic!r} ≠ {manifest['alembic']!r}")
    return errors


def main(argv: List[str]) -> int:
    try:
        if argv[:1] == ["manifest"] and len(argv) == 9:
            counts, trg, alembic, sha, size, image, ver, db = argv[1:]
            with open(counts) as f:
                m = build_manifest(
                    parse_counts(f.read()),
                    int(trg),
                    alembic,
                    sha,
                    int(size),
                    image,
                    ver,
                    db,
                )
            print(json.dumps(m, ensure_ascii=False, indent=2, sort_keys=True))
            return 0
        if argv[:1] == ["compare"] and len(argv) == 5:
            with open(argv[1]) as f:
                manifest = json.load(f)
            with open(argv[2]) as f:
                restored = parse_counts(f.read())
            errors = compare(manifest, restored, int(argv[3]), argv[4])
            for e in errors:
                print(f"LỖI  {e}")
            if errors:
                return 1
            print(
                f"dump_check: khôi phục OK ({len(restored)} bảng, "
                f"{sum(restored.values())} dòng, {argv[3]} trigger, alembic {argv[4]})"
            )
            return 0
    except (ValueError, KeyError, OSError) as e:
        print(f"LỖI  {e}")
        return 1
    print("Dùng: python3 -m deploy.dump_check manifest|compare ... (xem docstring)")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
