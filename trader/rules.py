"""
trader/rules.py

Luật vào lệnh `t1` cho một tín hiệu trên một ví. HÀM THUẦN: không gọi mạng, không
đọc đồng hồ, không đọc env. Mọi đầu vào đi qua `DecisionInput`, được ghi nguyên
vào nhật ký sự kiện. Nhờ vậy người ngoài chạy lại `decide()` trên bản ghi đã niêm
phong phải ra đúng quyết định cũ (kiểm C2: "bỏ qua vì luật, không phải vì lỗi").

Thứ tự luật (dừng ở luật đầu tiên khớp):
  1. Ví đã có vị thế mở cho coin này                 → bỏ qua `da_co_vi_the`
  2. now − as_of > MAX_SIGNAL_AGE (giống bot/push.py) → bỏ qua `qua_han`
  3. Mark price đã chạm/vượt trigger SL hoặc TP      → bỏ qua `gia_da_chay`
     (đặt lệnh điều kiện lúc này sẽ khớp ngay hoặc bị sàn từ chối)
  4. Khối lượng sau làm tròn XUỐNG < minQty/minNotional → bỏ qua `qua_nho`
  5. Còn lại → vào lệnh MARKET; SL/TP = giá tín hiệu làm tròn theo tickSize.

Khối lượng (D2): rủi ro RISK_PCT vốn mỗi lệnh, tính từ mark price (giá dự kiến
khớp) tới trigger SL. Không vượt quá ký quỹ khả dụng × MAX_LEVERAGE × MARGIN_BUFFER;
khi bị chặn bởi ký quỹ thì rủi ro thật < 1 %, và `capped_by_margin=True` ghi lại
lý do để kiểm C5 không coi là sai. Rủi ro không gồm phí (2 × 0,04–0,05 % notional).

Đầu vào sai (hướng lạ, SL/TP sai phía, số âm, datetime có tz, tín hiệu ở tương
lai) → ValueError. Đó là dữ liệu hỏng, không phải lý do "bỏ qua" (fail loudly).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_FLOOR, ROUND_HALF_EVEN, Decimal
from typing import Any, Optional

TRADER_VERSION = "t1"

# Phải bằng bot.push.PUSH_MAX_AGE: trader trade đúng những tín hiệu người dùng
# nhận. Không import bot.push ở đây (kéo theo DB/Telegram); test giữ hai giá trị
# bằng nhau.
MAX_SIGNAL_AGE = timedelta(hours=2)
RISK_PCT = Decimal("0.01")
MAX_LEVERAGE = 5
# Chừa 5 % ký quỹ cho phí và chênh giá khớp, tránh sàn từ chối vì thiếu ký quỹ.
MARGIN_BUFFER = Decimal("0.95")

ENTER = "enter"
SKIP = "skip"
DA_CO_VI_THE = "da_co_vi_the"
QUA_HAN = "qua_han"
GIA_DA_CHAY = "gia_da_chay"
QUA_NHO = "qua_nho"
SKIP_REASONS = (DA_CO_VI_THE, QUA_HAN, GIA_DA_CHAY, QUA_NHO)

LONG = "long"
SHORT = "short"


def _dec(x: Any, name: str) -> Decimal:
    if isinstance(x, float):
        # float mang sai số nhị phân (0.1 → 0.1000000000000000055…); giá trong
        # sổ là DECIMAL(20,8) và sàn trả chuỗi, nên chỉ nhận Decimal/str/int.
        raise TypeError(f"{name}: không nhận float, dùng Decimal hoặc str")
    d = Decimal(x)
    if not d.is_finite():
        raise ValueError(f"{name} không hữu hạn: {x!r}")
    return d


def _pos(x: Any, name: str) -> Decimal:
    d = _dec(x, name)
    if d <= 0:
        raise ValueError(f"{name} phải > 0, nhận {d}")
    return d


def _naive(t: datetime, name: str) -> datetime:
    if not isinstance(t, datetime):
        raise TypeError(f"{name} phải là datetime")
    if t.tzinfo is not None:
        raise ValueError(f"{name} phải là naive UTC (quy ước repo), nhận tz={t.tzinfo}")
    return t


def floor_to_step(x: Decimal, step: Decimal) -> Decimal:
    """Làm tròn XUỐNG về bội số của step (khối lượng: không bao giờ tăng rủi ro)."""
    return (x / step).to_integral_value(rounding=ROUND_FLOOR) * step


def round_to_tick(x: Decimal, tick: Decimal) -> Decimal:
    """Làm tròn về bội số GẦN NHẤT của tick (giá trigger: lệch ≤ ½ tick)."""
    return (x / tick).to_integral_value(rounding=ROUND_HALF_EVEN) * tick


@dataclass(frozen=True)
class SignalIn:
    signal_id: int
    coin: str  # dạng cặp Binance, vd "BTCUSDT" (giống signal_log.coin)
    direction: str
    entry_price: Decimal
    stop_loss: Decimal
    take_profit: Decimal
    as_of: datetime

    def __post_init__(self) -> None:
        if self.direction not in (LONG, SHORT):
            raise ValueError(f"tín hiệu {self.signal_id}: hướng {self.direction!r}")
        e = _pos(self.entry_price, "entry_price")
        sl = _pos(self.stop_loss, "stop_loss")
        tp = _pos(self.take_profit, "take_profit")
        ok = (sl < e < tp) if self.direction == LONG else (tp < e < sl)
        if not ok:
            raise ValueError(
                f"tín hiệu {self.signal_id} ({self.direction}): SL/TP sai phía "
                f"(sl={sl}, entry={e}, tp={tp})"
            )
        _naive(self.as_of, "as_of")


@dataclass(frozen=True)
class SymbolFilters:
    """Bộ lọc của symbol lấy từ exchangeInfo LÚC quyết (ghi lại để chạy lại)."""

    step_size: Decimal  # LOT_SIZE.stepSize (MARKET_LOT_SIZE nếu khác)
    tick_size: Decimal  # PRICE_FILTER.tickSize
    min_qty: Decimal
    min_notional: Decimal  # MIN_NOTIONAL.notional

    def __post_init__(self) -> None:
        for name in ("step_size", "tick_size", "min_qty", "min_notional"):
            _pos(getattr(self, name), name)


@dataclass(frozen=True)
class DecisionInput:
    signal: SignalIn
    now: datetime
    mark_price: Decimal
    equity: Decimal  # tổng số dư ví (USDT) — gốc tính rủi ro
    available: Decimal  # ký quỹ khả dụng (USDT) — trần khối lượng
    open_coins: frozenset = field(default_factory=frozenset)
    filters: Optional[SymbolFilters] = None
    trader_version: str = TRADER_VERSION

    def __post_init__(self) -> None:
        _naive(self.now, "now")
        if self.signal.as_of > self.now:
            raise ValueError(
                f"tín hiệu {self.signal.signal_id} ở tương lai: "
                f"as_of={self.signal.as_of} > now={self.now}"
            )
        _pos(self.mark_price, "mark_price")
        _pos(self.equity, "equity")
        if _dec(self.available, "available") < 0:
            raise ValueError(f"available âm: {self.available}")
        if self.filters is None:
            raise ValueError("thiếu filters của symbol (exchangeInfo)")
        if self.trader_version != TRADER_VERSION:
            # Chạy lại bản ghi của version khác bằng luật hiện hành là so táo với cam.
            raise ValueError(
                f"bản ghi của trader {self.trader_version!r}, luật đang là "
                f"{TRADER_VERSION!r}"
            )

    def to_json_dict(self) -> dict:
        s, f = self.signal, self.filters
        return {
            "trader_version": self.trader_version,
            "signal": {
                "signal_id": s.signal_id,
                "coin": s.coin,
                "direction": s.direction,
                "entry_price": str(s.entry_price),
                "stop_loss": str(s.stop_loss),
                "take_profit": str(s.take_profit),
                "as_of": s.as_of.isoformat(),
            },
            "now": self.now.isoformat(),
            "mark_price": str(self.mark_price),
            "equity": str(self.equity),
            "available": str(self.available),
            "open_coins": sorted(self.open_coins),
            "filters": {
                "step_size": str(f.step_size),
                "tick_size": str(f.tick_size),
                "min_qty": str(f.min_qty),
                "min_notional": str(f.min_notional),
            },
        }

    @classmethod
    def from_json_dict(cls, d: dict) -> "DecisionInput":
        s, f = d["signal"], d["filters"]  # thiếu khoá → KeyError, không mặc định
        return cls(
            signal=SignalIn(
                signal_id=int(s["signal_id"]),
                coin=s["coin"],
                direction=s["direction"],
                entry_price=Decimal(s["entry_price"]),
                stop_loss=Decimal(s["stop_loss"]),
                take_profit=Decimal(s["take_profit"]),
                as_of=datetime.fromisoformat(s["as_of"]),
            ),
            now=datetime.fromisoformat(d["now"]),
            mark_price=Decimal(d["mark_price"]),
            equity=Decimal(d["equity"]),
            available=Decimal(d["available"]),
            open_coins=frozenset(d["open_coins"]),
            filters=SymbolFilters(
                step_size=Decimal(f["step_size"]),
                tick_size=Decimal(f["tick_size"]),
                min_qty=Decimal(f["min_qty"]),
                min_notional=Decimal(f["min_notional"]),
            ),
            trader_version=d["trader_version"],
        )


@dataclass(frozen=True)
class Decision:
    action: str  # ENTER | SKIP
    reason: Optional[str] = None  # một trong SKIP_REASONS khi SKIP
    side: Optional[str] = None  # "BUY" | "SELL" (lệnh entry)
    qty: Optional[Decimal] = None
    sl_trigger: Optional[Decimal] = None
    tp_trigger: Optional[Decimal] = None
    leverage: Optional[int] = None
    capped_by_margin: bool = False
    risk_amount: Optional[Decimal] = None  # qty × |mark − sl_trigger| (USDT)

    def to_json_dict(self) -> dict:
        def s(x):
            return None if x is None else str(x)

        return {
            "action": self.action,
            "reason": self.reason,
            "side": self.side,
            "qty": s(self.qty),
            "sl_trigger": s(self.sl_trigger),
            "tp_trigger": s(self.tp_trigger),
            "leverage": self.leverage,
            "capped_by_margin": self.capped_by_margin,
            "risk_amount": s(self.risk_amount),
        }

    @classmethod
    def from_json_dict(cls, d: dict) -> "Decision":
        def dec(k):
            return None if d[k] is None else Decimal(d[k])  # thiếu khoá → KeyError

        return cls(
            action=d["action"],
            reason=d["reason"],
            side=d["side"],
            qty=dec("qty"),
            sl_trigger=dec("sl_trigger"),
            tp_trigger=dec("tp_trigger"),
            leverage=d["leverage"],
            capped_by_margin=d["capped_by_margin"],
            risk_amount=dec("risk_amount"),
        )


def _skip(reason: str) -> Decision:
    return Decision(action=SKIP, reason=reason)


def decide(inp: DecisionInput) -> Decision:
    sig, f, mark = inp.signal, inp.filters, inp.mark_price

    if sig.coin in inp.open_coins:
        return _skip(DA_CO_VI_THE)
    if inp.now - sig.as_of > MAX_SIGNAL_AGE:
        return _skip(QUA_HAN)

    sl = round_to_tick(sig.stop_loss, f.tick_size)
    tp = round_to_tick(sig.take_profit, f.tick_size)
    if sig.direction == LONG:
        ran = mark <= sl or mark >= tp
    else:
        ran = mark >= sl or mark <= tp
    if ran:
        return _skip(GIA_DA_CHAY)

    dist = abs(mark - sl)  # > 0: luật 3 đã loại mark == sl
    qty_risk = inp.equity * RISK_PCT / dist
    qty_cap = inp.available * MAX_LEVERAGE * MARGIN_BUFFER / mark
    capped = qty_cap < qty_risk
    qty = floor_to_step(min(qty_risk, qty_cap), f.step_size)
    if qty < f.min_qty or qty * mark < f.min_notional:
        return _skip(QUA_NHO)

    return Decision(
        action=ENTER,
        side="BUY" if sig.direction == LONG else "SELL",
        qty=qty,
        sl_trigger=sl,
        tp_trigger=tp,
        leverage=MAX_LEVERAGE,
        capped_by_margin=capped,
        risk_amount=qty * dist,
    )
