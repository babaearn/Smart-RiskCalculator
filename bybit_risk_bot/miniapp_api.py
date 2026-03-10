from __future__ import annotations

import logging
import os
from typing import Literal, Optional

import requests
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import bybit_client as bybit
import config
import risk_calculator as rc
import storage

logger = logging.getLogger(__name__)

app = FastAPI(title="Bybit Mini App API", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

WEBAPP_DIR = os.path.join(os.path.dirname(__file__), "webapp")
if os.path.isdir(WEBAPP_DIR):
    app.mount("/webapp", StaticFiles(directory=WEBAPP_DIR), name="webapp")


@app.middleware("http")
async def disable_cache_for_webapp(request: Request, call_next):
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/webapp/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


class CalcPreviewRequest(BaseModel):
    symbol: str
    side: Literal["long", "short"]
    order_type: Literal["Market", "Limit"] = "Market"
    mode: Literal["futures", "spot"] = "futures"
    entry: Optional[float] = None
    limit_price: Optional[float] = None
    sb_pct: float = Field(gt=0)
    rr: Optional[str] = None
    account_size: float = Field(gt=0)
    account_mode: Literal["account", "margin"] = "account"
    risk_pct: Optional[float] = Field(default=None, gt=0, le=100)
    risk_usd: Optional[float] = Field(default=None, gt=0)
    risk_mode: Literal["pct", "usd"] = "pct"
    max_leverage: Optional[int] = Field(default=None, ge=1)


class PlaceOrderRequest(CalcPreviewRequest):
    confirm_risk: bool = False


class PartialCloseRequest(BaseModel):
    percent: int = Field(ge=1, le=100)


class EditPositionRequest(BaseModel):
    sl: Optional[float] = None
    tp: Optional[float] = None


class SettingsUpdateRequest(BaseModel):
    account_size: Optional[float] = Field(default=None, gt=0)
    account_mode: Optional[Literal["account", "margin"]] = None
    risk_pct: Optional[float] = Field(default=None, gt=0, le=100)
    risk_usd: Optional[float] = Field(default=None, gt=0)
    risk_mode: Optional[Literal["pct", "usd"]] = None
    mode: Optional[Literal["futures", "spot"]] = None
    max_leverage: Optional[int] = Field(default=None, ge=1)


def _category(mode: str) -> str:
    return "linear" if mode == "futures" else "spot"


def _get_tickers(mode: str = "futures") -> list[dict]:
    category = _category(mode)
    r = requests.get(
        f"{bybit.BASE_URL}/v5/market/tickers",
        params={"category": category},
        timeout=12,
    )
    r.raise_for_status()
    data = r.json()
    if data.get("retCode") != 0:
        raise HTTPException(status_code=400, detail=data.get("retMsg", "Bybit error"))
    return data["result"]["list"]


def _get_ticker_map(mode: str = "futures") -> dict[str, dict]:
    return {item.get("symbol", "").upper(): item for item in _get_tickers(mode)}


def _get_ticker(symbol: str, mode: str = "futures") -> dict:
    category = _category(mode)
    r = requests.get(
        f"{bybit.BASE_URL}/v5/market/tickers",
        params={"category": category, "symbol": symbol},
        timeout=12,
    )
    r.raise_for_status()
    data = r.json()
    if data.get("retCode") != 0:
        raise HTTPException(status_code=400, detail=data.get("retMsg", "Bybit error"))
    rows = data["result"]["list"]
    return rows[0] if rows else {}


def _build_calc(req: CalcPreviewRequest) -> dict:
    symbol = req.symbol.upper()
    mode = req.mode

    try:
        entry = req.entry
        if req.order_type == "Market":
            entry = bybit.get_price(symbol, mode)
        elif req.order_type == "Limit":
            entry = req.limit_price or req.entry

        if entry is None:
            raise HTTPException(status_code=400, detail="Missing entry/limit price")

        instrument_info = bybit.get_instrument_info(symbol, mode)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Failed market fetch: {exc}")

    if req.risk_mode == "usd" and req.risk_usd is not None:
        risk_usd = req.risk_usd
    else:
        # Fallback to pct
        risk_usd = req.account_size * (req.risk_pct or 1.0) / 100

    # For futures: pre-fetch available margin BEFORE calc so leverage can be
    # auto-adjusted to fit the wallet balance (smart leverage logic in rc)
    available_margin = None
    if mode == "futures":
        try:
            available_margin = round(bybit.get_wallet_balance(), 2)
        except Exception:
            available_margin = None

    try:
        calc = rc.build_trade_calc(
            entry=entry,
            side=req.side,
            sb_pct=req.sb_pct,
            rr=req.rr,
            risk_usd=risk_usd,
            account_size=req.account_size,
            account_mode=req.account_mode,
            instrument_info=instrument_info,
            user_max_leverage=req.max_leverage if mode == "futures" else None,
            mode=mode,
            available_margin=available_margin,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Calc failed: {exc}")

    if calc["qty"] <= 0:
        raise HTTPException(
            status_code=400,
            detail="Calculated qty is 0. Increase risk or choose lower-priced symbol.",
        )

    if mode == "spot":
        available_balance = bybit.get_wallet_balance()
        required_cost = round(float(calc["position_value"]), 2)
        allocated_capital = round(float(req.account_size), 2)
        available_balance = round(float(available_balance), 2)
        capital_shortfall = round(max(required_cost - allocated_capital, 0), 2)
        balance_shortfall = round(max(required_cost - available_balance, 0), 2)
        remaining_allocated = round(max(allocated_capital - required_cost, 0), 2)
        remaining_balance = round(max(available_balance - required_cost, 0), 2)
        spot_feasible = capital_shortfall == 0 and balance_shortfall == 0

        calc.update(
            {
                "required_cost": required_cost,
                "allocated_capital": allocated_capital,
                "available_balance": available_balance,
                "capital_shortfall": capital_shortfall,
                "balance_shortfall": balance_shortfall,
                "remaining_allocated": remaining_allocated,
                "remaining_balance": remaining_balance,
                "spot_feasible": spot_feasible,
            }
        )
    else:
        # Expose available_margin in the calc result for the UI
        calc["available_margin"] = available_margin

    return calc


def _base_coin(symbol: str, mode: str) -> str:
    info = bybit.get_instrument_info(symbol, mode)
    return info.get("baseCoin") or symbol.replace("USDT", "").replace("USDC", "")


@app.get("/")
def root():
    if os.path.isdir(WEBAPP_DIR):
        return FileResponse(
            os.path.join(WEBAPP_DIR, "index.html"),
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )
    return {"ok": True, "service": "miniapp"}


@app.get("/api/health")
def health():
    return {"ok": True, "testnet": config.BYBIT_TESTNET}


@app.get("/api/symbols")
def symbols(
    tab: Literal["hot", "gainers", "losers", "funding_pos", "funding_neg"] = "hot",
    mode: Literal["futures", "spot"] = "futures",
    search: Optional[str] = None,
):
    tickers = _get_tickers(mode)

    # only common quote symbols for cleaner UI discovery
    filtered = [t for t in tickers if t.get("symbol", "").endswith(("USDT", "USDC"))]

    if search:
        s = search.upper().strip()
        filtered = [t for t in filtered if s in t.get("symbol", "")]

    def pct(t: dict) -> float:
        try:
            return float(t.get("price24hPcnt", 0) or 0)
        except Exception:
            return 0.0

    if tab == "hot":
        filtered.sort(key=lambda t: float(t.get("turnover24h", 0) or 0), reverse=True)
        limit = 10
    elif tab == "gainers":
        filtered.sort(key=pct, reverse=True)
        limit = 30
    elif tab == "losers":
        filtered.sort(key=pct)
        limit = 30
    elif tab in ("funding_pos", "funding_neg"):
        sign = 1 if tab == "funding_pos" else -1
        filtered = [
            t for t in filtered
            if float(t.get("fundingRate", 0) or 0) * sign > 0
        ]
        filtered.sort(key=lambda x: abs(float(x.get("fundingRate", 0) or 0)), reverse=True)
        limit = 50
    else:
        limit = 30

    result = []
    for t in filtered[:limit]:
        result.append(
            {
                "symbol": t.get("symbol"),
                "lastPrice": float(t.get("lastPrice", 0) or 0),
                "price24hPcnt": float(t.get("price24hPcnt", 0) or 0),
                "turnover24h": float(t.get("turnover24h", 0) or 0),
                "highPrice24h": float(t.get("highPrice24h", 0) or 0),
                "lowPrice24h": float(t.get("lowPrice24h", 0) or 0),
                "fundingRate": float(t.get("fundingRate", 0) or 0),
                "nextFundingTime": t.get("nextFundingTime"),
            }
        )

    return {"items": result, "count": len(result)}


@app.get("/api/market/{symbol}")
def market(symbol: str, mode: Literal["futures", "spot"] = "futures"):
    symbol = symbol.upper()
    try:
        info = bybit.get_instrument_info(symbol, mode)
        price = bybit.get_price(symbol, mode)
        ticker = _get_ticker(symbol, mode)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Market fetch failed: {exc}")

    return {
        "symbol": symbol,
        "price": price,
        "price24hPcnt": float(ticker.get("price24hPcnt", 0) or 0) if ticker else None,
        "turnover24h": float(ticker.get("turnover24h", 0) or 0) if ticker else None,
        "fundingRate": float(ticker.get("fundingRate", 0) or 0) if ticker else None,
        "qtyStep": info.get("lotSizeFilter", {}).get("qtyStep"),
        "minOrderQty": info.get("lotSizeFilter", {}).get("minOrderQty"),
        "tickSize": info.get("priceFilter", {}).get("tickSize"),
        "maxLeverage": info.get("leverageFilter", {}).get("maxLeverage"),
        "fundingIntervalHour": info.get("fundingInterval"),
    }


@app.get("/api/settings")
def get_settings():
    return storage.get_settings()


@app.post("/api/settings")
def update_settings(req: SettingsUpdateRequest):
    current = storage.get_settings()

    if req.account_size is not None:
        storage.update_settings("account_size", req.account_size)
        current["account_size"] = req.account_size
    if req.account_mode is not None:
        storage.update_settings("account_mode", req.account_mode)
        current["account_mode"] = req.account_mode
    if req.risk_pct is not None:
        storage.update_settings("risk_pct", req.risk_pct)
        current["risk_pct"] = req.risk_pct
    if req.risk_usd is not None:
        storage.update_settings("risk_usd", req.risk_usd)
        current["risk_usd"] = req.risk_usd
    if req.risk_mode is not None:
        storage.update_settings("risk_mode", req.risk_mode)
        current["risk_mode"] = req.risk_mode
    if req.mode is not None:
        storage.update_settings("mode", req.mode)
        current["mode"] = req.mode
    if req.max_leverage is not None:
        storage.update_settings("max_leverage", req.max_leverage)
        current["max_leverage"] = req.max_leverage

    return {"ok": True, "settings": current}


@app.post("/api/calc/preview")
def calc_preview(req: CalcPreviewRequest):
    calc = _build_calc(req)
    return {"calc": calc}


@app.post("/api/orders/place")
def place_order(req: PlaceOrderRequest):
    if not req.confirm_risk:
        raise HTTPException(status_code=400, detail="confirm_risk=true is required")
    if req.mode == "spot" and req.side == "short":
        raise HTTPException(status_code=400, detail="Spot mode supports long-only entry orders")

    calc = _build_calc(req)

    if req.mode == "spot" and not calc.get("spot_feasible", False):
        if calc.get("capital_shortfall", 0) > 0:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Allocated spot capital too low. Required ${calc['required_cost']:.2f}, "
                    f"allocated ${calc['allocated_capital']:.2f}, shortfall ${calc['capital_shortfall']:.2f}."
                ),
            )
        raise HTTPException(
            status_code=400,
            detail=(
                f"Wallet balance too low. Required ${calc['required_cost']:.2f}, "
                f"available ${calc['available_balance']:.2f}, shortfall ${calc['balance_shortfall']:.2f}."
            ),
        )

    if req.mode == "futures":
        bybit.set_leverage(req.symbol.upper(), int(calc["leverage"]), req.mode)

    before_coin_balance = None
    base_coin = None
    if req.mode == "spot":
        base_coin = _base_coin(req.symbol.upper(), req.mode)
        before_coin_balance = bybit.get_coin_balance(base_coin)

    res = bybit.place_order(
        symbol=req.symbol.upper(),
        side=req.side,
        qty=calc["qty"],
        order_type=req.order_type,
        price=req.limit_price if req.order_type == "Limit" else None,
        sl=calc["sl"],
        tp=calc["tp"],
        mode=req.mode,
        quote_qty=calc.get("required_cost") if req.mode == "spot" and req.side == "long" and req.order_type == "Market" else None,
    )

    if res.get("retCode") != 0:
        raise HTTPException(status_code=400, detail=f"Bybit error: {res.get('retMsg')}")

    pid = storage.next_id()
    order_id = res["result"]["orderId"]
    spot_exit_orders = []
    warnings = []
    actual_spot_qty = calc["qty"]
    if req.mode == "spot":
        actual_spot_qty = bybit.get_order_filled_qty(req.symbol.upper(), order_id, "spot")
        if actual_spot_qty <= 0:
            after_coin_balance = bybit.get_coin_balance(base_coin)
            if before_coin_balance is not None:
                actual_spot_qty = round(max(after_coin_balance - before_coin_balance, 0), 8)
        if actual_spot_qty <= 0:
            actual_spot_qty = calc["qty"]
        actual_spot_qty = bybit.normalize_qty(req.symbol.upper(), actual_spot_qty, "spot")
        calc["qty"] = actual_spot_qty
        if calc.get("tp"):
            tp_res = bybit.place_spot_take_profit_order(req.symbol.upper(), actual_spot_qty, calc["tp"])
            if tp_res.get("retCode") == 0:
                spot_exit_orders.append(tp_res["result"]["orderId"])
            else:
                msg = f"TP setup failed: {tp_res.get('retMsg', 'unknown error')}"
                warnings.append(msg)
                logger.warning("Spot TP setup failed for %s: %s", req.symbol.upper(), tp_res)
        if calc.get("sl"):
            sl_res = bybit.place_spot_trigger_order(req.symbol.upper(), "Sell", actual_spot_qty, calc["sl"])
            if sl_res.get("retCode") == 0:
                spot_exit_orders.append(sl_res["result"]["orderId"])
            else:
                msg = f"SL setup failed: {sl_res.get('retMsg', 'unknown error')}"
                warnings.append(msg)
                logger.warning("Spot SL setup failed for %s: %s", req.symbol.upper(), sl_res)
    pos = {
        "ticker": req.symbol.upper().replace("USDT", ""),
        "symbol": req.symbol.upper(),
        "side": req.side,
        "order_type": "M" if req.order_type == "Market" else "L",
        "order_id": order_id,
        "calc": calc,
        "current_sl": calc["sl"],
        "current_tp": calc.get("tp"),
        "mode": req.mode,
        "status": "open",
        "spot_exit_orders": spot_exit_orders,
        "base_coin": base_coin,
    }
    storage.save_position(pid, pos)

    return {
        "ok": True,
        "position_id": pid,
        "order_id": order_id,
        "calc": calc,
        "warnings": warnings,
    }


