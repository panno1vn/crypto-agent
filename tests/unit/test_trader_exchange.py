"""trader/exchange.py.

BinanceExchange: client giả ghi lại tham số (mock được phép: phụ thuộc cần mạng +
credential); lỗi dựng bằng BinanceAPIException THẬT của thư viện. Hình dạng
response lấy theo docs/SDK chính thức (xem docstring exchange.py).
"""

import inspect
import json
from decimal import Decimal as D

import pytest
from binance.exceptions import BinanceAPIException

from trader import exchange as X
from trader.rules import SymbolFilters


def api_err(code, msg="x"):
    return BinanceAPIException(None, 400, json.dumps({"code": code, "msg": msg}))


SYMBOL_INFO = {
    "symbol": "SOLUSDT",
    "filters": [
        {"filterType": "PRICE_FILTER", "tickSize": "0.0100", "minPrice": "0.4200"},
        {"filterType": "LOT_SIZE", "stepSize": "0.01", "minQty": "0.01"},
        {"filterType": "MARKET_LOT_SIZE", "stepSize": "0.01", "minQty": "0.01"},
        {"filterType": "MIN_NOTIONAL", "notional": "5"},
    ],
}


class FakeClient:
    def __init__(self):
        self.calls = []
        self.raise_on = {}
        self.exchange_info = {"symbols": [SYMBOL_INFO]}

    def _rec(self, name, params, resp):
        self.calls.append((name, params))
        if name in self.raise_on:
            raise self.raise_on.pop(name)
        return resp

    def futures_exchange_info(self):
        return self._rec("futures_exchange_info", {}, self.exchange_info)

    def futures_mark_price(self, **p):
        return self._rec(
            "futures_mark_price",
            p,
            {"symbol": p["symbol"], "markPrice": "141.25000000"},
        )

    def futures_account_balance(self, **p):
        rows = [
            {"asset": "BNB", "balance": "0", "availableBalance": "0"},
            {"asset": "USDT", "balance": "5000.00", "availableBalance": "4800.50"},
        ]
        return self._rec("futures_account_balance", p, rows)

    def futures_position_information(self, **p):
        rows = [
            {
                "symbol": "SOLUSDT",
                "positionAmt": "-3.50",
                "entryPrice": "141.2",
                "unRealizedProfit": "-0.17500000",
            },
            {
                "symbol": "BTCUSDT",
                "positionAmt": "0.000",
                "entryPrice": "0.0",
                "unRealizedProfit": "0.00000000",
            },
        ]
        return self._rec("futures_position_information", p, rows)

    def futures_get_position_mode(self, **p):
        return self._rec("futures_get_position_mode", p, {"dualSidePosition": False})

    def futures_change_margin_type(self, **p):
        return self._rec(
            "futures_change_margin_type", p, {"code": 200, "msg": "success"}
        )

    def futures_change_leverage(self, **p):
        return self._rec(
            "futures_change_leverage",
            p,
            {
                "leverage": p["leverage"],
                "maxNotionalValue": "1000000",
                "symbol": p["symbol"],
            },
        )

    def futures_create_order(self, **p):
        # NewOrderResponse (SDK): KHÔNG có avgPrice
        resp = {
            "symbol": p["symbol"],
            "orderId": 22542179,
            "clientOrderId": p["newClientOrderId"],
            "side": p["side"],
            "status": "NEW",
            "executedQty": "0",
            "cumQty": "0",
            "origQty": p["quantity"],
        }
        return self._rec("futures_create_order", p, resp)

    def futures_get_order(self, **p):
        resp = {
            "symbol": p["symbol"],
            "orderId": 22542179,
            "clientOrderId": p["origClientOrderId"],
            "side": "SELL",
            "status": "FILLED",
            "executedQty": "3.50",
            "avgPrice": "141.18",
        }
        return self._rec("futures_get_order", p, resp)

    def _algo_resp(self, p, status="NEW"):
        return {
            "algoId": 2146760,
            "clientAlgoId": p.get("clientAlgoId", "abc"),
            "algoType": "CONDITIONAL",
            "orderType": p.get("type", "STOP_MARKET"),
            "symbol": p.get("symbol", "SOLUSDT"),
            "side": p.get("side", "BUY"),
            "triggerPrice": p.get("triggerPrice", "150.00"),
            "algoStatus": status,
            "closePosition": True,
        }

    def futures_create_algo_order(self, **p):
        return self._rec("futures_create_algo_order", p, self._algo_resp(p))

    def futures_get_open_algo_orders(self, **p):
        return self._rec("futures_get_open_algo_orders", p, [self._algo_resp({})])

    def futures_get_algo_order(self, **p):
        return self._rec("futures_get_algo_order", p, self._algo_resp(p, "CANCELED"))

    def futures_cancel_algo_order(self, **p):
        return self._rec(
            "futures_cancel_algo_order",
            p,
            {"algoId": p["algoId"], "code": "200", "msg": "success"},
        )


