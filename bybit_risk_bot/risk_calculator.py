from __future__ import annotations

import math

# Bybit minimum order value / margin for futures (USDT)
BYBIT_MIN_ORDER_VALUE = 5.0
BYBIT_MIN_MARGIN = 5.0


def calculate_sl_price(entry: float, side: str, sb_pct: float) -> float:
    """Calculate stop loss price from entry and stop buffer %."""
    if side == "long":
        return round(entry * (1 - sb_pct / 100), 6)
    else:
        return round(entry * (1 + sb_pct / 100), 6)


def calculate_tp_price(entry: float, sl: float, side: str, rr: float) -> float:
    """Calculate take profit price from entry, SL and R:R ratio."""
    sl_dist = abs(entry - sl)
    tp_dist = sl_dist * rr
    if side == "long":
        return round(entry + tp_dist, 6)
    else:
        return round(entry - tp_dist, 6)


def calculate_position_size(entry: float, sl: float, risk_usd: float,
                             qty_step: float = 0.001) -> float:
    """Calculate position size in base currency units from risk amount."""
    sl_dist = abs(entry - sl)
    if sl_dist == 0:
        return 0.0
    raw_qty = risk_usd / sl_dist
    qty = math.floor(raw_qty / qty_step) * qty_step
    return round(qty, 8)


def enforce_min_order_value(entry: float, qty: float, qty_step: float,
                             min_value: float = BYBIT_MIN_ORDER_VALUE) -> float:
    """Bump qty up so that entry × qty >= min_value (Bybit minimum)."""
    if entry <= 0:
        return qty
    if entry * qty >= min_value:
        return qty
    raw_qty = min_value / entry
    qty = math.ceil(raw_qty / qty_step) * qty_step
    return round(qty, 8)


def calculate_reward_usd(entry: float, tp: float, qty: float, side: str) -> float:
    if side == "long":
        return round((tp - entry) * qty, 4)
    else:
        return round((entry - tp) * qty, 4)


def get_qty_step(instrument_info: dict) -> float:
    """Extract qty step from Bybit instrument info."""
    try:
        return float(instrument_info["lotSizeFilter"]["qtyStep"])
    except Exception:
        return 0.001


def get_price_scale(instrument_info: dict) -> int:
    """Extract price decimal places from Bybit instrument info."""
    try:
        tick = instrument_info["priceFilter"]["tickSize"]
        if "." in tick:
            return len(tick.rstrip("0").split(".")[1])
        return 0
    except Exception:
        return 2


def get_max_leverage(instrument_info: dict, default: int = 50) -> int:
    """Extract max leverage from Bybit instrument info."""
    try:
        return int(float(instrument_info["leverageFilter"]["maxLeverage"]))
    except Exception:
        return default