@app.get("/api/positions")
def positions():
    rows = []
    positions_map = storage.get_positions()
    stale_ids = []
    for pid, pos in positions_map.items():
        mode = pos.get("mode", "futures")
        symbol = pos["symbol"]
        live_qty = None
        live_price = None
        try:
            live_price = bybit.get_price(symbol, mode)
        except Exception:
            pass

        if mode == "spot":
            try:
                base_coin = pos.get("base_coin") or _base_coin(symbol, "spot")
                live_qty = bybit.normalize_qty(symbol, bybit.get_coin_balance(base_coin), "spot")
            except Exception:
                live_qty = None
            live_value = (live_qty or 0) * (live_price or 0)
            if live_qty is not None and (live_qty <= 0 or live_value < 0.01):
                stale_ids.append(int(pid))
                continue
            if live_qty is not None:
                pos["calc"]["qty"] = live_qty
                storage.save_position(int(pid), pos)
        else:
            try:
                live_pos = bybit.get_open_position(symbol, "futures")
            except Exception:
                live_pos = None
            if not live_pos:
                stale_ids.append(int(pid))
                continue
            try:
                live_qty = float(live_pos.get("size", 0) or 0)
            except Exception:
                live_qty = None
            # Pull actual fill entry price from Bybit (avgPrice = weighted avg fill)
            try:
                avg_price = float(live_pos.get("avgPrice") or 0)
                if avg_price > 0 and abs(avg_price - pos["calc"]["entry"]) / pos["calc"]["entry"] < 0.01:
                    # Only update if within 1% — avoids data glitches
                    pos["calc"]["entry"] = avg_price
            except Exception:
                pass
            if live_qty is not None and live_qty > 0:
                pos["calc"]["qty"] = live_qty
                storage.save_position(int(pid), pos)

        rows.append(
            {
                "id": int(pid),
                "symbol": symbol,
                "side": pos["side"],
                "qty": live_qty if live_qty is not None else pos["calc"]["qty"],
                "entry": pos["calc"]["entry"],
                "sl": pos.get("current_sl", pos["calc"]["sl"]),
                "tp": pos.get("current_tp", pos["calc"].get("tp")),
                "livePrice": live_price,
                "mode": mode,
            }
        )

    for pid in stale_ids:
        storage.delete_position(pid)

    rows.sort(key=lambda x: x["id"])
    return {"items": rows}


