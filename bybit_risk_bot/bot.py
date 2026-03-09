import logging
import re
import sys

from telegram import Update
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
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
from commands.settings import cmd_set, cmd_fix, cmd_account
from commands.manage import handle_manage, cmd_positions
from commands.signal import handle_signal, handle_confirm_callback

# ─── Logging ──────────────────────────────────────────────────────────────────

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
    handlers=[logging.StreamHandler(sys.stdout)],
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)

HELP_TEXT = (
    "📘 *Bybit Risk Calculator Help*\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "*Setup Commands*\n"
    "`/set amount 1000` — Set account size (USD)\n"
    "`/set risk 1` — Set risk % per trade\n"
    "`/fix futures` — Use futures mode\n"
    "`/fix spot` — Use spot mode\n"
    "`/account` — Show current settings\n\n"
    "*Signal Commands*\n"
    "`/signal BTC long M SB1 2`\n"
    "`/signal ETH short L 3200 SB0.5 1`\n"
    "`/signal BTC long M SB1 1+2` — Split TP (50/50)\n"
    "`/signal BTC long M SB1` — No TP (asks confirm)\n\n"
    "*Shortkey Signals*\n"
    "`btc l11` → LONG, SB1%, RR1:1\n"
    "`btc s22` → SHORT, SB2%, RR1:2\n"
    "`eth l0.5 2` → LONG, SB0.5%, RR1:2\n"
    "`sol s1 1+2` → SHORT, split TP\n\n"
    "*Manage Open Position*\n"
    "`/01 BE` — Move SL to break-even\n"
    "`/01 BE+5` — Move SL to BE +5%\n"
    "`/01 TP50` — Close 50%\n"
    "`/01 close` — Close 100%\n"
    "`/01 info` — Show live position info\n\n"
    "*Edit Existing Position*\n"
    "`/edit 01 sb1` — Recalculate SL from SB 1%\n"
    "`/edit 01 sl94000` — Set SL manually\n"
    "`/edit 01 tp97000` — Set TP manually\n"
    "`/positions` — List all open positions\n\n"
    "`/miniapp` — Open click-based trading Mini App\n\n"
    "*Guidance*\n"
    "1. Set `/set amount` and `/set risk` before trading.\n"
    "2. Use `SB` as stop-buffer percent from entry.\n"
    "3. Use `RR` as reward ratio (`1`, `2`, `1+2`, etc).\n"
    "4. Use `/positions` anytime to refresh open trades.\n"
    "5. Use `/help` anytime to view this guide again."
)


class TokenMaskFilter(logging.Filter):
    def filter(self, record):
        msg = str(record.getMessage())
        if config.BYBIT_API_KEY and config.BYBIT_API_KEY in msg:
            record.msg = msg.replace(config.BYBIT_API_KEY, "***BYBIT_KEY***")
        if config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_BOT_TOKEN in msg:
            record.msg = msg.replace(config.TELEGRAM_BOT_TOKEN, "***TG_TOKEN***")
        return True


for handler in logging.root.handlers:
    handler.addFilter(TokenMaskFilter())


# ─── Auth ─────────────────────────────────────────────────────────────────────

def auth_only(func):
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if config.ALLOWED_USER_ID and update.effective_user.id != config.ALLOWED_USER_ID:
            logger.warning(f"Unauthorized: {update.effective_user.id}")
            return
        return await func(update, context)
    return wrapper


# ─── Handlers ─────────────────────────────────────────────────────────────────

@auth_only
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    testnet_label = "🧪 TESTNET" if config.BYBIT_TESTNET else "🔴 MAINNET"
    await update.message.reply_text(
        f"🚀 *Bybit Risk Calculator Bot*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"{testnet_label}\n\n"
        f"Use `/help` to view all commands and full trading guidance.",
        parse_mode="Markdown"
    )


@auth_only
async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(HELP_TEXT, parse_mode="Markdown")


@auth_only
async def cmd_miniapp(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not config.MINIAPP_URL:
        await update.message.reply_text(
            "❌ MINIAPP_URL is not configured in .env.\\n"
            "Set MINIAPP_URL=https://your-domain and restart bot."
        )
        return

    keyboard = InlineKeyboardMarkup(
        [[InlineKeyboardButton("🚀 Open Mini App", web_app=WebAppInfo(url=config.MINIAPP_URL))]]
    )
    await update.message.reply_text(
        "Open the click-based trading cockpit:",
        reply_markup=keyboard,
    )


@auth_only
async def handle_signal_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await handle_signal(update, context, update.message.text)


@auth_only
async def handle_edit_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await handle_manage(update, context)


@auth_only
async def handle_positions_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await cmd_positions(update, context)


@auth_only
async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await handle_confirm_callback(update, context)


@auth_only
async def handle_free_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Shortkeys: btc l11, eth s22, sol l0.5 2"""
    text = update.message.text.strip()
    if re.match(r'^[a-zA-Z]{2,10}\s+[lsLS]\S*', text):
        await handle_signal(update, context, text)


@auth_only
async def handle_slash_number(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/01 BE, /02 close, /edit 01 sl94000"""
    await handle_manage(update, context)


# ─── Main ─────────────────────────────────────────────────────────────────────

def main():
    if not config.TELEGRAM_BOT_TOKEN:
        logger.error("TELEGRAM_BOT_TOKEN not set!")
        sys.exit(1)
    if not config.BYBIT_API_KEY or not config.BYBIT_API_SECRET:
        logger.error("BYBIT API keys not set!")
        sys.exit(1)

    logger.info(f"Bot starting | Testnet={config.BYBIT_TESTNET}")

    bybit.load_symbols("linear")
    bybit.load_symbols("spot")

    app = Application.builder().token(config.TELEGRAM_BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("set", cmd_set))
    app.add_handler(CommandHandler("fix", cmd_fix))
    app.add_handler(CommandHandler("account", cmd_account))
    app.add_handler(CommandHandler("positions", handle_positions_cmd))
    app.add_handler(CommandHandler("miniapp", cmd_miniapp))
    app.add_handler(CommandHandler("signal", handle_signal_cmd))
    app.add_handler(CommandHandler("edit", handle_edit_cmd))

    # /01 BE, /02 close etc — numeric slash commands
    app.add_handler(MessageHandler(
        filters.TEXT & filters.Regex(r'^/\d+\s+\w+'),
        handle_slash_number
    ))

    # Free text shortkeys
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND,
        handle_free_text
    ))

    # Inline buttons (confirm/cancel)
    app.add_handler(CallbackQueryHandler(handle_callback))

    logger.info("Polling started...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
