import logging
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes

import storage
import bybit_client as bybit
import risk_calculator as rc
import formatter
from parser import parse_signal

logger = logging.getLogger(__name__)

# Pending confirmations for no-TP orders: {user_id: pending_data}
_pending = {}


async def handle_signal(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str = None):
    """Handle both /signal command and shortkey text."""
    text = text or update.message.text
    sig = parse_signal(text)

    if sig is None:
        return False  # Not a signal, let other handlers try

    if sig.error:
        await update.message.reply_text(f"❌ Parse error: {sig.error}")
        return True

    settings = storage.get_settings()
    mode = settings["mode"]

    # Resolve symbol
    symbol = bybit.resolve_symbol(sig.ticker, mode)
    if not symbol:
        await update.message.reply_text(f"❌ Symbol not found on Bybit: `{sig.ticker}`", parse_mode="Markdown")
        return True

    # Get price
    try:
        if sig.order_type == "M":
            entry_price = bybit.get_price(symbol, mode)
        else:
            entry_price = sig.limit_price
    except Exception as e:
        await update.message.reply_text(f"❌ Failed to get price: {e}")
        return True

    # Get instrument info for qty step / price scale
    try:
        instrument_info = bybit.get_instrument_info(symbol, mode)
    except Exception as e:
        await update.message.reply_text(f"❌ Failed to get instrument info: {e}")
        return True

    # Risk calculation
    risk_usd = settings["account_size"] * settings["risk_pct"] / 100
    calc = rc.build_trade_calc(
        entry=entry_price,
        side=sig.side,
        sb_pct=sig.sb,
        rr=sig.rr,
        risk_usd=risk_usd,
        account_size=settings["account_size"],
        instrument_info=instrument_info,
        mode=mode,
    )

    if calc["qty"] <= 0:
        await update.message.reply_text("❌ Calculated qty is 0. Check account size and risk settings.")
        return True

    pid = storage.next_id()

    # No TP — ask confirmation
    if not sig.rr:
        _pending[update.effective_user.id] = {
            "pid": pid, "symbol": symbol, "sig": sig, "calc": calc, "mode": mode
        }
        msg = formatter.confirm_no_tp_msg(pid, sig.ticker, sig.side, calc)
        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✅ Confirm", callback_data=f"confirm_order:{update.effective_user.id}"),
                InlineKeyboardButton("❌ Cancel", callback_data=f"cancel_order:{update.effective_user.id}"),
            ]
        ])
        await update.message.reply_text(msg, parse_mode="Markdown", reply_markup=keyboard)
        return True

    # Execute order
    await _execute_order(update, pid, symbol, sig, calc, mode)
    return True


async def handle_confirm_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data

    if data.startswith("confirm_order:"):
        user_id = int(data.split(":")[1])
        pending = _pending.pop(user_id, None)
        if not pending:
            await query.edit_message_text("❌ Order expired.")
            return
        # Execute with a fake update pointing to right message
        await _execute_order_from_callback(query, pending["pid"], pending["symbol"],
                                            pending["sig"], pending["calc"], pending["mode"])

    elif data.startswith("cancel_order:"):
        user_id = int(data.split(":")[1])
        _pending.pop(user_id, None)
        # Decrement counter since we didn't use this ID
        await query.edit_message_text("❌ Order cancelled.")


async def _execute_order(update: Update, pid: int, symbol: str, sig, calc: dict, mode: str):
    try:
        if mode == "futures":
            bybit.set_leverage(symbol, calc["leverage"], mode)

        result = bybit.place_order(
            symbol=symbol,
            side=sig.side,
            qty=calc["qty"],
            order_type="Market" if sig.order_type == "M" else "Limit",
            price=sig.limit_price if sig.order_type == "L" else None,
            sl=calc["sl"],
            tp=calc["tp"],
            mode=mode,
        )

        if result.get("retCode") != 0:
            await update.message.reply_text(f"❌ Bybit error: {result.get('retMsg')}")
            return

        order_id = result["result"]["orderId"]

        # Save position
        pos = {
            "ticker": sig.ticker.upper(),
            "symbol": symbol,
            "side": sig.side,
            "order_type": sig.order_type,
            "order_id": order_id,
            "calc": calc,
            "current_sl": calc["sl"],
            "current_tp": calc["tp"],
            "mode": mode,
            "status": "open",
        }
        storage.save_position(pid, pos)

        msg = formatter.trade_card(pid, sig.ticker.upper(), sig.side, calc, sig.order_type)
        await update.message.reply_text(f"✅ Order placed!\n\n{msg}", parse_mode="Markdown")

    except Exception as e:
        logger.error(f"Order execution error: {e}")
        await update.message.reply_text(f"❌ Order failed: {e}")


async def _execute_order_from_callback(query, pid, symbol, sig, calc, mode):
    try:
        if mode == "futures":
            bybit.set_leverage(symbol, calc["leverage"], mode)

        result = bybit.place_order(
            symbol=symbol,
            side=sig.side,
            qty=calc["qty"],
            order_type="Market" if sig.order_type == "M" else "Limit",
            price=sig.limit_price if sig.order_type == "L" else None,
            sl=calc["sl"],
            tp=None,  # No TP confirmed
            mode=mode,
        )

        if result.get("retCode") != 0:
            await query.edit_message_text(f"❌ Bybit error: {result.get('retMsg')}")
            return

        order_id = result["result"]["orderId"]
        pos = {
            "ticker": sig.ticker.upper(),
            "symbol": symbol,
            "side": sig.side,
            "order_type": sig.order_type,
            "order_id": order_id,
            "calc": calc,
            "current_sl": calc["sl"],
            "current_tp": None,
            "mode": mode,
            "status": "open",
        }
        storage.save_position(pid, pos)

        msg = formatter.trade_card(pid, sig.ticker.upper(), sig.side, calc, sig.order_type)
        await query.edit_message_text(f"✅ Order placed!\n\n{msg}", parse_mode="Markdown")

    except Exception as e:
        logger.error(f"Order execution error: {e}")
        await query.edit_message_text(f"❌ Order failed: {e}")
