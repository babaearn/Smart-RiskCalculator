def trade_card(pid: int, ticker: str, side: str, calc: dict,
               order_type: str = "Market", status: str = "OPEN") -> str:
    side_emoji = "🟢" if side == "long" else "🔴"
    side_label = "LONG" if side == "long" else "SHORT"
    order_label = "MARKET" if order_type == "M" else "LIMIT"

    tp_line = ""
    if calc.get("tp1") and calc.get("tp2"):
        tp_line = (f"TP1:       ${calc['tp1']:,.4f}  (50% → R:R 1:{calc['rr'].split('+')[0]})\n"
                   f"TP2:       ${calc['tp2']:,.4f}  (50% → R:R 1:{calc['rr'].split('+')[1]})\n")
    elif calc.get("tp"):
        rr_label = f"R:R 1:{calc['rr']}" if calc.get("rr") else ""
        tp_line = f"Take Prof: ${calc['tp']:,.4f}  ({rr_label})\n"
    else:
        tp_line = "Take Prof: None (no TP set)\n"

    reward_line = ""
    if calc.get("reward_usd"):
        reward_line = f"Reward:    ${calc['reward_usd']:.2f}\n"

    msg = (
        f"{side_emoji} *#{pid:02d} | {ticker} {side_label}* — {order_label}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Entry:     ${calc['entry']:,.4f}\n"
        f"Stop Loss: ${calc['sl']:,.4f}  (SB {calc['sb_pct']}%)\n"
        f"{tp_line}"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Risk:      ${calc['risk_usd']:.2f}\n"
        f"{reward_line}"
        f"Qty:       {calc['qty']} {ticker}\n"
        f"Leverage:  {calc['leverage']}x (auto)\n"
        f"Margin:    ~${calc['margin']:.2f}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"/`{pid:02d}` BE  |  /`{pid:02d}` TP50  |  /`{pid:02d}` close  |  /`{pid:02d}` info"
    )
    return msg


def position_info_card(pid: int, pos: dict, live_price: float = None) -> str:
    side_emoji = "🟢" if pos["side"] == "long" else "🔴"
    side_label = pos["side"].upper()
    calc = pos["calc"]

    pnl_line = ""
    if live_price:
        if pos["side"] == "long":
            pnl = (live_price - calc["entry"]) * calc["qty"]
        else:
            pnl = (calc["entry"] - live_price) * calc["qty"]
        pnl_emoji = "✅" if pnl >= 0 else "❌"
        pnl_line = f"Live PnL:  {pnl_emoji} ${pnl:.2f}  @ ${live_price:,.4f}\n"

    tp_line = ""
    if calc.get("tp1"):
        tp_line = f"TP1:       ${calc['tp1']:,.4f}\nTP2:       ${calc['tp2']:,.4f}\n"
    elif calc.get("tp"):
        tp_line = f"Take Prof: ${calc['tp']:,.4f}\n"
    else:
        tp_line = "Take Prof: None\n"

    msg = (
        f"{side_emoji} *#{pid:02d} | {pos['ticker']} {side_label}*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Entry:     ${calc['entry']:,.4f}\n"
        f"Stop Loss: ${pos.get('current_sl', calc['sl']):,.4f}\n"
        f"{tp_line}"
        f"{pnl_line}"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Qty:       {calc['qty']} {pos['ticker']}\n"
        f"Risk:      ${calc['risk_usd']:.2f}\n"
    )
    return msg


def positions_list(positions: dict, prices: dict = None) -> str:
    if not positions:
        return "📭 No open positions."

    lines = ["📊 *Open Positions*\n━━━━━━━━━━━━━━━━━━━━"]
    for pid, pos in sorted(positions.items(), key=lambda x: int(x[0])):
        calc = pos["calc"]
        side_emoji = "🟢" if pos["side"] == "long" else "🔴"
        side_label = pos["side"].upper()
        live = prices.get(pos["ticker"]) if prices else None
        pnl_str = ""
        if live:
            if pos["side"] == "long":
                pnl = (live - calc["entry"]) * calc["qty"]
            else:
                pnl = (calc["entry"] - live) * calc["qty"]
            pnl_str = f"  PnL: {'✅' if pnl >= 0 else '❌'} ${pnl:.2f}"
        lines.append(
            f"{side_emoji} *#{int(pid):02d}* {pos['ticker']} {side_label} "
            f"| Entry ${calc['entry']:,.2f} | SL ${pos.get('current_sl', calc['sl']):,.2f}"
            f"{pnl_str}"
        )

    lines.append("\n/positions to refresh")
    return "\n".join(lines)


def confirm_no_tp_msg(pid_preview: int, ticker: str, side: str, calc: dict) -> str:
    side_label = "LONG" if side == "long" else "SHORT"
    return (
        f"⚠️ *No TP specified for #{pid_preview:02d} {ticker} {side_label}*\n\n"
        f"Entry:     ${calc['entry']:,.4f}\n"
        f"Stop Loss: ${calc['sl']:,.4f}\n"
        f"Risk:      ${calc['risk_usd']:.2f}\n\n"
        f"Confirm order with SL only?"
    )


def settings_card(settings: dict) -> str:
    return (
        f"⚙️ *Account Settings*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Account Size:  ${settings['account_size']:,.2f}\n"
        f"Risk per trade: {settings['risk_pct']}%\n"
        f"Risk amount:    ${settings['account_size'] * settings['risk_pct'] / 100:.2f}\n"
        f"Mode:          {settings['mode'].upper()}\n"
    )
