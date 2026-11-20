"""
deploy/summarize_resources.py — tổng hợp số đo của deploy/record_resources.sh
thành quyết định t4g.large / r7g.large (V3.4, MVP_DESIGN §5).

Quy tắc (V3.4): nâng r7g.large nếu RAM trống < 1 GB hoặc CPU credit tụt.
- RAM: dùng MIN của MemAvailable (không dùng trung bình — OOM xảy ra ở đỉnh).
- CPU credit: không đo được từ trong máy → in nhắc xem CloudWatch
  CPUCreditBalance; ở đây chỉ báo cpu_steal (bị bóp khi hết credit).
- Lỗ mẫu: khoảng cách > 2 × 5 phút giữa hai mẫu host → báo (máy treo, cron
  chết hoặc chính đợt đo bị gián đoạn — số đo không phủ đủ 48 giờ).

Chạy:  python3 -m deploy.summarize_resources $OPS_DIR/resources/*.csv
"""

from __future__ import annotations

import csv
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Dict, Iterable, List, Tuple

RAM_FLOOR_MB = 1024  # V3.4
SAMPLE_EVERY = timedelta(minutes=5)
GAP = 2 * SAMPLE_EVERY


def _ts(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ")


def load(paths: Iterable[str]) -> Dict[Tuple[str, str], List[Tuple[datetime, float]]]:
    series: Dict[Tuple[str, str], List[Tuple[datetime, float]]] = defaultdict(list)
    for path in paths:
        with open(path, newline="") as f:
            rows = csv.DictReader(f)
            if rows.fieldnames != ["ts_utc", "entity", "metric", "value"]:
                raise ValueError(f"{path}: header lạ {rows.fieldnames}")
            for r in rows:
                series[(r["entity"], r["metric"])].append(
                    (_ts(r["ts_utc"]), float(r["value"]))
                )
    for v in series.values():
        v.sort()
    return series


def percentile(values: List[float], q: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, int(q * len(s)))]


def summarize(series: Dict[Tuple[str, str], List[Tuple[datetime, float]]]) -> List[str]:
    avail = series.get(("host", "mem_avail_mb"))
    if not avail:
        raise ValueError("không có mẫu host mem_avail_mb")
    times = [t for t, _ in avail]
    gaps = [(a, b) for a, b in zip(times, times[1:]) if b - a > GAP]
    vals = [v for _, v in avail]
    total = series[("host", "mem_total_mb")][-1][1]
    lo = min(vals)
    lo_at = next(t for t, v in avail if v == lo)

    out = [
        f"Khoảng đo: {times[0]:%Y-%m-%d %H:%M} → {times[-1]:%Y-%m-%d %H:%M} UTC "
        f"({(times[-1] - times[0]).total_seconds() / 3600:.1f} giờ, {len(times)} mẫu)",
        f"Lỗ mẫu > {int(GAP.total_seconds() // 60)} phút: {len(gaps)}"
        + "".join(f"\n  {a:%m-%d %H:%M} → {b:%m-%d %H:%M}" for a, b in gaps[:10]),
        f"RAM host {total:.0f} MB; trống MIN {lo:.0f} MB lúc {lo_at:%m-%d %H:%M}, "
        f"p5 {percentile(vals, 0.05):.0f} MB, trung vị {percentile(vals, 0.5):.0f} MB",
    ]
    swap = [v for _, v in series.get(("host", "swap_used_mb"), [])]
    if swap:
        out.append(f"Swap dùng MAX {max(swap):.0f} MB")
    steal = [v for _, v in series.get(("host", "cpu_steal"), [])]
    if steal:
        out.append(
            f"CPU steal MAX {max(steal):.0f}%, p95 {percentile(steal, 0.95):.0f}%"
        )
    load1 = [v for _, v in series.get(("host", "load1"), [])]
    if load1:
        out.append(f"Load1 MAX {max(load1):.2f}, p95 {percentile(load1, 0.95):.2f}")
    disk = [v for _, v in series.get(("host", "disk_root_used_pct"), [])]
    if disk:
        out.append(f"Đĩa / dùng {disk[0]:.0f}% → {disk[-1]:.0f}%")

    out.append("Container (RAM MB: max / p95; CPU %: p95):")
    names = sorted({e for e, m in series if e != "host" and m == "mem_mb"})
    for n in names:
        mem = [v for _, v in series[(n, "mem_mb")]]
        cpu = [v for _, v in series.get((n, "cpu_pct"), [])]
        miss = len(times) - len(mem)
        out.append(
            f"  {n:<28} {max(mem):7.0f} / {percentile(mem, 0.95):7.0f}   "
            f"CPU {percentile(cpu, 0.95) if cpu else float('nan'):6.1f}"
            + (
                f"   (thiếu {miss} mẫu — container chết/khởi động lại?)"
                if miss > 0
                else ""
            )
        )

    verdict = (
        f"NÂNG r7g.large: RAM trống MIN {lo:.0f} MB < {RAM_FLOOR_MB} MB (V3.4)"
        if lo < RAM_FLOOR_MB
        else f"Về RAM: GIỮ t4g.large (trống MIN {lo:.0f} MB ≥ {RAM_FLOOR_MB} MB)"
    )
    out.append(f"KẾT LUẬN RAM: {verdict}")
    out.append(
        "CPU credit: xem CloudWatch EC2 → CPUCreditBalance cùng khoảng đo "
        "(tụt về 0 → nâng, V3.4); không đo được từ trong máy."
    )
    if gaps:
        out.append("CẢNH BÁO: có lỗ mẫu — kết luận chưa phủ đủ khoảng đo.")
    return out


def main(argv: List[str]) -> int:
    if not argv:
        print("Dùng: python3 -m deploy.summarize_resources <file.csv> ...")
        return 2
    try:
        lines = summarize(load(argv))
    except (ValueError, KeyError, OSError) as e:
        print(f"LỖI  {e}")
        return 1
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