@pytest.fixture
def fc():
    return FakeClient()


@pytest.fixture
def bx(fc):
    return X.BinanceExchange(fc)


# ---------- giao diện ----------


@pytest.mark.parametrize("cls", [X.BinanceExchange, X.FakeExchange])
def test_hai_ban_du_phuong_thuc_cua_giao_dien(cls):
    proto = {
        n
        for n, _ in inspect.getmembers(X.Exchange, inspect.isfunction)
        if not n.startswith("_")
    }
    assert proto and proto <= set(dir(cls))


# ---------- Binance: đọc ----------


def test_filters_lay_luat_chat_hon_va_cache(bx, fc):
    fc.exchange_info["symbols"][0]["filters"][2] = {
        "filterType": "MARKET_LOT_SIZE",
        "stepSize": "0.1",
        "minQty": "0.1",
    }
    f = bx.filters("SOLUSDT")
    assert f == SymbolFilters(D("0.1"), D("0.0100"), D("0.1"), D("5"))
    bx.filters("SOLUSDT")
    assert [c[0] for c in fc.calls].count("futures_exchange_info") == 1


def test_filters_thieu_filter_raise(bx, fc):
    fc.exchange_info["symbols"][0]["filters"].pop(3)
    with pytest.raises(ValueError, match="MIN_NOTIONAL"):
        bx.filters("SOLUSDT")


def test_filters_khong_co_symbol_raise(bx):
    with pytest.raises(ValueError, match="XRPUSDT"):
        bx.filters("XRPUSDT")


def test_mark_balance_positions(bx):
    assert bx.mark_price("SOLUSDT") == D("141.25")
    assert bx.balance() == X.Balance(wallet=D("5000.00"), available=D("4800.50"))
    assert bx.positions() == {
        "SOLUSDT": X.Position("SOLUSDT", D("-3.50"), D("141.2"), D("-0.175"))
    }
    assert bx.is_hedge_mode() is False


def test_balance_khong_co_usdt_raise(bx, fc):
    fc.futures_account_balance = lambda **p: [
        {"asset": "BNB", "balance": "1", "availableBalance": "1"}
    ]
    with pytest.raises(ValueError, match="USDT"):
        bx.balance()


def test_positions_hai_dong_cung_symbol_raise(bx, fc):
    row = {
        "symbol": "SOLUSDT",
        "positionAmt": "1",
        "entryPrice": "1",
        "unRealizedProfit": "0",
    }
    fc.futures_position_information = lambda **p: [row, row]
    with pytest.raises(ValueError, match="hedge"):
        bx.positions()


# ---------- Binance: ghi ----------


def test_market_order_tham_so_va_khong_co_avgprice(bx, fc):
    st = bx.market_order("SOLUSDT", "SELL", D("1E-2"), "ca-1-7-in")
    name, p = fc.calls[-1]
    assert name == "futures_create_order"
    assert p == {
        "symbol": "SOLUSDT",
        "side": "SELL",
        "type": "MARKET",
        "quantity": "0.01",  # không phải "1E-2"
        "newClientOrderId": "ca-1-7-in",
        "newOrderRespType": "RESULT",
    }
    assert st.avg_price == D("0")  # phải tra get_order để biết giá khớp


