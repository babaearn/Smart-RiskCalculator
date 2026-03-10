from __future__ import annotations

import math
import time
import hashlib
import hmac
import requests
import logging
from config import BYBIT_API_KEY, BYBIT_API_SECRET, BYBIT_TESTNET

logger = logging.getLogger(__name__)

BASE_URL = "https://api-testnet.bybit.com" if BYBIT_TESTNET else "https://api.bybit.com"

_valid_symbols = set()


def _sign(params: dict) -> dict:
    ts = str(int(time.time() * 1000))
    recv_window = "5000"
    param_str = ts + BYBIT_API_KEY + recv_window + _build_query(params)
    signature = hmac.new(BYBIT_API_SECRET.encode(), param_str.encode(), hashlib.sha256).hexdigest()
    return {
        "X-BAPI-API-KEY": BYBIT_API_KEY,
        "X-BAPI-TIMESTAMP": ts,
        "X-BAPI-RECV-WINDOW": recv_window,
        "X-BAPI-SIGN": signature,
        "Content-Type": "application/json",
    }


def _build_query(params: dict) -> str:
    return "&".join(f"{k}={v}" for k, v in sorted(params.items()))


def _get(path, params=None):
    params = params or {}
    headers = _sign(params)
    url = BASE_URL + path
    r = requests.get(url, params=params, headers=headers, timeout=10)
    r.raise_for_status()
    return r.json()


def _post(path, body: dict):
    ts = str(int(time.time() * 1000))
    recv_window = "5000"
    import json
    body_str = json.dumps(body)
    param_str = ts + BYBIT_API_KEY + recv_window + body_str
    signature = hmac.new(BYBIT_API_SECRET.encode(), param_str.encode(), hashlib.sha256).hexdigest()
    headers = {
        "X-BAPI-API-KEY": BYBIT_API_KEY,
        "X-BAPI-TIMESTAMP": ts,
        "X-BAPI-RECV-WINDOW": recv_window,
        "X-BAPI-SIGN": signature,
        "Content-Type": "application/json",
    }
    url = BASE_URL + path
    r = requests.post(url, data=body_str, headers=headers, timeout=10)
    r.raise_for_status()
    return r.json()


# ─── Symbol helpers ───────────────────────────────────────────────────────────

def load_symbols(category="linear"):
    """Fetch and cache all valid symbols from Bybit."""
    global _valid_symbols
    try:
        r = requests.get(f"{BASE_URL}/v5/market/instruments-info",
                         params={"category": category, "limit": 1000}, timeout=10)
        data = r.json()
        syms = {item["symbol"].upper() for item in data["result"]["list"]}
        _valid_symbols = syms
        logger.info(f"Loaded {len(syms)} symbols from Bybit")
    except Exception as e:
        logger.error(f"Failed to load symbols: {e}")


def resolve_symbol(ticker: str, mode: str = "futures") -> str | None:
    """Convert ticker like 'BTC' to full symbol like 'BTCUSDT'."""
    ticker = ticker.upper()
    category = "linear" if mode == "futures" else "spot"
    candidates = [ticker, f"{ticker}USDT", f"{ticker}USDC", f"{ticker}PERP"]
    for c in candidates:
        if c in _valid_symbols:
            return c
    # Fallback: reload and retry
    load_symbols(category)
    for c in candidates:
        if c in _valid_symbols:
            return c
    return None


# ─── Market data ──────────────────────────────────────────────────────────────

def get_price(symbol: str, mode: str = "futures") -> float:
    category = "linear" if mode == "futures" else "spot"
    r = requests.get(f"{BASE_URL}/v5/market/tickers",
                     params={"category": category, "symbol": symbol}, timeout=10)
    data = r.json()
    return float(data["result"]["list"][0]["lastPrice"])


def get_instrument_info(symbol: str, mode: str = "futures") -> dict:
    category = "linear" if mode == "futures" else "spot"
    r = requests.get(f"{BASE_URL}/v5/market/instruments-info",
                     params={"category": category, "symbol": symbol}, timeout=10)
    data = r.json()
    return data["result"]["list"][0]


# ─── Account ──────────────────────────────────────────────────────────────────

def get_wallet_balance():
    data = _get("/v5/account/wallet-balance", {"accountType": "UNIFIED"})
    coins = data["result"]["list"][0]["coin"]
    usdt = next((c for c in coins if c["coin"] == "USDT"), None)
    if usdt:
        for key in ("availableToWithdraw", "walletBalance", "equity"):
            value = usdt.get(key)
            if value not in (None, ""):
                return float(value)
    return 0.0


def get_coin_balance(coin: str) -> float:
    data = _get("/v5/account/wallet-balance", {"accountType": "UNIFIED"})
    coins = data["result"]["list"][0]["coin"]
    row = next((c for c in coins if c["coin"] == coin.upper()), None)
    if not row:
        return 0.0
    for key in ("walletBalance", "equity"):
        value = row.get(key)
        if value not in (None, ""):
            return float(value)
    return 0.0


def normalize_qty(symbol: str, qty: float, mode: str = "spot") -> float:
    info = get_instrument_info(symbol, mode)
    step = float(info["lotSizeFilter"]["qtyStep"])
    if step <= 0:
        return round(qty, 8)
    normalized = math.floor(qty / step) * step
    return round(normalized, 8)


def get_order_filled_qty(symbol: str, order_id: str, mode: str = "spot") -> float:
    category = "linear" if mode == "futures" else "spot"
    data = _get("/v5/order/realtime", {"category": category, "symbol": symbol, "orderId": order_id})
    rows = data.get("result", {}).get("list", [])
    if not rows:
        return 0.0
    row = rows[0]
    for key in ("cumExecQty", "qty"):
        value = row.get(key)
        if value not in (None, ""):
            return float(value)
    return 0.0