@app.post("/api/positions/{pid}/be")
def move_to_be(pid: int):
    pos = storage.get_position(pid)
    if not pos:
        raise HTTPException(status_code=404, detail="Position not found")

    new_sl = pos["calc"]["entry"]
    bybit.set_trading_stop(pos["symbol"], pos["side"], sl=new_sl, mode=pos.get("mode", "futures"))
    pos["current_sl"] = new_sl
    storage.save_position(pid, pos)
    return {"ok": True, "sl": new_sl}


@app.post("/api/positions/{pid}/partial-close")
def partial_close(pid: int, req: PartialCloseRequest):
    pos = storage.get_position(pid)
    if not pos:
        raise HTTPException(status_code=404, detail="Position not found")

    pct = req.percent
    close_qty = round(pos["calc"]["qty"] * pct / 100, 8)
    if pos.get("mode") == "spot":
        live_qty = bybit.get_coin_balance(pos.get("base_coin") or _base_coin(pos["symbol"], "spot"))
        close_qty = bybit.normalize_qty(pos["symbol"], min(close_qty, live_qty), "spot")
    bybit.close_position(pos["symbol"], pos["side"], close_qty, pos.get("mode", "futures"))

    remaining_qty = round(pos["calc"]["qty"] - close_qty, 8)
    if remaining_qty <= 0:
        storage.delete_position(pid)
    else:
        pos["calc"]["qty"] = remaining_qty
        storage.save_position(pid, pos)

    return {"ok": True, "remaining_qty": max(remaining_qty, 0)}