def build_trade_calc(entry: float, side: str, sb_pct: float, rr: str | float | None,
                     risk_usd: float, account_size: float, account_mode: str,
                     instrument_info: dict, user_max_leverage: int | None = None,
                     mode: str = "futures",
                     available_margin: float | None = None) -> dict:
    """
    Full calculation pipeline. Returns all trade parameters.

    account_mode="account":
        account_size is total capital. risk_usd drives qty.
        Leverage = ceil(position_value / risk_usd) so that
        margin ≈ risk_usd (the minimum collateral to back the position).
        Capped at max_leverage.

    account_mode="margin":
        account_size is the DEDICATED MARGIN for this single trade.
        Optimal leverage = max_leverage (fully deploy the allocated margin).
        position_value = account_size × max_leverage → qty from that.
        actual_risk_usd is then reported from qty × sl_dist.
    """
    qty_step = get_qty_step(instrument_info)
    price_scale = get_price_scale(instrument_info)
    exchange_max_leverage = get_max_leverage(instrument_info)

    # Effective max leverage respects both exchange cap and user preference
    max_leverage = exchange_max_leverage
    if user_max_leverage is not None:
        max_leverage = max(1, min(exchange_max_leverage, int(user_max_leverage)))

    sl = calculate_sl_price(entry, side, sb_pct)
    sl_dist = abs(entry - sl)

    rr_single = None
    rr_display = rr
    if rr is not None:
        if isinstance(rr, str) and "+" not in rr:
            try:
                rr_single = float(rr)
            except ValueError:
                pass
        elif isinstance(rr, (int, float)):
            rr_single = float(rr)

    tp = calculate_tp_price(entry, sl, side, rr_single) if rr_single else None

    # ── Qty & Leverage ────────────────────────────────────────────────────────
    BYBIT_TAKER_FEE = 0.00055   # 0.055% per side (open + close)

    if mode == "spot":
        leverage = 1
        qty = calculate_position_size(entry, sl, risk_usd, qty_step)
        qty = enforce_min_order_value(entry, qty, qty_step)

    elif account_mode == "margin":
        # STEP 1: Size the position by risk, same as account mode
        qty = calculate_position_size(entry, sl, risk_usd, qty_step)
        qty = enforce_min_order_value(entry, qty, qty_step)
        position_value_raw = entry * qty

        # STEP 2: Minimum leverage so margin required ≤ allocated margin
        # leverage = ceil(position_value / allocated_margin)
        if account_size > 0:
            leverage = math.ceil(position_value_raw / account_size)
        else:
            leverage = 1
        # Clamp — never exceed max, never below 1
        leverage = max(1, min(int(leverage), max_leverage))

    else:
        # Account mode: risk_usd drives qty
        qty = calculate_position_size(entry, sl, risk_usd, qty_step)
        qty = enforce_min_order_value(entry, qty, qty_step)
        position_value_raw = entry * qty
        # Minimum leverage so margin ≈ risk_usd (smallest lever ratio that works)
        if risk_usd > 0:
            leverage = math.ceil(position_value_raw / risk_usd)
        else:
            leverage = 1
        leverage = max(1, min(int(leverage), max_leverage))

    position_value = round(entry * qty, 2)
    margin = round(position_value / leverage, 2) if leverage else position_value

    # ── Smart leverage: auto-bump if margin exceeds available wallet balance ──
    leverage_adjusted = False
    if available_margin and available_margin > 0 and margin > available_margin:
        # Find minimum leverage so margin ≤ available_margin
        needed_lev = math.ceil(position_value / available_margin)
        needed_lev = min(needed_lev, max_leverage)       # never exceed exchange max
        new_margin = round(position_value / needed_lev, 2) if needed_lev > 0 else margin
        if new_margin >= BYBIT_MIN_MARGIN:               # only if result is tradeable
            leverage = needed_lev
            margin = new_margin
            leverage_adjusted = True

    target_risk_usd = round(risk_usd, 2)
    actual_risk_usd = round(sl_dist * qty, 2)
    reward_usd = calculate_reward_usd(entry, tp, qty, side) if tp else None

    # Total fees: taker open + taker close (both sides on position_value)
    total_fees = round(position_value * BYBIT_TAKER_FEE * 2, 4)


    # Split TP for 1+2 style (e.g. rr = "1+2")
    tp1 = None
    tp2 = None
    if isinstance(rr, str) and "+" in rr:
        try:
            parts = rr.split("+")
            rr1, rr2 = float(parts[0]), float(parts[1])
            tp1 = calculate_tp_price(entry, sl, side, rr1)
            tp2 = calculate_tp_price(entry, sl, side, rr2)
            tp = tp1  # primary TP for order
            reward_usd = calculate_reward_usd(entry, tp2, qty, side)
        except (ValueError, IndexError):
            pass

    return {
        "entry": round(entry, price_scale),
        "sl": round(sl, price_scale),
        "tp": round(tp, price_scale) if tp else None,
        "tp1": round(tp1, price_scale) if tp1 else None,
        "tp2": round(tp2, price_scale) if tp2 else None,
        "qty": qty,
        "leverage": leverage,
        "leverage_adjusted": leverage_adjusted,
        "position_value": position_value,
        "margin": margin,
        "risk_usd": target_risk_usd,
        "actual_risk_usd": actual_risk_usd,
        "reward_usd": round(reward_usd, 2) if reward_usd else None,
        "sb_pct": sb_pct,
        "rr": rr_display,
        "max_leverage": max_leverage,
        "exchange_max_leverage": exchange_max_leverage,
        "account_mode": account_mode,
        "total_fees": total_fees,
    }
