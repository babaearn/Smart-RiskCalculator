import re
from typing import Optional


class ParsedSignal:
    def __init__(self):
        self.ticker: str = ""
        self.side: str = ""       # long / short
        self.order_type: str = "M"  # M / L
        self.limit_price: Optional[float] = None
        self.sb: float = 1.0
        self.rr: Optional[str] = None  # "1", "2", "1+2", None
        self.error: Optional[str] = None

    def __repr__(self):
        return (f"Signal({self.ticker} {self.side} {self.order_type} "
                f"SB{self.sb} RR{self.rr})")


def parse_signal(text: str) -> Optional[ParsedSignal]:
    """
    Parse both formats:
    1. /signal BTC long M SB1 2
    2. btc l11  /  btc s0.5 2  /  eth l12
    """
    text = text.strip()

    # Remove /signal prefix if present
    if text.lower().startswith("/signal"):
        return _parse_full(text[7:].strip())

    # Try shortkey format
    return _parse_short(text)


def _parse_full(text: str) -> Optional[ParsedSignal]:
    """
    Parse: BTC long M SB1 2
           ETH short L 3200 SB1 2
           BTC long M SB0.5 1+2
    """
    sig = ParsedSignal()
    parts = text.split()
    if len(parts) < 3:
        sig.error = "Not enough arguments"
        return sig

    sig.ticker = parts[0].upper()

    side_raw = parts[1].lower()
    if side_raw in ("long", "l", "buy"):
        sig.side = "long"
    elif side_raw in ("short", "s", "sell"):
        sig.side = "short"
    else:
        sig.error = f"Invalid side: {parts[1]}"
        return sig

    order_raw = parts[2].upper()
    if order_raw == "M":
        sig.order_type = "M"
        idx = 3
    elif order_raw == "L":
        sig.order_type = "L"
        if len(parts) < 5:
            sig.error = "Limit order requires price: L <price>"
            return sig
        try:
            sig.limit_price = float(parts[3])
        except ValueError:
            sig.error = f"Invalid limit price: {parts[3]}"
            return sig
        idx = 4
    else:
        sig.error = f"Invalid order type: {parts[2]}"
        return sig

    # Parse SB
    if idx >= len(parts):
        sig.error = "Missing SB (stop buffer)"
        return sig

    sb_raw = parts[idx].upper()
    if not sb_raw.startswith("SB"):
        sig.error = f"Expected SB, got: {parts[idx]}"
        return sig
    try:
        sig.sb = float(sb_raw[2:])
    except ValueError:
        sig.error = f"Invalid SB value: {sb_raw}"
        return sig
    idx += 1

    # Parse RR (optional)
    if idx < len(parts):
        rr_raw = parts[idx]
        if _valid_rr(rr_raw):
            sig.rr = rr_raw
        else:
            sig.error = f"Invalid R:R value: {rr_raw}"
            return sig

    return sig


def _parse_short(text: str) -> Optional[ParsedSignal]:
    """
    Parse shortkeys:
    btc l11       → BTC long M SB1 RR1
    btc s22       → BTC short M SB2 RR2
    btc l0.5 2    → BTC long M SB0.5 RR2  (space required for decimal)
    eth l12       → ETH long M SB1 RR2
    sol s0.32 1   → SOL short M SB0.32 RR1
    btc l1        → BTC long M SB1 no TP
    """
    sig = ParsedSignal()

    # Pattern: {ticker} {l/s}{sb_decimal} {rr}  (decimal SB, space before RR)
    # or:      {ticker} {l/s}{sb_int}{rr}        (integer SB, RR glued)

    # Split ticker from rest
    parts = text.split(None, 1)
    if len(parts) < 2:
        return None

    sig.ticker = parts[0].upper()
    rest = parts[1].strip()

    # Direction
    if not rest or rest[0].lower() not in ("l", "s"):
        return None

    sig.side = "long" if rest[0].lower() == "l" else "short"
    rest = rest[1:]  # remove direction char

    # Decimal SB with space: "0.5 2" or "0.32 1+2"
    decimal_match = re.match(r'^(\d+\.\d+)(?:\s+(.+))?$', rest)
    if decimal_match:
        try:
            sig.sb = float(decimal_match.group(1))
        except ValueError:
            return None
        rr_raw = decimal_match.group(2)
        if rr_raw and _valid_rr(rr_raw.strip()):
            sig.rr = rr_raw.strip()
        elif rr_raw:
            sig.error = f"Invalid R:R: {rr_raw}"
        return sig

    # Integer SB: "11" = SB1 RR1, "12" = SB1 RR2, "1" = SB1 no RR, "22" = SB2 RR2
    # Strategy: try 2-char split first, then 1-char
    int_match = re.match(r'^(\d+)(.*)$', rest)
    if not int_match:
        sig.error = "Could not parse SB/RR"
        return sig

    num_str = int_match.group(1)
    extra = int_match.group(2).strip()

    # Try: first digit(s) = SB, last digit = RR
    # If num_str is 2+ digits: split last digit as RR
    if len(num_str) >= 2:
        sb_str = num_str[:-1]
        rr_str = num_str[-1]
        # Handle rr_str + extra (for 1+2 style like "11+2" → sb=1, rr=1+2)
        if extra.startswith("+"):
            rr_full = rr_str + extra
            if _valid_rr(rr_full):
                sig.sb = float(sb_str)
                sig.rr = rr_full
                return sig
        if _valid_rr(rr_str):
            sig.sb = float(sb_str)
            sig.rr = rr_str
            return sig

    # Single digit = SB only, no RR
    sig.sb = float(num_str)
    # Handle N+N glued: extra starts with '+' → this is a compound RR like "1+2"
    if extra.startswith("+"):
        full_rr = num_str + extra  # e.g. "1+2"
        if _valid_rr(full_rr):
            sig.sb = float(num_str)
            sig.rr = full_rr
            return sig
    if extra and _valid_rr(extra):
        sig.rr = extra
    return sig


def _valid_rr(s: str) -> bool:
    """Check if string is valid RR: '1', '2', '1+2', '2+3' etc."""
    s = s.strip()
    if re.match(r'^\d+(\.\d+)?$', s):
        return True
    if re.match(r'^\d+(\.\d+)?\+\d+(\.\d+)?$', s):
        return True
    return False


def parse_position_cmd(text: str):
    """
    Parse position management commands:
    /01 BE
    /01 BE+5
    /01 TP50
    /01 close
    /01 info
    /edit 01 sb1
    /edit 01 tp96900
    /edit 01 sl94000
    """
    text = text.strip().lstrip("/")

    # /edit 01 ...
    edit_match = re.match(r'^edit\s+(\d+)\s+(.+)$', text, re.IGNORECASE)
    if edit_match:
        pid = int(edit_match.group(1))
        cmd = edit_match.group(2).strip().lower()
        return {"type": "edit", "id": pid, "cmd": cmd}

    # /01 CMD
    pos_match = re.match(r'^(\d+)\s+(.+)$', text)
    if pos_match:
        pid = int(pos_match.group(1))
        cmd = pos_match.group(2).strip().lower()
        return {"type": "manage", "id": pid, "cmd": cmd}

    return None