def test_market_order_reduce_only(bx, fc):
    bx.market_order("SOLUSDT", "BUY", D("3.5"), "ca-1-7-x", reduce_only=True)
    assert fc.calls[-1][1]["reduceOnly"] == "true"


def test_get_order_lay_gia_khop(bx, fc):
    st = bx.get_order("SOLUSDT", "ca-1-7-in")
    assert fc.calls[-1] == (
        "futures_get_order",
        {"symbol": "SOLUSDT", "origClientOrderId": "ca-1-7-in"},
    )
    assert (
        st.status == X.FILLED
        and st.avg_price == D("141.18")
        and st.executed_qty == D("3.50")
    )


def test_get_order_khong_ton_tai_tra_none_loi_khac_raise(bx, fc):
    fc.raise_on["futures_get_order"] = api_err(-2013, "Order does not exist.")
    assert bx.get_order("SOLUSDT", "ca-1-7-in") is None
    fc.raise_on["futures_get_order"] = api_err(-1021, "Timestamp outside recvWindow")
    with pytest.raises(X.ExchangeError) as e:
        bx.get_order("SOLUSDT", "ca-1-7-in")
    assert e.value.code == -1021


def test_algo_sl_dung_tham_so_docs(bx, fc):
    a = bx.place_close_algo("SOLUSDT", "BUY", X.STOP_MARKET, D("145.10"), "ca-1-7-sl")
    name, p = fc.calls[-1]
    assert name == "futures_create_algo_order"
    assert p == {
        "algoType": "CONDITIONAL",
        "symbol": "SOLUSDT",
        "side": "BUY",
        "type": "STOP_MARKET",
        "triggerPrice": "145.10",
        "closePosition": "true",
        "workingType": "MARK_PRICE",
        "clientAlgoId": "ca-1-7-sl",
        "newOrderRespType": "RESULT",
    }
    # docs: closePosition=true không đi cùng quantity/reduceOnly
    assert "quantity" not in p and "reduceOnly" not in p
    assert a.algo_id == 2146760 and a.close_position and a.status == "NEW"


def test_algo_loai_la_raise(bx):
    with pytest.raises(ValueError, match="không hỗ trợ"):
        bx.place_close_algo("SOLUSDT", "BUY", "STOP", D("1"), "ca-1-7-sl")


def test_open_cancel_get_algo(bx, fc):
    assert bx.open_algos("SOLUSDT")[0].algo_id == 2146760
    assert fc.calls[-1] == ("futures_get_open_algo_orders", {"symbol": "SOLUSDT"})
    bx.open_algos()
    assert fc.calls[-1] == ("futures_get_open_algo_orders", {})
    bx.cancel_algo(2146760)
    assert fc.calls[-1] == ("futures_cancel_algo_order", {"algoId": 2146760})
    assert bx.get_algo("ca-1-7-sl").status == "CANCELED"


def test_ensure_isolated_nuot_dung_4046(bx, fc):
    fc.raise_on["futures_change_margin_type"] = api_err(
        -4046, "No need to change margin type."
    )
    bx.ensure_isolated("SOLUSDT")  # không raise
    fc.raise_on["futures_change_margin_type"] = api_err(-4048, "has position")
    with pytest.raises(X.ExchangeError) as e:
        bx.ensure_isolated("SOLUSDT")
    assert e.value.code == -4048


def test_set_leverage_tra_dong_bay_cua_san(bx, fc):
    assert bx.set_leverage("SOLUSDT", 5) == 5
    assert fc.calls[-1] == (
        "futures_change_leverage",
        {"symbol": "SOLUSDT", "leverage": 5},
    )


@pytest.mark.parametrize("cid", ["", "a" * 37, "ca 1", "ca-1-7-sl#"])
def test_client_id_sai_bi_chan_truoc_khi_goi_san(bx, fc, cid):
    with pytest.raises(ValueError, match="client id"):
        bx.market_order("SOLUSDT", "BUY", D("1"), cid)
    assert fc.calls == []


