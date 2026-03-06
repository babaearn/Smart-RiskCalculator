from telegram import Update
from telegram.ext import ContextTypes
import storage
import formatter


async def cmd_set(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args
    if len(args) < 2:
        await update.message.reply_text(
            "Usage:\n`/set amount 1000` — set account size\n`/set risk 1` — set risk %",
            parse_mode="Markdown"
        )
        return

    key = args[0].lower()
    try:
        value = float(args[1])
    except ValueError:
        await update.message.reply_text("❌ Value must be a number.")
        return

    if key == "amount":
        storage.update_settings("account_size", value)
        await update.message.reply_text(f"✅ Account size set to *${value:,.2f}*", parse_mode="Markdown")
    elif key == "risk":
        if value <= 0 or value > 100:
            await update.message.reply_text("❌ Risk % must be between 0 and 100.")
            return
        storage.update_settings("risk_pct", value)
        risk_usd = storage.get_settings()["account_size"] * value / 100
        await update.message.reply_text(
            f"✅ Risk set to *{value}%* (${risk_usd:.2f} per trade)",
            parse_mode="Markdown"
        )
    else:
        await update.message.reply_text("❌ Unknown setting. Use `amount` or `risk`.", parse_mode="Markdown")


async def cmd_fix(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args
    if not args:
        await update.message.reply_text("Usage: `/fix spot` or `/fix futures`", parse_mode="Markdown")
        return

    mode = args[0].lower()
    if mode not in ("spot", "futures"):
        await update.message.reply_text("❌ Mode must be `spot` or `futures`.", parse_mode="Markdown")
        return

    storage.update_settings("mode", mode)
    emoji = "📈" if mode == "futures" else "🪙"
    await update.message.reply_text(f"{emoji} Mode set to *{mode.upper()}*", parse_mode="Markdown")


async def cmd_account(update: Update, context: ContextTypes.DEFAULT_TYPE):
    settings = storage.get_settings()
    msg = formatter.settings_card(settings)
    await update.message.reply_text(msg, parse_mode="Markdown")
