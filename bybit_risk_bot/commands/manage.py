import logging
from telegram import Update
from telegram.ext import ContextTypes

import storage
import bybit_client as bybit
import formatter
from parser import parse_position_cmd

logger = logging.getLogger(__name__)


async def handle_manage(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /01 BE, /01 close, /01 TP50 etc."""
    text = update.message.text.strip()
    parsed = parse_position_cmd(text)

    if not parsed:
        return False

    pid = parsed["id"]
    cmd = parsed["cmd"]
    pos = storage.get_position(pid)

    if not pos:
        await update.message.reply_text(f"❌ Position #{pid:02d} not found.")
        return True

    ptype = parsed["type"]

    if ptype == "manage":
        await _handle_manage_cmd(update, pid, pos, cmd)
    elif ptype == "edit":
        await _handle_edit_cmd(update, pid, pos, cmd)

    return True


async def _handle_manage_cmd(update, pid, pos, cmd):
    symbol = pos["symbol"]
    side = pos["side"]
    calc = pos["calc"]
    mode = pos["mode"]

    # ── BE (break even) ──────────────────────────────────────────────────────
    if cmd == "be":
        new_sl = calc["entry"]
        try:
            bybit.set_trading_stop(symbol, side, sl=new_sl, mode=mode)
            pos["current_sl"] = new_sl
            storage.save_position(pid, pos)
            await update.message.reply_text(
                f"✅ *#{pid:02d}* SL moved to Break-Even: `${new_sl:,.4f}`",
                parse_mode="Markdown"
            )
        except Exception as e:
            await update.message.reply_text(f"❌ BE failed: {e}")

    # ── BE+N (break even + buffer) ────────────────────────────────────────────
    elif cmd.startswith("be+"):
        try:
            pct = float(cmd[3:])
            if side == "long":
                new_sl = round(calc["entry"] * (1 + pct / 100), 6)
            else:
                new_sl = round(calc["entry"] * (1 - pct / 100), 6)
            bybit.set_trading_stop(symbol, side, sl=new_sl, mode=mode)
            pos["current_sl"] = new_sl
            storage.save_position(pid, pos)
            await update.message.reply_text(
                f"✅ *#{pid:02d}* SL moved to BE+{pct}%: `${new_sl:,.4f}`",
                parse_mode="Markdown"
            )
        except Exception as e:
            await update.message.reply_text(f"❌ BE+ failed: {e}")

    # ── close (full close) ────────────────────────────────────────────────────
    elif cmd == "close":
        try:
            bybit.close_position(symbol, side, calc["qty"], mode)
            storage.delete_position(pid)
            await update.message.reply_text(
                f"✅ *#{pid:02d}* {pos['ticker']} {side.upper()} — Position closed.",
                parse_mode="Markdown"
            )
        except Exception as e:
            await update.message.reply_text(f"❌ Close failed: {e}")

    # ── TP50, TP25, TP75 (partial close %) ───────────────────────────────────
    elif cmd.startswith("tp") and cmd[2:].isdigit():
        pct = int(cmd[2:])
        close_qty = round(calc["qty"] * pct / 100, 8)
        try:
            bybit.close_position(symbol, side, close_qty, mode)
            remaining_qty = round(calc["qty"] - close_qty, 8)
            pos["calc"]["qty"] = remaining_qty
            if remaining_qty <= 0:
                storage.delete_position(pid)
                await update.message.reply_text(
                    f"✅ *#{pid:02d}* Fully closed ({pct}%).", parse_mode="Markdown"
                )
            else:
                storage.save_position(pid, pos)
                await update.message.reply_text(
                    f"✅ *#{pid:02d}* Closed {pct}% — Remaining: `{remaining_qty}` {pos['ticker']}",
                    parse_mode="Markdown"
                )
        except Exception as e:
            await update.message.reply_text(f"❌ Partial close failed: {e}")

    # ── info ──────────────────────────────────────────────────────────────────
    elif cmd == "info":
        try:
            live_price = bybit.get_price(symbol, mode)
        except Exception:
            live_price = None
        msg = formatter.position_info_card(pid, pos, live_price)
        await update.message.reply_text(msg, parse_mode="Markdown")

    else:
        await update.message.reply_text(
            f"❓ Unknown command: `{cmd}`\n\n"
            f"Available: `BE`, `BE+5`, `TP50`, `close`, `info`",
            parse_mode="Markdown"
        )


async def _handle_edit_cmd(update, pid, pos, cmd):
    """Handle /edit 01 sb1 / tp96900 / sl94000"""
    symbol = pos["symbol"]
    side = pos["side"]
    calc = pos["calc"]
    mode = pos["mode"]

    # SB recalculate
    if cmd.startswith("sb"):
        try:
            sb_pct = float(cmd[2:])
            if side == "long":
                new_sl = round(calc["entry"] * (1 - sb_pct / 100), 6)
            else:
                new_sl = round(calc["entry"] * (1 + sb_pct / 100), 6)
            bybit.set_trading_stop(symbol, side, sl=new_sl, mode=mode)
            pos["current_sl"] = new_sl
            pos["calc"]["sl"] = new_sl
            pos["calc"]["sb_pct"] = sb_pct
            storage.save_position(pid, pos)
            await update.message.reply_text(
                f"✅ *#{pid:02d}* SL updated to `${new_sl:,.4f}` (SB {sb_pct}%)",
                parse_mode="Markdown"
            )
        except Exception as e:
            await update.message.reply_text(f"❌ Edit SB failed: {e}")

    # Manual SL
    elif cmd.startswith("sl"):
        try:
            new_sl = float(cmd[2:])
            bybit.set_trading_stop(symbol, side, sl=new_sl, mode=mode)
            pos["current_sl"] = new_sl
            pos["calc"]["sl"] = new_sl
            storage.save_position(pid, pos)
            await update.message.reply_text(
                f"✅ *#{pid:02d}* SL updated to `${new_sl:,.4f}`",
                parse_mode="Markdown"
            )
        except Exception as e:
            await update.message.reply_text(f"❌ Edit SL failed: {e}")

    # Manual TP
    elif cmd.startswith("tp"):
        try:
            new_tp = float(cmd[2:])
            bybit.set_trading_stop(symbol, side, tp=new_tp, mode=mode)
            pos["current_tp"] = new_tp
            pos["calc"]["tp"] = new_tp
            storage.save_position(pid, pos)
            await update.message.reply_text(
                f"✅ *#{pid:02d}* TP updated to `${new_tp:,.4f}`",
                parse_mode="Markdown"
            )
        except Exception as e:
            await update.message.reply_text(f"❌ Edit TP failed: {e}")

    else:
        await update.message.reply_text(
            f"❓ Unknown edit: `{cmd}`\n\nUsage: `/edit {pid:02d} sb1` | `/edit {pid:02d} sl94000` | `/edit {pid:02d} tp97000`",
            parse_mode="Markdown"
        )


async def cmd_positions(update: Update, context: ContextTypes.DEFAULT_TYPE):
    positions = storage.get_positions()
    if not positions:
        await update.message.reply_text("📭 No open positions.")
        return

    mode = storage.get_settings()["mode"]
    prices = {}
    for pid, pos in positions.items():
        try:
            prices[pos["ticker"]] = bybit.get_price(pos["symbol"], mode)
        except Exception:
            pass

    msg = formatter.positions_list(positions, prices)
    await update.message.reply_text(msg, parse_mode="Markdown")