def test_client_id_36_ky_tu_hop_le():
    assert X.check_client_id("a" * 36)


# ---------- sàn giả ----------


@pytest.fixture
def fx():
    return X.FakeExchange(
        marks={"SOLUSDT": D("100")},
        filters_by_symbol={
            "SOLUSDT": SymbolFilters(D("0.01"), D("0.01"), D("0.01"), D("5"))
        },
    )


def test_fake_short_cham_sl_dong_vi_the_va_lo(fx):
    fx.set_leverage("SOLUSDT", 5)
    fx.market_order("SOLUSDT", "SELL", D("5"), "ca-1-7-in")
    fx.place_close_algo("SOLUSDT", "BUY", X.STOP_MARKET, D("102"), "ca-1-7-sl")
    fx.place_close_algo("SOLUSDT", "BUY", X.TAKE_PROFIT_MARKET, D("96"), "ca-1-7-tp")
    fx.set_mark("SOLUSDT", D("102"))
    assert fx.positions() == {}
    assert fx.wallet == D("990")  # (100 − 102) × 5
    sl = fx.get_algo("ca-1-7-sl")
    assert sl.fired() is True and sl.actual_price == D("102")
    assert fx.get_algo("ca-1-7-tp").fired() is False
    assert [a.client_algo_id for a in fx.open_algos()] == ["ca-1-7-tp"]  # mồ côi


def test_fake_tu_choi_lenh_kich_hoat_ngay(fx):
    fx.market_order("SOLUSDT", "SELL", D("1"), "ca-1-7-in")
    with pytest.raises(X.ExchangeError) as e:
        fx.place_close_algo("SOLUSDT", "BUY", X.STOP_MARKET, D("99"), "ca-1-7-sl")
    assert e.value.code == X.ORDER_WOULD_IMMEDIATELY_TRIGGER


def test_fake_tiem_loi_va_trung_client_id(fx):
    fx.fail("place_close_algo", -1001, times=2)
    for _ in range(2):
        with pytest.raises(X.ExchangeError):
            fx.place_close_algo("SOLUSDT", "BUY", X.STOP_MARKET, D("102"), "ca-1-7-sl")
    fx.place_close_algo("SOLUSDT", "BUY", X.STOP_MARKET, D("102"), "ca-1-7-sl")
    fx.market_order("SOLUSDT", "SELL", D("1"), "ca-1-7-in")
    with pytest.raises(X.ExchangeError) as e:
        fx.market_order("SOLUSDT", "SELL", D("1"), "ca-1-7-in")
    assert e.value.code == -4116


@pytest.mark.parametrize(
    "d,s",
    [
        (D("1.2E-7"), "0.00000012"),  # floor_to_step(0.00000012, 1e-8) ra đúng dạng này
        (D("1E+1"), "10"),
        (D("0.50"), "0.50"),
    ],
)
def test_fmt_khong_bao_gio_ra_dang_mu(d, s):
    assert X.fmt(d) == s


def test_market_order_so_nho_khong_gui_dang_mu(bx, fc):
    bx.market_order("SOLUSDT", "BUY", D("1.2E-7"), "ca-1-7-in")
    assert fc.calls[-1][1]["quantity"] == "0.00000012"


# ---- phân loại lỗi: từ chối (ExchangeError) vs không biết (ExchangeUnknown) ----

HTML_502 = "<html>Bad Gateway</html>"


class _Resp:  # thư viện đọc response.text khi body không phải JSON
    def __init__(self, text):
        self.text = text


