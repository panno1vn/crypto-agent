"""
trader/exchange.py

Giao diện sàn cho trader + bản Binance USDⓈ-M Futures (demo) + sàn giả trong bộ
nhớ cho test và chạy thử.

Nguồn tên field (đọc 3/12/2026, không đoán):
  - Trang docs chính thức: New Algo Order, Cancel/Query Algo Order, Query Order,
    Exchange Information, Mark Price, Futures Account Balance V3, Get Current
    Position Mode, Error Codes.
  - Model response trong SDK chính thức binance/binance-connector-python
    (derivatives_trading_usds_futures): NewOrderResponse, PositionInformationV3,
    CurrentAllAlgoOpenOrders, ChangeInitialLeverage (các trang docs này bị cắt
    khi đọc).

Ba điều rút ra từ nguồn, quyết định thiết kế:
  1. Response của New Order KHÔNG có `avgPrice`; Query Order có. Vì vậy giá khớp
     luôn lấy bằng `get_order(origClientOrderId)` sau khi đặt, cũng là đường phục
     hồi khi bot chết giữa lúc đặt lệnh (tra lại theo id tự đặt, không đặt trùng).
  2. Position V3 không còn `leverage`: đòn bẩy (kiểm C6) lấy từ response của
     POST /fapi/v1/leverage.
  3. SL/TP phải đi qua POST /fapi/v1/algoOrder (từ 2025-12-09, lệnh điều kiện
     ở /fapi/v1/order trả -4120). `closePosition=true` không đi cùng
     `quantity`/`reduceOnly`.

Lỗi chia 2 lớp, vì một request đặt lệnh có 3 kết cục chứ không phải 2:
  - `ExchangeError(code, msg)`: sàn TỪ CHỐI, có mã lỗi (HTTP 4xx). Lệnh chắc chắn
    không được tạo. Chỉ những mã đã biết là "không sao" mới được nuốt (vd -4046
    "No need to change margin type"); mọi mã khác đi lên engine.
  - `ExchangeUnknown`: KHÔNG BIẾT lệnh có tới sàn không: timeout/mất kết nối
    (`requests`), body không phải JSON (`BinanceRequestException`), HTTP 5xx, mã
    -1006/-1007. Trang General Info của Binance: 5XX "the execution status is
    UNKNOWN and could have been a success". Bên gọi phải tra lại theo client id
    tự đặt trước khi đặt lại, không được coi là "đã từ chối".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Optional, Protocol

from trader.rules import SymbolFilters

QUOTE = "USDT"
CLIENT_ID_RE = re.compile(r"^[\.A-Z\:/a-z0-9_-]{1,36}$")  # docs New Algo Order

# Mã lỗi (trang Error Codes)
NO_NEED_TO_CHANGE_MARGIN_TYPE = -4046
NO_SUCH_ORDER = -2013
ORDER_WOULD_IMMEDIATELY_TRIGGER = -2021
STOP_ORDER_SWITCH_ALGO = -4120
# Trang Error Codes: -1006 UNEXPECTED_RESP, -1007 TIMEOUT — "execution status unknown"
EXECUTION_UNKNOWN_CODES = (-1006, -1007)

STOP_MARKET = "STOP_MARKET"
TAKE_PROFIT_MARKET = "TAKE_PROFIT_MARKET"
FILLED = "FILLED"


class ExchangeError(Exception):
    def __init__(self, code: int, msg: str):
        super().__init__(f"Binance {code}: {msg}")
        self.code = code
        self.msg = msg


class ExchangeUnknown(Exception):
    """Không biết request có tác dụng trên sàn hay chưa (xem docstring module).
    `what` không chứa URL (URL có chữ ký của request)."""

    def __init__(self, what: str):
        super().__init__(f"Binance không rõ kết cục: {what}")
        self.what = what


def check_client_id(cid: str) -> str:
    if not CLIENT_ID_RE.match(cid):
        raise ValueError(
            f"client id không hợp lệ với sàn (1–36 ký tự [.A-Za-z:/0-9_-]): {cid!r}"
        )
    return cid


def fmt(d: Decimal) -> str:
    """Decimal → chuỗi không ký hiệu mũ (Decimal('1E-3') → '0.001')."""
    return format(d, "f")


@dataclass(frozen=True)
class Balance:
    wallet: Decimal  # `balance` (số dư ví, không gồm lãi/lỗ chưa chốt): gốc tính rủi ro
    available: Decimal  # `availableBalance`: trần ký quỹ


@dataclass(frozen=True)
class Position:
    symbol: str
    amt: Decimal  # có dấu: > 0 long, < 0 short (`positionAmt`)
    entry_price: Decimal
    unrealized: Decimal = Decimal(0)  # `unRealizedProfit` (Position V3, model SDK)


@dataclass(frozen=True)
class OrderState:
    symbol: str
    order_id: int
    client_id: str
    side: str
    status: str  # NEW | PARTIALLY_FILLED | FILLED | CANCELED | EXPIRED | ...
    executed_qty: Decimal
    avg_price: Decimal  # "0" khi chưa khớp


@dataclass(frozen=True)
class AlgoOrder:
    symbol: str
    algo_id: int
    client_algo_id: str
    side: str
    order_type: str  # STOP_MARKET | TAKE_PROFIT_MARKET
    trigger_price: Decimal
    status: str  # algoStatus: docs + SDK KHÔNG liệt kê giá trị (đọc 4/12) → chỉ so "NEW"
    close_position: bool
    # Query Algo Order (docs 4/12): actualOrderId "Empty string if not triggered;
    # orderId if triggered"; actualPrice "0 if not triggered; average price if
    # filled". None = response KHÔNG có key (vd response tạo lệnh) → không biết.
    actual_order_id: Optional[str] = None
    actual_price: Optional[Decimal] = None

    def fired(self) -> Optional[bool]:
        """Đã kích hoạt chưa, theo field có tài liệu; None = không biết."""
        if self.actual_order_id is None:
            return None
        return self.actual_order_id != ""


class Exchange(Protocol):
    def filters(self, symbol: str) -> SymbolFilters:
        ...

    def mark_price(self, symbol: str) -> Decimal:
        ...

    def balance(self) -> Balance:
        ...

    def positions(self) -> dict[str, Position]:
        ...

    def is_hedge_mode(self) -> bool:
        ...

    def ensure_isolated(self, symbol: str) -> None:
        ...

    def set_leverage(self, symbol: str, leverage: int) -> int:
        ...

    def market_order(
        self,
        symbol: str,
        side: str,
        qty: Decimal,
        client_id: str,
        reduce_only: bool = False,
    ) -> OrderState:
        ...

    def get_order(self, symbol: str, client_id: str) -> Optional[OrderState]:
        ...

    def place_close_algo(
        self,
        symbol: str,
        side: str,
        order_type: str,
        trigger: Decimal,
        client_algo_id: str,
    ) -> AlgoOrder:
        ...

    def open_algos(self, symbol: Optional[str] = None) -> list[AlgoOrder]:
        ...

    def get_algo(self, client_algo_id: str) -> Optional[AlgoOrder]:
        ...

    def cancel_algo(self, algo_id: int) -> None:
        ...


# ---------------------------------------------------------------- Binance


def _filters_from_symbol_info(info: dict) -> SymbolFilters:
    by_type = {f["filterType"]: f for f in info["filters"]}
    missing = {"PRICE_FILTER", "LOT_SIZE", "MIN_NOTIONAL"} - by_type.keys()
    if missing:
        raise ValueError(
            f"{info['symbol']}: exchangeInfo thiếu filter {sorted(missing)}"
        )
    lot = by_type["LOT_SIZE"]
    mlot = by_type.get("MARKET_LOT_SIZE", lot)  # entry là MARKET: lấy luật chặt hơn
    return SymbolFilters(
        step_size=max(Decimal(lot["stepSize"]), Decimal(mlot["stepSize"])),
        tick_size=Decimal(by_type["PRICE_FILTER"]["tickSize"]),
        min_qty=max(Decimal(lot["minQty"]), Decimal(mlot["minQty"])),
        min_notional=Decimal(by_type["MIN_NOTIONAL"]["notional"]),
    )


def _order_state(r: dict) -> OrderState:
    return OrderState(
        symbol=r["symbol"],
        order_id=int(r["orderId"]),
        client_id=r["clientOrderId"],
        side=r["side"],
        status=r["status"],
        executed_qty=Decimal(r["executedQty"]),
        avg_price=Decimal(r.get("avgPrice") or "0"),  # New Order không có avgPrice
    )


def _algo(r: dict) -> AlgoOrder:
    return AlgoOrder(
        symbol=r["symbol"],
        algo_id=int(r["algoId"]),
        client_algo_id=r["clientAlgoId"],
        side=r["side"],
        order_type=r["orderType"],
        trigger_price=Decimal(r["triggerPrice"]),
        status=r["algoStatus"],
        close_position=bool(r["closePosition"]),
        actual_order_id=(
            None if r.get("actualOrderId") is None else str(r["actualOrderId"])
        ),
        actual_price=(
            None if r.get("actualPrice") is None else Decimal(r["actualPrice"])
        ),
    )


class BinanceExchange:
    """Bọc `binance.client.Client` (tạo bằng trader.keys.make_demo_client)."""

    def __init__(self, client):
        from binance.exceptions import BinanceAPIException, BinanceRequestException

        self._c = client
        self._api_exc = BinanceAPIException
        self._req_exc = BinanceRequestException
        self._filters: dict[str, SymbolFilters] = {}

    def _call(self, fn, **params):
        import requests

        try:
            return fn(**params)
        except self._api_exc as e:
            # Body không phải JSON → thư viện để code = 0; JSON thiếu "code" → None.
            code = int(e.code or 0)
            if e.status_code >= 500 or code in EXECUTION_UNKNOWN_CODES:
                raise ExchangeUnknown(
                    f"HTTP {e.status_code} code={code}: {str(e.message)[:200]}"
                ) from None
            raise ExchangeError(code, str(e.message)) from None
        except self._req_exc:
            raise ExchangeUnknown("body không phải JSON") from None
        except requests.exceptions.RequestException as e:
            # Chỉ tên lớp: str(e) của requests có URL kèm chữ ký request.
            raise ExchangeUnknown(type(e).__name__) from None

    def filters(self, symbol: str) -> SymbolFilters:
        if symbol not in self._filters:
            info = self._call(self._c.futures_exchange_info)
            for s in info["symbols"]:
                if s["symbol"] == symbol:
                    self._filters[symbol] = _filters_from_symbol_info(s)
                    break
            else:
                raise ValueError(f"exchangeInfo không có {symbol}")
        return self._filters[symbol]

    def mark_price(self, symbol: str) -> Decimal:
        r = self._call(self._c.futures_mark_price, symbol=symbol)
        return Decimal(r["markPrice"])

    def balance(self) -> Balance:
        rows = [
            b
            for b in self._call(self._c.futures_account_balance)
            if b["asset"] == QUOTE
        ]
        if not rows:
            raise ValueError(f"tài khoản futures không có {QUOTE}")
        return Balance(
            wallet=Decimal(rows[0]["balance"]),
            available=Decimal(rows[0]["availableBalance"]),
        )

    def positions(self) -> dict[str, Position]:
        out = {}
        for p in self._call(self._c.futures_position_information):
            amt = Decimal(p["positionAmt"])
            if amt != 0:
                if p["symbol"] in out:
                    raise ValueError(f"{p['symbol']}: 2 dòng vị thế (hedge mode?)")
                out[p["symbol"]] = Position(
                    p["symbol"],
                    amt,
                    Decimal(p["entryPrice"]),
                    Decimal(p["unRealizedProfit"]),  # thiếu → KeyError, không coi là 0
                )
        return out

    def is_hedge_mode(self) -> bool:
        return bool(self._call(self._c.futures_get_position_mode)["dualSidePosition"])

    def ensure_isolated(self, symbol: str) -> None:
        try:
            self._call(
                self._c.futures_change_margin_type, symbol=symbol, marginType="ISOLATED"
            )
        except ExchangeError as e:
            if e.code != NO_NEED_TO_CHANGE_MARGIN_TYPE:  # đã ISOLATED sẵn → không sao
                raise

    def set_leverage(self, symbol: str, leverage: int) -> int:
        r = self._call(
            self._c.futures_change_leverage, symbol=symbol, leverage=leverage
        )
        return int(r["leverage"])

    def market_order(
        self, symbol, side, qty, client_id, reduce_only=False
    ) -> OrderState:
        params = dict(
            symbol=symbol,
            side=side,
            type="MARKET",
            quantity=fmt(qty),
            newClientOrderId=check_client_id(client_id),
            newOrderRespType="RESULT",
        )
        if reduce_only:
            params["reduceOnly"] = "true"
        return _order_state(self._call(self._c.futures_create_order, **params))

    def get_order(self, symbol, client_id) -> Optional[OrderState]:
        try:
            r = self._call(
                self._c.futures_get_order, symbol=symbol, origClientOrderId=client_id
            )
        except ExchangeError as e:
            if e.code == NO_SUCH_ORDER:
                return None
            raise
        return _order_state(r)

    def place_close_algo(
        self, symbol, side, order_type, trigger, client_algo_id
    ) -> AlgoOrder:
        if order_type not in (STOP_MARKET, TAKE_PROFIT_MARKET):
            raise ValueError(f"loại lệnh điều kiện không hỗ trợ: {order_type}")
        r = self._call(
            self._c.futures_create_algo_order,
            algoType="CONDITIONAL",
            symbol=symbol,
            side=side,
            type=order_type,
            triggerPrice=fmt(trigger),
            closePosition="true",  # không kèm quantity/reduceOnly (docs)
            workingType="MARK_PRICE",
            clientAlgoId=check_client_id(client_algo_id),
            newOrderRespType="RESULT",
        )
        return _algo(r)

    def open_algos(self, symbol=None) -> list[AlgoOrder]:
        params = {"symbol": symbol} if symbol else {}
        return [
            _algo(r) for r in self._call(self._c.futures_get_open_algo_orders, **params)
        ]

    def get_algo(self, client_algo_id) -> Optional[AlgoOrder]:
        try:
            r = self._call(self._c.futures_get_algo_order, clientAlgoId=client_algo_id)
        except ExchangeError as e:
            if e.code == NO_SUCH_ORDER:
                return None
            raise
        return _algo(r)

    def cancel_algo(self, algo_id: int) -> None:
        self._call(self._c.futures_cancel_algo_order, algoId=algo_id)


# ---------------------------------------------------------------- sàn giả


@dataclass
class FakeExchange:
    """Sàn trong bộ nhớ: lệnh MARKET khớp ngay ở mark (+ trượt giá tuỳ chọn);
    `set_mark()` kích hoạt SL/TP theo mark như sàn thật (workingType=MARK_PRICE).
    `fail(method, code, times)` bắt lỗi N lần kế tiếp để test ca hỏng.
    `fail_unknown(method, times, applied)`: ném ExchangeUnknown; applied=True thì
    lệnh VẪN được thực hiện trên sàn trước khi ném (timeout sau khi sàn nhận)."""

    marks: dict[str, Decimal]
    wallet: Decimal = Decimal("1000")
    filters_by_symbol: dict[str, SymbolFilters] = field(default_factory=dict)
    slippage: Decimal = Decimal("0")
    hedge: bool = False
    _pos: dict[str, Position] = field(default_factory=dict)
    _orders: dict[str, OrderState] = field(default_factory=dict)
    _algos: dict[str, AlgoOrder] = field(default_factory=dict)
    _fail: dict[str, list[int]] = field(default_factory=dict)
    _unknown: dict[str, list[bool]] = field(default_factory=dict)
    _next_id: int = 1
    margin_type: dict[str, str] = field(default_factory=dict)
    leverage: dict[str, int] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)

    def fail(self, method: str, code: int, times: int = 1) -> None:
        self._fail.setdefault(method, []).extend([code] * times)

    def fail_unknown(self, method: str, times: int = 1, applied: bool = False) -> None:
        self._unknown.setdefault(method, []).extend([applied] * times)

    def _enter(self, method: str) -> None:
        self.calls.append(method)
        q = self._fail.get(method)
        if q:
            raise ExchangeError(q.pop(0), f"giả lập lỗi {method}")
        u = self._unknown.get(method)
        if u and not u[0]:
            u.pop(0)
            raise ExchangeUnknown(f"giả lập timeout {method} (chưa tới sàn)")

    def _leave(self, method: str, result):
        u = self._unknown.get(method)
        if u and u[0]:
            u.pop(0)
            raise ExchangeUnknown(f"giả lập timeout {method} (sàn ĐÃ nhận)")
        return result

    def _id(self) -> int:
        self._next_id += 1
        return self._next_id

    def filters(self, symbol):
        self._enter("filters")
        return self.filters_by_symbol[symbol]

    def mark_price(self, symbol):
        self._enter("mark_price")
        return self.marks[symbol]

    def balance(self):
        self._enter("balance")
        used = sum(
            abs(p.amt) * p.entry_price / self.leverage.get(s, 1)
            for s, p in self._pos.items()
        )
        return Balance(wallet=self.wallet, available=self.wallet - used)

    def positions(self):
        self._enter("positions")
        return {
            s: replace(p, unrealized=(self.marks[s] - p.entry_price) * p.amt)
            for s, p in self._pos.items()
        }

    def is_hedge_mode(self):
        self._enter("is_hedge_mode")
        return self.hedge

    def ensure_isolated(self, symbol):
        self._enter("ensure_isolated")
        self.margin_type[symbol] = "ISOLATED"

    def set_leverage(self, symbol, leverage):
        self._enter("set_leverage")
        self.leverage[symbol] = leverage
        return leverage

    def _fill(self, symbol, side, qty) -> Decimal:
        mark = self.marks[symbol]
        px = mark + self.slippage if side == "BUY" else mark - self.slippage
        signed = qty if side == "BUY" else -qty
        cur = self._pos.get(symbol)
        if cur is None:
            self._pos[symbol] = Position(symbol, signed, px)
        else:
            new_amt = cur.amt + signed
            closed = min(abs(signed), abs(cur.amt))
            direction = 1 if cur.amt > 0 else -1
            self.wallet += (px - cur.entry_price) * closed * direction
            if new_amt == 0:
                del self._pos[symbol]
            else:
                self._pos[symbol] = replace(cur, amt=new_amt)
        return px

    def market_order(self, symbol, side, qty, client_id, reduce_only=False):
        self._enter("market_order")
        check_client_id(client_id)
        if client_id in self._orders:
            raise ExchangeError(-4116, "ClientOrderId is duplicated.")
        if reduce_only:
            cur = self._pos.get(symbol)
            if cur is None:
                raise ExchangeError(-2022, "ReduceOnly Order is rejected.")
            qty = min(qty, abs(cur.amt))
        px = self._fill(symbol, side, qty)
        st = OrderState(symbol, self._id(), client_id, side, FILLED, qty, px)
        self._orders[client_id] = st
        return self._leave("market_order", st)

    def get_order(self, symbol, client_id):
        self._enter("get_order")
        return self._orders.get(client_id)

    def place_close_algo(self, symbol, side, order_type, trigger, client_algo_id):
        self._enter("place_close_algo")
        check_client_id(client_algo_id)
        mark = self.marks[symbol]
        would = (
            order_type == STOP_MARKET
            and (
                (side == "BUY" and mark >= trigger)
                or (side == "SELL" and mark <= trigger)
            )
        ) or (
            order_type == TAKE_PROFIT_MARKET
            and (
                (side == "BUY" and mark <= trigger)
                or (side == "SELL" and mark >= trigger)
            )
        )
        if would:
            raise ExchangeError(
                ORDER_WOULD_IMMEDIATELY_TRIGGER, "Order would immediately trigger."
            )
        a = AlgoOrder(
            symbol,
            self._id(),
            client_algo_id,
            side,
            order_type,
            trigger,
            "NEW",
            True,
            actual_order_id="",
            actual_price=Decimal(0),
        )
        self._algos[client_algo_id] = a
        return self._leave("place_close_algo", a)

    def open_algos(self, symbol=None):
        self._enter("open_algos")
        return [
            a
            for a in self._algos.values()
            if a.status == "NEW" and (symbol is None or a.symbol == symbol)
        ]

    def get_algo(self, client_algo_id):
        self._enter("get_algo")
        return self._algos.get(client_algo_id)

    def cancel_algo(self, algo_id):
        self._enter("cancel_algo")
        for k, a in self._algos.items():
            if a.algo_id == algo_id and a.status == "NEW":
                self._algos[k] = replace(a, status="CANCELED")
                return
        raise ExchangeError(-2011, "Unknown order sent.")

    # --- điều khiển thị trường (chỉ test dùng)
    def set_mark(self, symbol: str, price: Decimal) -> None:
        self.marks[symbol] = price
        for k, a in list(self._algos.items()):
            if a.symbol != symbol or a.status != "NEW":
                continue
            if a.order_type == STOP_MARKET:
                hit = (
                    price >= a.trigger_price
                    if a.side == "BUY"
                    else price <= a.trigger_price
                )
            else:
                hit = (
                    price <= a.trigger_price
                    if a.side == "BUY"
                    else price >= a.trigger_price
                )
            if hit:
                cur = self._pos.get(symbol)
                px = Decimal(0)
                if cur is not None:
                    px = self._fill(symbol, a.side, abs(cur.amt))
                # Lệnh algo còn lại để NEW (ca xấu nhất). Docs không nói sàn có tự huỷ
                # lệnh closePosition còn lại hay không (chưa xác minh) → đối soát luôn
                # kiểm và huỷ, không dựa vào sàn.
                # Tên trạng thái sau kích hoạt KHÔNG có trong docs: sàn giả dùng
                # một tên bịa có chủ đích, để code nào dựa vào tên trạng thái
                # (thay vì actualOrderId) sẽ hỏng trong test.
                self._algos[k] = replace(
                    a,
                    status="DA_KICH_HOAT_GIA",
                    actual_order_id=str(self._id()),
                    actual_price=px,
                )
