"""
trader/run.py

Vòng chạy trader (thiết kế file 19 §3–§5, §8), mỗi TICK_S giây, với mỗi ví bật
auto-trade hoặc còn vị thế:

  1. Đối soát (reconcile_wallet) → ghi cập nhật + events → cảnh báo.
     Ví TẮT vẫn đối soát: tắt không đóng vị thế đang mở (§6).
  2. Ví tắt → dừng ở đây.
  3. Dòng `opening` (lần trước dừng giữa chừng): còn trong OPEN_RETRY_WINDOW_S
     từ lúc quyết → chạy lại open_position với ĐÚNG đầu vào đã ghi; quá cửa sổ
     mà sàn không có lệnh entry → `aborted` (không vào muộn với giá/SL cũ).
  4. Tín hiệu người dùng được gửi, chưa quyết, as_of ≥ lần bật auto-trade gần
     nhất → đọc sàn (vị thế, số dư, mark, filters) → rules.decide → ghi quyết
     định (TRƯỚC khi gửi lệnh) → open_position → ghi kết quả.
     NAKED → báo ĐỎ + tự TẮT ví; EMERGENCY_CLOSED → ĐỎ; OPEN_NO_TP → vàng.

Lời gọi sàn là sync (python-binance) → chạy qua asyncio.to_thread để không chặn
vòng sự kiện. Lỗi của một ví: log traceback + báo ĐỎ, sang ví kế (không nuốt:
vẫn có dấu vết, và lượt sau thử lại). Riêng lỗi đọc ảnh chụp sàn đầu vòng
(SnapshotUnknown, vô hại): chỉ báo ĐỎ khi lặp TRANSIENT_RED_AFTER vòng liên tiếp.
Cảnh báo đi qua AlertDeduper: lỗi kéo dài chỉ báo 1 lần + 1 tin "hết lặp";
log vẫn ghi mọi lần.

Chạy: python -m trader.run   (env: trader/config.py)
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Callable, Optional

from data_pipeline.logger import get_logger
from trader import store
from trader.engine import (
    EMERGENCY_CLOSED,
    NAKED,
    OPEN_NO_TP,
    Event,
    OpenAborted,
    client_ids,
    open_position,
)
from trader.reconcile import RED, YELLOW, SnapshotUnknown, reconcile_wallet
from trader.rules import ENTER, TRADER_VERSION, DecisionInput, SignalIn, decide

logger = get_logger(__name__)

TICK_S = 60
GREEN = "green"  # chỉ AlertDeduper dùng: tin "hết lặp"
# TẠM (đoán, chưa đo): sau 10 phút từ lúc quyết, giá đã có thể đi xa entry của
# quyết định; vào muộn hơn là trade một tín hiệu khác với tín hiệu đã gửi.
OPEN_RETRY_WINDOW_S = 600

AlertFn = Callable[[str, str], None]  # (mức, nội dung)


# Lỗi đọc ảnh chụp sàn (SnapshotUnknown) chỉ báo ĐỎ từ vòng liên tiếp thứ 3
# (= 3 phút ở TICK_S 60). Đo 17–26/12: 12 lần, mỗi lần đúng 1 vòng, vòng sau ok
# (nhật ký bug 2026-12-26). 3 < 5 phút của check_trader (dag_monitor): sàn chết
# thật thì cảnh báo trader vẫn tới trước monitor.
TRANSIENT_RED_AFTER = 3


class TransientReadGate:
    """Đếm theo ví số vòng LIÊN TIẾP lỗi SnapshotUnknown.

    Chỉ SnapshotUnknown được hoãn (vòng chưa ghi gì, xem docstring lớp đó); mọi
    lỗi khác vẫn báo ĐỎ ngay như trước. Ví chạy xong vòng → về 0. Lỗi khác cũng
    về 0 (đã báo ĐỎ, chuỗi "đọc lỗi tạm thời" coi như đứt). Trạng thái trong RAM:
    khởi động lại → đếm từ 0, chậm báo tối đa thêm 2 vòng (chấp nhận).
    Tin đỏ có nội dung CỐ ĐỊNH để AlertDeduper gộp các vòng sau thành 1 tin
    + tin ✅ "hết lặp" khi sàn đọc được lại."""

    def __init__(self, red_after: int = TRANSIENT_RED_AFTER):
        if red_after < 1:
            raise ValueError("red_after phải ≥ 1")
        self.red_after = red_after
        self._streak: dict[int, int] = {}

    def ok(self, wallet_id: int) -> None:
        self._streak.pop(wallet_id, None)

    def failed(
        self, wallet_id: int, wallet_name: str, e: BaseException
    ) -> Optional[str]:
        """Trả nội dung tin ĐỎ cần gửi, hoặc None = chỉ log."""
        if not isinstance(e, SnapshotUnknown):
            self._streak.pop(wallet_id, None)
            return f"ví {wallet_name}: vòng lỗi {type(e).__name__} (xem log trader)"
        n = self._streak.get(wallet_id, 0) + 1
        self._streak[wallet_id] = n
        if n < self.red_after:
            logger.warning(
                f"[TRADER] ví {wallet_name}: đọc sàn lỗi tạm thời ({e.what}), "
                f"vòng {n}/{self.red_after}, chưa báo"
            )
            return None
        return (
            f"ví {wallet_name}: không đọc được sàn ≥ {self.red_after} vòng liên tiếp "
            f"({type(e).__name__}, xem log trader)"
        )


@dataclass
class CycleReport:
    wallets: int = 0
    decisions: int = 0
    entered: int = 0
    aborted_opens: int = 0
    abandoned: int = 0
    snapshots: int = 0
    errors: list[str] = field(default_factory=list)


def _decision_input(ex, sig: SignalIn, clock) -> DecisionInput:
    """Đọc sàn NGAY trước khi quyết (đầu vào được ghi nguyên vào event)."""
    positions = ex.positions()
    bal = ex.balance()
    mark = ex.mark_price(sig.coin)
    filters = ex.filters(sig.coin)
    return DecisionInput(
        signal=sig,
        now=store.ts_to_naive_utc(clock()),
        mark_price=mark,
        equity=bal.wallet,
        available=bal.available,
        open_coins=frozenset(positions),
        filters=filters,
    )


async def _open(sf, ex, w, inp, dec, *, clock, alert, open_kw, fresh: bool) -> bool:
    """Mở 1 vị thế + ghi DB. Trả True nếu ví vừa bị tự tắt (dừng ví này)."""
    sid = inp.signal.signal_id
    try:
        res = await asyncio.to_thread(
            open_position, ex, w.id, inp, dec, clock=clock, **open_kw
        )
    except OpenAborted as e:
        async with sf() as s:
            await store.record_events(s, w.id, sid, inp.trader_version, e.events)
        cause = type(e.__cause__).__name__ if e.__cause__ else "?"
        msg = f"ví {w.name}: mở {inp.signal.coin} (tín hiệu {sid}) dừng giữa chừng ({cause})"
        if fresh:  # lần thử lại trong cửa sổ chỉ log, tránh báo mỗi phút
            alert(YELLOW, msg + ", sẽ thử lại")
        logger.warning(f"[TRADER] {msg}")
        return False
    async with sf() as s:
        await store.record_open_result(s, w.id, sid, inp.trader_version, res)
    tag = f"ví {w.name}: {inp.signal.coin} (tín hiệu {sid})"
    if res.status == NAKED:
        alert(RED, f"{tag}: VỊ THẾ KHÔNG CÓ SL, đóng khẩn cấp lỗi → TẮT ví, xử lý tay")
        async with sf() as s:
            await store.set_autotrade(
                s,
                w.id,
                False,
                reason=f"naked tín hiệu {sid}",
                trader_version=TRADER_VERSION,
            )
        return True
    if res.status == EMERGENCY_CLOSED:
        alert(RED, f"{tag}: đặt SL lỗi → đã đóng khẩn cấp")
    elif res.status == OPEN_NO_TP:
        alert(YELLOW, f"{tag}: mở có SL nhưng thiếu TP (đóng ở 72 giờ)")
    return False


async def _maybe_snapshot(sf, ex, w, *, clock, report) -> None:
    """Ảnh chụp số dư mỗi giờ (file 19 §9: đường số dư, drawdown). Mốc lấy từ
    DB (lần chụp cuối) nên khởi động lại không mất nhịp, không cần trạng thái."""
    async with sf() as s:
        last = await store.last_snapshot_ts(s, w.id)
    now_ts = clock()
    if last is not None and int(now_ts // 3600) <= int(last // 3600):
        return
    bal = await asyncio.to_thread(ex.balance)
    positions = await asyncio.to_thread(ex.positions)
    unreal = sum((p.unrealized for p in positions.values()), Decimal(0))
    async with sf() as s:
        await store.record_balance(s, w.id, bal, unreal, ts=now_ts)
    report.snapshots += 1


async def _resume(sf, ex, w, o, *, clock, alert, open_kw, report) -> bool:
    sid = o.inp.signal.signal_id
    if clock() - o.decided_ts <= OPEN_RETRY_WINDOW_S:
        return await _open(
            sf, ex, w, o.inp, o.decision, clock=clock, alert=alert, open_kw=open_kw,
            fresh=False,
        )  # fmt: skip
    # Quá cửa sổ: chỉ bỏ khi sàn KHÔNG có lệnh entry (có thì mở tiếp cho đủ SL).
    cid = client_ids(w.id, sid)["in"]
    order = await asyncio.to_thread(ex.get_order, o.inp.signal.coin, cid)
    if order is not None:
        return await _open(
            sf, ex, w, o.inp, o.decision, clock=clock, alert=alert, open_kw=open_kw,
            fresh=False,
        )  # fmt: skip
    ev = Event(
        clock(),
        "open_abandoned",
        {"window_s": str(OPEN_RETRY_WINDOW_S), "client_id": cid},
    )
    async with sf() as s:
        await store.abandon_opening(s, w.id, sid, o.inp.trader_version, [ev])
    report.abandoned += 1
    alert(
        YELLOW,
        f"ví {w.name}: bỏ tín hiệu {sid} ({o.inp.signal.coin}): không mở được trong "
        f"{OPEN_RETRY_WINDOW_S // 60} phút (aborted)",
    )
    return False


async def _run_wallet(sf, w, *, strategy_version, make_exchange, alert, clock, sleep,
                      open_kw, report) -> None:  # fmt: skip
    ex = make_exchange(w)
    async with sf() as s:
        trades = await store.live_trades(s, w.id)
        opening = await store.opening_trades(s, w.id)
    rep = await asyncio.to_thread(
        reconcile_wallet,
        ex,
        w.id,
        [t for t in trades if t.status != store.OPENING],
        opening_symbols=frozenset(o.inp.signal.coin for o in opening),
        clock=clock,
        sleep=sleep,
    )
    async with sf() as s:
        for u in rep.updates:
            await store.apply_trade_update(
                s,
                w.id,
                u.signal_id,
                u.trader_version,
                u.from_status,
                u.values,
                u.events,
            )
        await store.record_events(s, w.id, None, TRADER_VERSION, rep.wallet_events)
    for level, msg in rep.alerts:
        alert(level, f"ví {w.name}: {msg}")
    await _maybe_snapshot(sf, ex, w, clock=clock, report=report)
    if not w.autotrade:
        return

    for o in opening:
        if await _resume(
            sf, ex, w, o, clock=clock, alert=alert, open_kw=open_kw, report=report
        ):
            return

    async with sf() as s:
        since = await store.autotrade_since(s, w.id)
        pending = await store.undecided_signals(s, w.id, strategy_version, since)
    for p in pending:
        inp = await asyncio.to_thread(_decision_input, ex, p.signal, clock)
        dec = decide(inp)
        async with sf() as s:
            await store.record_decision(s, w.id, inp, dec, ts=clock())
        report.decisions += 1
        if dec.action != ENTER:
            continue
        report.entered += 1
        if await _open(
            sf, ex, w, inp, dec, clock=clock, alert=alert, open_kw=open_kw, fresh=True
        ):
            return


async def run_once(
    sf,
    *,
    strategy_version: str,
    make_exchange: Callable,
    alert: AlertFn,
    gate: TransientReadGate,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
    open_kw: Optional[dict] = None,
    started_at: Optional[datetime] = None,
) -> CycleReport:
    """started_at (lúc tiến trình khởi động) có → ghi nhịp bot_heartbeat cuối vòng.
    gate BẮT BUỘC và phải sống qua các vòng (tạo mới mỗi vòng = không bao giờ
    đủ số vòng liên tiếp → lỗi đọc sàn kéo dài không bao giờ báo đỏ)."""
    report = CycleReport()
    open_kw = {"sleep": sleep, **(open_kw or {})}
    async with sf() as s:
        wallets = await store.wallets_to_run(s)
    report.wallets = len(wallets)
    for w in wallets:
        try:
            await _run_wallet(
                sf, w, strategy_version=strategy_version, make_exchange=make_exchange,
                alert=alert, clock=clock, sleep=sleep, open_kw=open_kw, report=report,
            )  # fmt: skip
        except Exception as e:
            logger.error(f"[TRADER] ví {w.name}: vòng lỗi", exc_info=True)
            report.errors.append(f"{w.name}: {type(e).__name__}")
            msg = gate.failed(w.id, w.name, e)
            if msg is not None:
                alert(RED, msg)
        else:
            gate.ok(w.id)
    if started_at is not None:
        async with sf() as s:
            await store.record_heartbeat(
                s,
                started_at=started_at,
                now=store.ts_to_naive_utc(clock()),
                error=report.errors[0] if report.errors else None,
            )
    return report


# ---------------------------------------------------------------- tiến trình


def make_alert() -> AlertFn:
    from agent.alerting import send_alert

    icons = {RED: "🔴", YELLOW: "🟡", GREEN: "✅"}

    def alert(level: str, msg: str) -> None:
        text = f"[trader] {icons.get(level, '')} {msg}"
        logger.warning(text)
        try:
            send_alert(text)
        except Exception as e:
            # Kênh báo hỏng không được làm dừng trader; tên lớp thôi (URL có token).
            logger.error(f"[TRADER] gửi cảnh báo lỗi ({type(e).__name__})")

    return alert


# Một cảnh báo coi là "hết" sau 5 vòng liên tiếp không xuất hiện (= ngưỡng nhịp
# check_trader 5 phút). TẠM, chưa đo: chưa có dữ liệu về độ chập chờn testnet.
ALERT_CLEAR_CYCLES = 5


class AlertDeduper:
    """Chặn cảnh báo LẶP mỗi vòng (7 chỗ gọi lặp khi sự cố kéo dài: ví lỗi, DB
    lỗi, vị thế lạ, đóng lỗi…; testnet bảo trì 2 giờ ≈ 120 tin).

    Khoá = (mức, nội dung) nguyên văn. Lần đầu → gửi. Còn xuất hiện trong
    ALERT_CLEAR_CYCLES vòng gần nhất → chỉ log. Vắng đủ ALERT_CLEAR_CYCLES vòng
    → bỏ khỏi danh sách; CHỈ khi đã chặn ít nhất 1 lần mới gửi tin "hết lặp"
    (cảnh báo một lần như "đã đóng khẩn cấp" không sinh tin ✅ khó hiểu).
    Nội dung đổi (vd lớp lỗi khác) = khoá mới = gửi. Trạng thái trong RAM:
    khởi động lại trader thì báo lại từ đầu (chấp nhận: thà thừa 1 tin).
    Vẫn sống sau check_trader của dag_monitor: check đó chỉ thấy lỗi ghi vào
    nhịp, không thấy cảnh báo đối soát (vị thế lạ, lối ra không rõ)."""

    def __init__(self, send: AlertFn, clear_cycles: int = ALERT_CLEAR_CYCLES):
        if clear_cycles < 1:
            raise ValueError("clear_cycles phải ≥ 1")
        self._send = send
        self._clear = clear_cycles
        self._cycle = 0
        # khoá → [vòng thấy gần nhất, số lần đã chặn]
        self._active: dict[tuple[str, str], list[int]] = {}

    def __call__(self, level: str, msg: str) -> None:
        key = (level, msg)
        st = self._active.get(key)
        if st is None:
            self._active[key] = [self._cycle, 0]
            self._send(level, msg)
            return
        st[0] = self._cycle
        st[1] += 1
        logger.warning(f"[TRADER] (đã báo, chặn lặp lần {st[1]}) {msg}")

    def end_cycle(self) -> None:
        """Gọi cuối MỖI vòng (kể cả vòng lỗi ngoài ví)."""
        for key, (seen, suppressed) in list(self._active.items()):
            if self._cycle - seen >= self._clear:  # vòng seen+1..cycle đều vắng
                del self._active[key]
                if suppressed:
                    self._send(
                        GREEN,
                        f"hết lặp ({self._clear} vòng không thấy, đã chặn "
                        f"{suppressed} lần): {key[1]}",
                    )
        self._cycle += 1


class BinanceFactory:
    """Ví → BinanceExchange (giải mã key bằng Fernet; giữ cache filters giữa vòng)."""

    def __init__(self, fernet):
        self._f = fernet
        self._cache: dict[int, object] = {}

    def __call__(self, w):
        if w.id not in self._cache:
            from trader.crypto import decrypt
            from trader.exchange import BinanceExchange
            from trader.keys import make_demo_client

            client = make_demo_client(
                decrypt(self._f, w.api_key_enc), decrypt(self._f, w.private_key_enc)
            )
            self._cache[w.id] = BinanceExchange(client)
        return self._cache[w.id]


def preflight(ex, coins) -> None:
    """§8: dừng ngay nếu sàn không dùng được (gọi mạng thật)."""
    if ex.is_hedge_mode():
        raise RuntimeError("tài khoản đang ở hedge mode; trader cần one-way")
    for c in coins:
        ex.filters(c)  # exchangeInfo thiếu symbol → ValueError
    ex.balance()


async def main_async() -> None:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from bot.config import BOT_COINS
    from trader.config import load_settings
    from trader.crypto import make_fernet

    settings = load_settings()
    logger.info(f"[TRADER] khởi động {settings!r}, trader {TRADER_VERSION}")
    engine = create_async_engine(settings.db_dsn)
    sf = async_sessionmaker(engine, expire_on_commit=False)
    factory = BinanceFactory(make_fernet(settings.enc_key))
    alert = AlertDeduper(make_alert())
    gate = TransientReadGate()
    async with sf() as s:
        wallets = await store.wallets_to_run(s)
    for w in wallets:
        await asyncio.to_thread(preflight, factory(w), BOT_COINS)
        logger.info(f"[TRADER] preflight ví {w.name} (…{w.key_tail}) ĐẠT")
    started_at = store.ts_to_naive_utc(time.time())
    while True:
        t0 = time.monotonic()
        try:
            rep = await run_once(
                sf,
                strategy_version=settings.strategy_version,
                make_exchange=factory,
                alert=alert,
                gate=gate,
                started_at=started_at,
            )
            logger.info(f"[TRADER] vòng: {rep}")
        except Exception as e:
            # vd DB chập chờn: báo + lượt sau thử lại; nhịp không được ghi nên
            # dag_monitor tự đỏ nếu kéo dài.
            logger.error("[TRADER] vòng lỗi ngoài ví", exc_info=True)
            alert(RED, f"vòng lỗi {type(e).__name__} (xem log trader)")
        alert.end_cycle()
        await asyncio.sleep(max(1.0, TICK_S - (time.monotonic() - t0)))


def main() -> None:
    asyncio.run(main_async())


if __name__ == "__main__":
    main()