@pytest.mark.parametrize(
    "exc",
    [
        BinanceAPIException(None, 503, json.dumps({"code": -1001, "msg": "x"})),
        BinanceAPIException(_Resp(HTML_502), 502, HTML_502),  # code = 0
        BinanceAPIException(None, 400, json.dumps({"code": -1007, "msg": "Timeout"})),
        BinanceAPIException(None, 400, json.dumps({"code": -1006, "msg": "x"})),
    ],
    ids=["503", "502-html", "-1007", "-1006"],
)
def test_5xx_va_ma_khong_ro_ket_cuc_la_unknown(bx, fc, exc):
    fc.raise_on["futures_create_algo_order"] = exc
    with pytest.raises(X.ExchangeUnknown):
        bx.place_close_algo("SOLUSDT", "BUY", X.STOP_MARKET, D("150"), "ca-1-7-sl")


def test_body_khong_phai_json_la_unknown(bx, fc):
    from binance.exceptions import BinanceRequestException

    fc.raise_on["futures_create_order"] = BinanceRequestException("Invalid Response")
    with pytest.raises(X.ExchangeUnknown):
        bx.market_order("SOLUSDT", "SELL", D("1"), "ca-1-7-in")


def test_timeout_requests_la_unknown_va_khong_lo_url(bx, fc):
    import requests

    url = "https://demo-fapi.binance.com/fapi/v1/algoOrder?signature=deadbeef"
    fc.raise_on["futures_create_algo_order"] = requests.exceptions.ReadTimeout(url)
    with pytest.raises(X.ExchangeUnknown) as ei:
        bx.place_close_algo("SOLUSDT", "BUY", X.STOP_MARKET, D("150"), "ca-1-7-sl")
    assert "signature" not in str(ei.value) and ei.value.what == "ReadTimeout"


def test_4xx_co_ma_van_la_tu_choi(bx, fc):
    fc.raise_on["futures_create_algo_order"] = api_err(-2021, "would trigger")
    with pytest.raises(X.ExchangeError) as ei:
        bx.place_close_algo("SOLUSDT", "BUY", X.STOP_MARKET, D("150"), "ca-1-7-sl")
    assert ei.value.code == -2021


def test_fake_unknown_applied_van_tao_lenh():
    fx = X.FakeExchange(marks={"SOLUSDT": D("100")})
    fx.fail_unknown("market_order", applied=True)
    with pytest.raises(X.ExchangeUnknown):
        fx.market_order("SOLUSDT", "SELL", D("1"), "a")
    assert fx.get_order("SOLUSDT", "a").status == X.FILLED
    fx.fail_unknown("market_order", applied=False)
    with pytest.raises(X.ExchangeUnknown):
        fx.market_order("SOLUSDT", "SELL", D("1"), "b")
    assert fx.get_order("SOLUSDT", "b") is None


# ---- field "đã kích hoạt" có tài liệu (Query Algo Order, đọc 4/12) ----


def test_algo_doc_actual_order_va_gia(bx, fc):
    resp = fc._algo_resp({}, "BAT_KY")
    resp.update(actualOrderId="8886774", actualPrice="102.05000")
    fc.futures_get_algo_order = lambda **p: resp
    a = bx.get_algo("ca-1-7-sl")
    assert a.fired() is True and a.actual_price == D("102.05")


def test_algo_chua_kich_hoat_la_chuoi_rong(bx, fc):
    resp = fc._algo_resp({}, "NEW")
    resp.update(actualOrderId="", actualPrice="0.00000")
    fc.futures_get_algo_order = lambda **p: resp
    assert bx.get_algo("ca-1-7-sl").fired() is False


def test_algo_thieu_field_la_khong_biet_khong_phai_chua_kich_hoat(bx):
    # response tạo lệnh / bản cũ không có actualOrderId → None, không phải False
    a = bx.place_close_algo("SOLUSDT", "BUY", X.STOP_MARKET, D("150"), "ca-1-7-sl")
    assert a.actual_order_id is None and a.fired() is None


def test_vi_the_thieu_unrealized_thi_raise(bx, fc):
    fc.futures_position_information = lambda **p: [
        {"symbol": "SOLUSDT", "positionAmt": "-1", "entryPrice": "1"}
    ]
    with pytest.raises(KeyError, match="unRealizedProfit"):
        bx.positions()