@app.post("/api/positions/close-all")
def close_all_positions():
    positions_map = storage.get_positions()
    errors = []
    
    for pid, pos in list(positions_map.items()):
        try:
            if pos.get("mode") == "spot":
                for order_id in pos.get("spot_exit_orders", []):
                    try:
                        bybit.cancel_order(pos["symbol"], order_id, "spot")
                    except Exception:
                        pass
            
            close_qty = pos["calc"]["qty"]
            if pos.get("mode") == "spot":
                close_qty = bybit.normalize_qty(
                    pos["symbol"],
                    bybit.get_coin_balance(pos.get("base_coin") or _base_coin(pos["symbol"], "spot")),
                    "spot",
                )
            
            res = bybit.close_position(
                pos["symbol"],
                pos["side"],
                close_qty,
                pos.get("mode", "futures"),
            )
            if res.get("retCode") != 0:
                raise Exception(res.get("retMsg"))
                
            storage.delete_position(pid)
        except Exception as e:
            errors.append(f"{pos['symbol']}: {str(e)}")
            
    if errors:
        raise HTTPException(status_code=400, detail="Errors: " + " | ".join(errors))
        
    return {"ok": True}


@app.post("/api/positions/{pid}/close")
def close_position(pid: int):
    pos = storage.get_position(pid)
    if not pos:
        raise HTTPException(status_code=404, detail="Position not found")

    if pos.get("mode") == "spot":
        for order_id in pos.get("spot_exit_orders", []):
            try:
                bybit.cancel_order(pos["symbol"], order_id, "spot")
            except Exception:
                pass

    close_qty = pos["calc"]["qty"]
    if pos.get("mode") == "spot":
        close_qty = bybit.normalize_qty(
            pos["symbol"],
            bybit.get_coin_balance(pos.get("base_coin") or _base_coin(pos["symbol"], "spot")),
            "spot",
        )

    res = bybit.close_position(
        pos["symbol"],
        pos["side"],
        close_qty,
        pos.get("mode", "futures"),
    )
    if res.get("retCode") != 0:
        raise HTTPException(status_code=400, detail=f"Bybit error: {res.get('retMsg')}")
    storage.delete_position(pid)
    return {"ok": True}


@app.post("/api/positions/{pid}/edit")
def edit_position(pid: int, req: EditPositionRequest):
    pos = storage.get_position(pid)
    if not pos:
        raise HTTPException(status_code=404, detail="Position not found")

    if req.sl is None and req.tp is None:
        raise HTTPException(status_code=400, detail="At least one of sl/tp required")

    bybit.set_trading_stop(
        pos["symbol"],
        pos["side"],
        sl=req.sl,
        tp=req.tp,
        mode=pos.get("mode", "futures"),
    )

    if req.sl is not None:
        pos["current_sl"] = req.sl
        pos["calc"]["sl"] = req.sl
    if req.tp is not None:
        pos["current_tp"] = req.tp
        pos["calc"]["tp"] = req.tp

    storage.save_position(pid, pos)
    return {"ok": True}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("miniapp_api:app", host="0.0.0.0", port=8080, reload=True)