# ─── Order placement ──────────────────────────────────────────────────────────

def set_leverage(symbol: str, leverage: int, mode: str = "futures"):
    if mode != "futures":
        return {"retCode": 0, "retMsg": "spot-mode-no-leverage"}
    body = {
        "category": "linear",
        "symbol": symbol,
        "buyLeverage": str(leverage),
        "sellLeverage": str(leverage),
    }
    data = _post("/v5/position/set-leverage", body)
    ret_code = data.get("retCode")
    # Bybit may return "not modified" when leverage is already set.
    if ret_code in (0, 110043):
        return data
    raise RuntimeError(f"Set leverage failed ({ret_code}): {data.get('retMsg')}")


def place_order(symbol: str, side: str, qty: float, order_type: str = "Market",
                price: float = None, sl: float = None, tp: float = None,
                mode: str = "futures", quote_qty: float | None = None) -> dict:
    category = "linear" if mode == "futures" else "spot"
    spot_side = "Buy" if side == "long" else "Sell"
    body = {
        "category": category,
        "symbol": symbol,
        "side": spot_side,
        "orderType": order_type,
        "qty": str(round(qty, 6)),
        "timeInForce": "GTC" if order_type == "Limit" else "IOC",
    }
    if mode == "spot":
        body["isLeverage"] = "0"
        body["orderFilter"] = "Order"
    if order_type == "Limit" and price:
        body["price"] = str(price)
    if mode == "spot" and order_type == "Market":
        if side == "long" and quote_qty is not None:
            body["marketUnit"] = "quoteCoin"
            body["qty"] = str(round(quote_qty, 6))
        else:
            body["marketUnit"] = "baseCoin"
    if mode == "futures":
        # Exchange-native bracket orders — TP/SL live on Bybit's matching engine,
        # they survive even if our server is offline.
        body["tpslMode"] = "Full"          # covers the entire position
        if sl:
            body["stopLoss"]    = str(sl)
            body["slOrderType"] = "Market"  # SL fills as market order
            body["slTriggerBy"] = "MarkPrice"  # safer trigger (avoids wicks)
        if tp:
            body["takeProfit"]  = str(tp)
            body["tpOrderType"] = "Market"  # TP fills as market order
            body["tpTriggerBy"] = "MarkPrice"

    data = _post("/v5/order/create", body)
    return data


def cancel_order(symbol: str, order_id: str, mode: str = "futures"):
    category = "linear" if mode == "futures" else "spot"
    body = {"category": category, "symbol": symbol, "orderId": order_id}
    return _post("/v5/order/cancel", body)


def place_spot_trigger_order(symbol: str, side: str, qty: float, trigger_price: float) -> dict:
    body = {
        "category": "spot",
        "symbol": symbol,
        "side": side,
        "orderType": "Market",
        "qty": str(round(qty, 6)),
        "triggerPrice": str(trigger_price),
        "marketUnit": "baseCoin",
        "timeInForce": "IOC",
        "isLeverage": "0",
        "orderFilter": "tpslOrder",
    }
    return _post("/v5/order/create", body)


def place_spot_take_profit_order(symbol: str, qty: float, price: float) -> dict:
    body = {
        "category": "spot",
        "symbol": symbol,
        "side": "Sell",
        "orderType": "Limit",
        "qty": str(round(qty, 6)),
        "price": str(price),
        "timeInForce": "GTC",
        "marketUnit": "baseCoin",
        "isLeverage": "0",
        "orderFilter": "Order",
    }
    return _post("/v5/order/create", body)


def amend_order(symbol: str, order_id: str, sl: float = None, tp: float = None,
                mode: str = "futures"):
    category = "linear" if mode == "futures" else "spot"
    body = {"category": category, "symbol": symbol, "orderId": order_id}
    if sl:
        body["stopLoss"] = str(sl)
    if tp:
        body["takeProfit"] = str(tp)
    return _post("/v5/order/amend", body)


def close_position(symbol: str, side: str, qty: float, mode: str = "futures") -> dict:
    category = "linear" if mode == "futures" else "spot"
    close_side = "Sell" if side == "long" else "Buy"
    body = {
        "category": category,
        "symbol": symbol,
        "side": close_side,
        "orderType": "Market",
        "qty": str(round(qty, 6)),
        "timeInForce": "IOC",
    }
    if mode == "futures":
        body["reduceOnly"] = True
    else:
        body["isLeverage"] = "0"
        body["orderFilter"] = "Order"
        body["marketUnit"] = "baseCoin"
    return _post("/v5/order/create", body)


def set_trading_stop(symbol: str, side: str, sl: float = None, tp: float = None,
                     mode: str = "futures"):
    """Amend TP/SL on an existing open position using exchange-native bracket params."""
    category = "linear" if mode == "futures" else "spot"
    pos_side = "Buy" if side == "long" else "Sell"
    body = {
        "category": category,
        "symbol": symbol,
        "positionIdx": 0,
        "side": pos_side,
        "tpslMode": "Full",
    }
    if sl is not None:
        body["stopLoss"]    = str(sl)
        body["slOrderType"] = "Market"
        body["slTriggerBy"] = "MarkPrice"
    if tp is not None:
        body["takeProfit"]  = str(tp)
        body["tpOrderType"] = "Market"
        body["tpTriggerBy"] = "MarkPrice"
    return _post("/v5/position/trading-stop", body)


def get_open_position(symbol: str, mode: str = "futures") -> dict | None:
    category = "linear" if mode == "futures" else "spot"
    data = _get("/v5/position/list", {"category": category, "symbol": symbol})
    positions = data["result"]["list"]
    for p in positions:
        if float(p.get("size", 0)) > 0:
            return p
    return None
