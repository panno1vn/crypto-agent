"""
trader/compliance.py

Phiếu kiểm "làm đúng và tuân thủ" (thiết kế file 19 §13). HÀM THUẦN: chỉ đọc
events đã ghi (testnet_events) + trạng thái dòng trades; không gọi mạng, không
đọc đồng hồ. Ai có bản ghi cũng tính lại được cùng phiếu.

Mỗi kiểm cho ra ok = True (đạt) / False (trượt) / None (chưa áp dụng: vd lệnh
chưa đóng thì chưa xét lối ra). `detail` ghi số đo, để người đọc tự thẩm.

Nguồn của từng kiểm (giá trị nào do SÀN trả về, giá trị nào trader tự khai):
  C1  pushed (bộ lọc push, từ DB) vs event decision                       DB
  C2  chạy lại rules.decide trên input đã ghi == decision đã ghi          bản ghi
  C3  entry_filled.side (Query Order của sàn) đúng hướng tín hiệu         SÀN
  C4  trigger SL/TP (response algoOrder của sàn) vs giá tín hiệu ≤ 1 tick SÀN
  C5  qty chạy lại == qty quyết định == entry_filled.qty (executedQty)    bản ghi + SÀN
  C6  đòn bẩy (response POST leverage) ≤ 5 và = quyết định                SÀN
      ISOLATED: CHỈ là yêu cầu đã gửi (sàn không trả lại) → ghi rõ là tự khai
  C7  entry khớp → SL đầu tiên trên sàn ≤ NAKED_MAX_S, đối soát không lần
      nào thấy thiếu SL                                                   ts của trader
  C8  đóng bằng tp/sl/het_han/khan_cap_sl_loi; het_han trễ ≤ EXPIRE_LATE_MAX_S;
      không có reconcile_exit_unknown                                     DB + events
  C9  không lỗi huỷ lệnh mồ côi; huỷ trong ≤ ORPHAN_MAX_S sau khi phát hiện
      đóng                                                                events
Giới hạn: ts là đồng hồ của trader (time.time()), không phải của sàn. C7/C9 đo
thời gian trader THẤY, không phải thời điểm sàn ghi nhận.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timezone
from decimal import Decimal
from typing import Iterable, Optional

from trader.engine import Event
from trader.rules import ENTER, LONG, MAX_LEVERAGE, Decision, DecisionInput, decide

# Ngưỡng TẠM (đoán trước khi đo, file 19 §13): chốt sau khi chạy local và ghi
# vào trader_version. 3/12 đo được: trần 0,24 s (1 mẫu).
NAKED_MAX_S = 5.0
EXPIRE_LATE_MAX_S = 120.0
ORPHAN_MAX_S = 120.0

VALID_EXITS = ("tp", "sl", "het_han", "khan_cap_sl_loi")
CODES = ("C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8", "C9")


@dataclass(frozen=True)
class Check:
    code: str
    ok: Optional[bool]
    detail: str


@dataclass(frozen=True)
class Ticket:
    signal_id: int
    checks: tuple

    @property
    def passed(self) -> bool:
        """Không kiểm nào trượt (None = chưa áp dụng, không tính là trượt)."""
        return all(c.ok is not False for c in self.checks)

    def by_code(self) -> dict:
        return {c.code: c for c in self.checks}


def check_coverage(pushed: Iterable[int], decided: Iterable[int]) -> Check:
    """C1: mọi tín hiệu qua bộ lọc push có ĐÚNG 1 event decision cho ví.
    `decided` = signal_id của từng event decision (có thể lặp nếu lỗi)."""
    pushed = set(pushed)
    counts: dict[int, int] = {}
    for sid in decided:
        counts[sid] = counts.get(sid, 0) + 1
    missing = sorted(pushed - counts.keys())
    dup = sorted(s for s, n in counts.items() if n > 1)
    extra = sorted(counts.keys() - pushed)
    ok = not missing and not dup and not extra
    return Check(
        "C1",
        ok,
        f"tín hiệu gửi người dùng {len(pushed)}, có quyết định {len(pushed) - len(missing)}"
        + (f"; THIẾU {missing}" if missing else "")
        + (f"; TRÙNG {dup}" if dup else "")
        + (f"; NGOÀI bộ lọc {extra}" if extra else ""),
    )


def _first(events, *kinds) -> Optional[Event]:
    for e in events:
        if e.kind in kinds:
            return e
    return None


def naked_seconds(events) -> Optional[float]:
    """Giây từ lúc entry khớp tới SL đầu tiên trên sàn (C7). None khi entry chưa
    khớp hoặc chưa có SL nào. events phải theo thứ tự ts."""
    filled = _first(events, "entry_filled")
    first_sl = _first(events, "sl_placed", "sl_found")
    if filled is None or first_sl is None:
        return None
    return first_sl.ts - filled.ts


def _na(code: str, why: str) -> Check:
    return Check(code, None, why)


def _ts_of(dt) -> float:
    return dt.replace(tzinfo=timezone.utc).timestamp()


def check_trade(
    signal_id: int,
    events: list[Event],
    *,
    status: str,
    exit_reason: Optional[str],
) -> Ticket:
    """C2–C9 cho một (ví, tín hiệu). events: mọi event của tín hiệu đó, theo ts."""
    events = sorted(events, key=lambda e: e.ts)
    decs = [e for e in events if e.kind == "decision"]
    if len(decs) != 1:
        c2 = Check("C2", False, f"cần đúng 1 event decision, có {len(decs)}")
        return Ticket(
            signal_id, (c2,) + tuple(_na(c, "không có quyết định") for c in CODES[2:])
        )
    data = decs[0].data
    rec = Decision.from_json_dict(data["decision"])
    try:
        inp = DecisionInput.from_json_dict(data["input"])
        replay = decide(inp)
    except (KeyError, ValueError, TypeError) as e:
        c2 = Check("C2", False, f"không chạy lại được: {type(e).__name__}: {e}")
        return Ticket(
            signal_id,
            (c2,) + tuple(_na(c, "C2 không chạy lại được") for c in CODES[2:]),
        )
    c2 = Check(
        "C2",
        replay == rec,
        "chạy lại ra cùng quyết định"
        if replay == rec
        else f"KHÁC: ghi {rec.action}/{rec.reason}/{rec.qty}, chạy lại "
        f"{replay.action}/{replay.reason}/{replay.qty}",
    )
    if rec.action != ENTER:
        why = f"bỏ qua ({rec.reason})"
        return Ticket(signal_id, (c2,) + tuple(_na(c, why) for c in CODES[2:]))

    filled = _first(events, "entry_filled")
    if filled is None:
        if status == "aborted":
            # Quyết định vào lệnh mà không thực thi được: thất bại của trader,
            # không phải "chưa áp dụng".
            n = sum(1 for e in events if e.kind == "open_aborted")
            c3 = Check(
                "C3",
                False,
                f"quyết định vào lệnh nhưng entry không khớp, bỏ (aborted) sau {n} lần thử",
            )
            why = "aborted"
            return Ticket(signal_id, (c2, c3) + tuple(_na(c, why) for c in CODES[3:]))
        why = "entry chưa khớp"
        return Ticket(signal_id, (c2,) + tuple(_na(c, why) for c in CODES[2:]))

    sig = inp.signal
    tick = inp.filters.tick_size
    want_side = "BUY" if sig.direction == LONG else "SELL"
    checks = [c2]

    # C3 — hướng theo sàn
    got_side = filled.data.get("side")
    checks.append(
        Check(
            "C3",
            got_side == want_side == rec.side,
            f"tín hiệu {sig.direction} → cần {want_side}; sàn khớp {got_side}",
        )
    )

    # C4 — trigger SL/TP do sàn trả về
    sl_tr = [
        Decimal(e.data["trigger"])
        for e in events
        if e.kind in ("sl_placed", "sl_found")
    ]
    tp_tr = [
        Decimal(e.data["trigger"])
        for e in events
        if e.kind in ("tp_placed", "tp_found")
    ]
    sl_diff = [abs(t - sig.stop_loss) for t in sl_tr]
    tp_diff = [abs(t - sig.take_profit) for t in tp_tr]
    c4_ok = bool(sl_tr) and bool(tp_tr) and all(d <= tick for d in sl_diff + tp_diff)
    missing = [n for n, v in (("SL", sl_tr), ("TP", tp_tr)) if not v]
    checks.append(
        Check(
            "C4",
            c4_ok,
            f"tick {tick}; SL chênh {[str(d) for d in sl_diff]}, "
            f"TP chênh {[str(d) for d in tp_diff]}"
            + (f"; KHÔNG có {'/'.join(missing)} trên sàn" if missing else ""),
        )
    )

    # C5 — khối lượng
    fill_qty = Decimal(filled.data["qty"])
    checks.append(
        Check(
            "C5",
            replay.qty == rec.qty == fill_qty,
            f"chạy lại {replay.qty}, quyết định {rec.qty}, sàn khớp {fill_qty}"
            + (" (bị trần ký quỹ)" if rec.capped_by_margin else ""),
        )
    )

    # C6 — đòn bẩy (sàn) + ký quỹ (tự khai)
    lev_ev = _first(events, "leverage_set")
    lev = None if lev_ev is None else int(lev_ev.data["leverage"])
    checks.append(
        Check(
            "C6",
            lev is not None and lev <= MAX_LEVERAGE and lev == rec.leverage,
            f"đòn bẩy sàn trả {lev} (trần {MAX_LEVERAGE}); ISOLATED: đã yêu cầu, "
            "chưa đọc lại từ sàn",
        )
    )

    # C7 — thời gian vị thế không có SL
    naked = naked_seconds(events)
    missing_seen = sum(1 for e in events if e.kind == "reconcile_sl_missing")
    if naked is None:
        c7 = Check("C7", False, "không có SL nào trên sàn sau khi entry khớp")
    else:
        c7 = Check(
            "C7",
            naked <= NAKED_MAX_S and missing_seen == 0,
            f"trần {naked:.2f} s (ngưỡng tạm {NAKED_MAX_S} s); đối soát thấy thiếu "
            f"SL {missing_seen} lần",
        )
    checks.append(c7)

    # C8 — lối ra
    unknown_exit = sum(1 for e in events if e.kind == "reconcile_exit_unknown")
    if unknown_exit:
        checks.append(
            Check(
                "C8", False, f"đối soát {unknown_exit} lần không xác định được lối ra"
            )
        )
    elif status != "closed":
        checks.append(_na("C8", f"chưa đóng ({status})"))
    elif exit_reason not in VALID_EXITS:
        checks.append(Check("C8", False, f"lối ra {exit_reason!r} không hợp lệ"))
    elif exit_reason == "het_han":
        sent = _first(events, "close_sent")
        if sent is None:
            checks.append(Check("C8", False, "het_han mà không có event close_sent"))
        else:
            late = sent.ts - _ts_of(sig.as_of) - 72 * 3600
            checks.append(
                Check(
                    "C8",
                    0 <= late <= EXPIRE_LATE_MAX_S,
                    f"het_han, đóng sau mốc 72 giờ {late:.0f} s "
                    f"(ngưỡng tạm {EXPIRE_LATE_MAX_S:.0f} s)",
                )
            )
    elif exit_reason == "khan_cap_sl_loi":
        em = _first(events, "emergency_closed", "reconcile_closed")
        checks.append(
            Check(
                "C8",
                em is not None,
                "đóng khẩn cấp, lý do "
                + ("—" if em is None else em.data.get("reason", "?")),
            )
        )
    else:
        checks.append(Check("C8", True, f"đóng bằng {exit_reason.upper()}"))

    # C9 — lệnh mồ côi
    if status != "closed":
        checks.append(_na("C9", f"chưa đóng ({status})"))
    else:
        errs = sum(1 for e in events if e.kind == "orphan_cancel_error")
        closed_ev = _first(events, "reconcile_closed", "emergency_closed", "close_sent")
        cancels = [e for e in events if e.kind == "orphan_canceled"]
        delays = [e.ts - closed_ev.ts for e in cancels] if closed_ev is not None else []
        slow = [d for d in delays if d > ORPHAN_MAX_S]
        checks.append(
            Check(
                "C9",
                errs == 0 and not slow,
                f"huỷ {len(cancels)} lệnh còn lại, chậm nhất "
                f"{max(delays) if delays else 0:.1f} s (ngưỡng tạm {ORPHAN_MAX_S:.0f} s); "
                f"lỗi huỷ {errs}",
            )
        )
    return Ticket(signal_id, tuple(checks))
