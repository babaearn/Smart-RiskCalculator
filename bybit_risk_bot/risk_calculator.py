from __future__ import annotations

import math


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
    """Calculate position size in base currency units."""
    sl_dist = abs(entry - sl)
    if sl_dist == 0:
        return 0.0
    raw_qty = risk_usd / sl_dist
    # Round down to nearest qty_step
    qty = math.floor(raw_qty / qty_step) * qty_step
    return round(qty, 8)


def calculate_leverage(entry: float, qty: float, risk_usd: float,
                        account_size: float, max_leverage: int = 50) -> int:
    """
    Auto-calculate minimum leverage needed to open the position.
    position_value = entry * qty
    required_margin = position_value / leverage
    We want required_margin to be reasonable — target ~risk_usd * 3 as margin.
    """
    position_value = entry * qty
    # Minimum leverage so margin used ≈ risk amount * some multiplier
    # Actually: leverage = position_value / margin
    # We target margin = risk_usd (put up only what you risk)
    if risk_usd <= 0:
        return 1
    leverage = math.ceil(position_value / risk_usd)
    leverage = max(1, min(leverage, max_leverage))
    return int(leverage)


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
                     risk_usd: float, account_size: float,
                     instrument_info: dict, user_max_leverage: int | None = None,
                     mode: str = "futures") -> dict:
    """Full calculation pipeline. Returns all trade parameters."""
    qty_step = get_qty_step(instrument_info)
    price_scale = get_price_scale(instrument_info)
    exchange_max_leverage = get_max_leverage(instrument_info)
    max_leverage = exchange_max_leverage
    if user_max_leverage is not None:
        max_leverage = max(1, min(exchange_max_leverage, int(user_max_leverage)))

    sl = calculate_sl_price(entry, side, sb_pct)

    rr_single = None
    rr_display = rr
    if rr is not None:
        if isinstance(rr, str) and "+" not in rr:
            rr_single = float(rr)
        elif isinstance(rr, (int, float)):
            rr_single = float(rr)

    tp = calculate_tp_price(entry, sl, side, rr_single) if rr_single else None

    qty = calculate_position_size(entry, sl, risk_usd, qty_step)
    if mode == "spot":
        leverage = 1
    else:
        leverage = calculate_leverage(entry, qty, risk_usd, account_size, max_leverage=max_leverage)

    position_value = round(entry * qty, 2)
    margin = round(position_value / leverage, 2) if leverage else position_value
    target_risk_usd = round(risk_usd, 2)
    actual_risk_usd = round(abs(entry - sl) * qty, 2)
    reward_usd = calculate_reward_usd(entry, tp, qty, side) if tp else None

    # Split TP for 1+2 style
    tp1 = None
    tp2 = None
    if isinstance(rr, str) and "+" in rr:
        parts = rr.split("+")
        rr1, rr2 = float(parts[0]), float(parts[1])
        tp1 = calculate_tp_price(entry, sl, side, rr1)
        tp2 = calculate_tp_price(entry, sl, side, rr2)
        tp = tp1  # primary TP for order
        reward_usd = calculate_reward_usd(entry, tp2, qty, side)

    return {
        "entry": round(entry, price_scale),
        "sl": round(sl, price_scale),
        "tp": round(tp, price_scale) if tp else None,
        "tp1": round(tp1, price_scale) if tp1 else None,
        "tp2": round(tp2, price_scale) if tp2 else None,
        "qty": qty,
        "leverage": leverage,
        "position_value": position_value,
        "margin": margin,
        "risk_usd": target_risk_usd,
        "actual_risk_usd": actual_risk_usd,
        "reward_usd": round(reward_usd, 2) if reward_usd else None,
        "sb_pct": sb_pct,
        "rr": rr_display,
        "max_leverage": max_leverage,
        "exchange_max_leverage": exchange_max_leverage,
    }
