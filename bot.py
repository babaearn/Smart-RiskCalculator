"""
Bybit Risk Calculator Bot — Main entry point
Railway deployment ready.
"""
import logging
import re

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    filters,
    ContextTypes,
)

import config
import bybit_client as bybit
from commands.signal import handle_signal, handle_trade_confirm
from commands.manage import handle_manage, _MANAGE_RE
from commands.edit import handle_edit
from commands.settings import (
    handle_set,
    handle_fix,
    handle_account,
    handle_positions,
    handle_start,
)

logger = logging.getLogger(__name__)

# ── Auth guard ────────────────────────────────────────────
def auth_only(func):
    """Decorator: only allow ALLOWED_USER_ID to interact."""
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        user_id = update.effective_user.id
        if config.ALLOWED_USER_ID != 0 and user_id != config.ALLOWED_USER_ID:
            logger.warning(f"Unauthorized access attempt from user_id={user_id}")
            await update.message.reply_text("⛔ Unauthorized")
            return
        return await func(update, context)
    return wrapper


# ── Shortkey detector ─────────────────────────────────────
# Matches: btc l11, eth s22, sol l0.5 2, etc.
_SHORTKEY_RE = re.compile(
    r"^(\w+)\s+([ls])((?:\d+\.\d+|\d+))(?:\s+(\d+(?:\+\d+)?))?$",
    re.IGNORECASE
)

@auth_only
async def message_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Route plain text messages to correct handler."""
    text = update.message.text.strip()

    # /01 BE, /01 close etc
    if _MANAGE_RE.match(text):
        await handle_manage(update, context)
        return

    # Shortkey signals: btc l11, eth s22
    if _SHORTKEY_RE.match(text):
        await handle_signal(update, context)
        return

    # Ignore unknown messages silently


# ── Wrappers with auth ────────────────────────────────────
@auth_only
async def signal_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await handle_signal(update, context)

@auth_only
async def set_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await handle_set(update, context)

@auth_only
async def fix_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await handle_fix(update, context)

@auth_only
async def account_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await handle_account(update, context)

@auth_only
async def positions_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await handle_positions(update, context)

@auth_only
async def edit_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await handle_edit(update, context)

@auth_only
async def start_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await handle_start(update, context)


# ── Callback query (confirm/cancel buttons) ───────────────
async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.callback_query.from_user.id
    if config.ALLOWED_USER_ID != 0 and user_id != config.ALLOWED_USER_ID:
        await update.callback_query.answer("⛔ Unauthorized")
        return
    await handle_trade_confirm(update, context)


def main():
    logger.info("Starting Bybit Risk Calculator Bot...")
    logger.info(f"Testnet: {config.BYBIT_TESTNET}")
    logger.info(f"Allowed user: {config.ALLOWED_USER_ID}")

    # Pre-load valid symbols
    bybit.refresh_symbols()

    app = Application.builder().token(config.TELEGRAM_BOT_TOKEN).build()

    # Commands
    app.add_handler(CommandHandler("start", start_handler))
    app.add_handler(CommandHandler("help", start_handler))
    app.add_handler(CommandHandler("signal", signal_handler))
    app.add_handler(CommandHandler("set", set_handler))
    app.add_handler(CommandHandler("fix", fix_handler))
    app.add_handler(CommandHandler("account", account_handler))
    app.add_handler(CommandHandler("positions", positions_handler))
    app.add_handler(CommandHandler("edit", edit_handler))

    # Inline button callbacks
    app.add_handler(CallbackQueryHandler(callback_handler))

    # Plain text message router (shortkeys + /01 commands)
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND,
        message_router
    ))

    logger.info("Bot polling started ✅")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
