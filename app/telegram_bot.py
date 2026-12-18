import asyncio
import io
import logging
from zoneinfo import ZoneInfo
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, filters
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.config import settings, bot_state
from app.auth import login_flattrade, verify_pi_session
from app.scrip_master import scrip_master
from app.ws_feed import FlattradeWS
from app.engine import ScalpEngine
from app.journal import get_journal_summary, export_trades_csv_bytes

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")

tg_app: Application | None = None
engine: ScalpEngine | None = None


def build_detailed_guide() -> str:
    cfg = bot_state.config
    ref_label = "LTP (before buy)" if cfg.target_from_ltp else "Fill Price (actual buy)"
    return (
        "📘 **FLATTRADE SCALPER — COMPLETE COMMAND & USAGE GUIDE**\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "🚀 **1. HOW TO START A SCALPING LOOP**\n"
        "Send any NFO option in plain text (`<SYMBOL> <DDMMM> <STRIKE> <CE|PE>`):\n\n"
        "• **Fixed-Target Mode:**\n"
        "  `nifty 29dec 26400 ce`\n"
        f"  _Buys `{cfg.entry_offset:.2f}` below LTP, sets SL `{cfg.sl_points:.2f}` pts down, books profit at `+{cfg.target_points:.2f}` pts, and repeats automatically until a Stop-Loss hits._\n\n"
        "• **Trailing Stop-Loss Mode:**\n"
        "  `/trail nifty 29dec 26400 ce`\n"
        f"  _Buys `{cfg.entry_offset:.2f}` below LTP, sets SL `{cfg.sl_points:.2f}` pts down. Once price moves `+{cfg.trail_trigger:.2f}` pts up, moves SL to your exact buy price (breakeven) and trails SL upward by `{cfg.trail_step:.2f}` for every `{cfg.trail_step:.2f}` tick up._\n\n"
        "⚙️ **2. LIVE STRATEGY SETTINGS (Change Anytime)**\n"
        f"• `/lots <number>` — Number of lots per trade.\n"
        f"  _Current:_ `{cfg.lots}` | _Example:_ `/lots 2`\n"
        f"• `/offset <points>` — Discount below LTP for Limit Buy entry.\n"
        f"  _Current:_ `{cfg.entry_offset:.2f}` | _Example:_ `/offset 0.10`\n"
        f"• `/sl <points>` — Initial Stop-Loss distance below buy fill price.\n"
        f"  _Current:_ `{cfg.sl_points:.2f}` | _Example:_ `/sl 1.50`\n"
        f"• `/target <points>` — Profit target distance (Fixed-Target mode).\n"
        f"  _Current:_ `{cfg.target_points:.2f}` | _Example:_ `/target 0.50`\n"
        f"• `/ref <ltp|fill>` — Base price used to measure target/trigger.\n"
        f"  _Current:_ `{ref_label}` | _Example:_ `/ref fill`\n"
        f"• `/timeout <seconds>` — Cancel & re-quote unfilled buy order after X sec.\n"
        f"  _Current:_ `{cfg.entry_timeout_sec}s` | _Example:_ `/timeout 10`\n"
        f"• `/cutoff <HH:MM>` — Auto-stop time in IST (24-hr clock).\n"
        f"  _Current:_ `{cfg.square_off_time}` | _Example:_ `/cutoff 15:20`\n\n"
        "🎮 **3. CONTROL & REPORTING COMMANDS**\n"
        "• `/status` — View live state, active contract, LTP, SL, Target, and session net INR P&L.\n"
        "• `/stop` — Cancel pending orders immediately and pause the loop (`IDLE`).\n"
        "• `/report` — View Today & All-Time post-tax INR P&L summary + download `trades.csv`.\n"
        "• `/login` — Refresh your daily Flattrade session token manually.\n"
        "• `/help` — Show this full manual again.\n\n"
        "💡 _Tip: Update settings like `/lots 2` or `/sl 1.5` before sending your option contract._"
    )


async def send_tg(text: str):
    if tg_app:
        await tg_app.bot.send_message(
            chat_id=settings.TELEGRAM_CHAT_ID,
            text=text,
            parse_mode="Markdown"
        )


def is_authorized(update: Update) -> bool:
    return str(update.effective_chat.id) == str(settings.TELEGRAM_CHAT_ID)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return
    await update.message.reply_text(build_detailed_guide(), parse_mode="Markdown")


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return
    cfg = bot_state.config
    mode_str = "TRAIL" if bot_state.trail_mode else "FIXED"
    await update.message.reply_text(
        f"📡 **Bot Status:** `{bot_state.state}` (`{mode_str}`)\n"
        f"Symbol: `{bot_state.active_symbol or 'None'}` (Lot: `{bot_state.lot_size}`)\n"
        f"LTP: `{bot_state.current_ltp:.2f}` | Entry: `{bot_state.entry_price:.2f}`\n"
        f"SL: `{bot_state.sl_price:.2f}` | Target/Trig: `{bot_state.target_price:.2f}`\n"
        f"Wins: `{bot_state.trades_won}` | Gross: `₹{bot_state.session_gross_inr:+.2f}` | Taxes: `-₹{bot_state.session_taxes_inr:.2f}`\n"
        f"💵 **Session Net P&L: `₹{bot_state.session_net_inr:+.2f}`**\n\n"
        f"⚙️ **Config:** Lots=`{cfg.lots}`, Offset=`{cfg.entry_offset}`, SL=`{cfg.sl_points}`, "
        f"Target=`{cfg.target_points}`, Ref=`{'LTP' if cfg.target_from_ltp else 'FILL'}`, Timeout=`{cfg.entry_timeout_sec}s`",
        parse_mode="Markdown"
    )


async def cmd_report(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return
    s = get_journal_summary()
    if not s.get("exists") or s["all_trades"] == 0:
        await update.message.reply_text("📭 No closed trades recorded in SQLite yet.", parse_mode="Markdown")
        return

    today_wr = (s["today_wins"] / s["today_trades"] * 100) if s["today_trades"] > 0 else 0.0
    all_wr = (s["all_wins"] / s["all_trades"] * 100) if s["all_trades"] > 0 else 0.0

    msg = (
        "📒 **Trade Journal Report (Post-Tax)**\n\n"
        f"**Today:** `{s['today_trades']}` trades (`{today_wr:.0f}%` win rate)\n"
        f"• Gross: `₹{s['today_gross_inr']:+.2f}` | Taxes: `-₹{s['today_taxes_inr']:.2f}`\n"
        f"• 💵 **Net Today: `₹{s['today_net_inr']:+.2f}`**\n\n"
        f"**All-Time:** `{s['all_trades']}` trades (`{all_wr:.0f}%` win rate)\n"
        f"• Gross: `₹{s['all_gross_inr']:+.2f}` | Taxes: `-₹{s['all_taxes_inr']:.2f}`\n"
        f"• 💵 **Net All-Time: `₹{s['all_net_inr']:+.2f}`**"
    )
    await update.message.reply_text(msg, parse_mode="Markdown")
    csv_bytes = export_trades_csv_bytes()
    await update.message.reply_document(document=io.BytesIO(csv_bytes), filename="trades.csv")


async def cmd_stop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return
    await engine.stop_scalping("Manual `/stop` command")


async def cmd_set_param(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return
    cmd = update.message.text.split()[0].lstrip("/").lower()
    if not context.args:
        await update.message.reply_text(f"Usage: `/{cmd} <value>`", parse_mode="Markdown")
        return

    val = context.args[0].strip()
    cfg = bot_state.config
    try:
        if cmd == "lots":
            cfg.lots = max(1, int(val))
        elif cmd == "offset":
            cfg.entry_offset = max(0.0, float(val))
        elif cmd == "sl":
            cfg.sl_points = max(0.05, float(val))
        elif cmd == "target":
            cfg.target_points = max(0.05, float(val))
        elif cmd == "ref":
            cfg.target_from_ltp = (val.lower() == "ltp")
        elif cmd == "timeout":
            cfg.entry_timeout_sec = max(3, int(val))
        elif cmd == "cutoff":
            cfg.square_off_time = val
        await update.message.reply_text(f"✅ Updated `{cmd}` -> `{val}`", parse_mode="Markdown")
    except Exception as e:
        await update.message.reply_text(f"❌ Invalid value: {e}")


async def cmd_login(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return
    await update.message.reply_text("🔄 Refreshing Flattrade session...")
    await bootstrap_session()
    await update.message.reply_text("✅ Ready! Send an option name (e.g., `nifty 29dec 26400 ce`).", parse_mode="Markdown")


async def cmd_trail(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return
    if bot_state.running:
        await update.message.reply_text("⚠️ Scalper is already running. Send `/stop` first.", parse_mode="Markdown")
        return
    if not context.args:
        await update.message.reply_text("Usage: `/trail nifty 29dec 26400 ce`", parse_mode="Markdown")
        return
    query = " ".join(context.args)
    try:
        inst = await scrip_master.resolve_human_query(query)
        await engine.start_scalping(inst, trail_mode=True)
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")


async def handle_option_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update):
        return
    text = update.message.text.strip()
    if bot_state.running:
        await update.message.reply_text("⚠️ Scalper is currently running. Send `/stop` first before switching contracts.", parse_mode="Markdown")
        return

    try:
        inst = await scrip_master.resolve_human_query(text)
        await engine.start_scalping(inst, trail_mode=False)
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")


async def bootstrap_session():
    await login_flattrade()
    await verify_pi_session()
    await scrip_master.sync()


async def main():
    global tg_app, engine

    tg_app = Application.builder().token(settings.TELEGRAM_BOT_TOKEN).build()
    ws_client = FlattradeWS(
        on_tick_callback=lambda ltp: engine.on_tick(ltp),
        on_order_callback=lambda msg: engine.on_order_update(msg)
    )
    engine = ScalpEngine(notify_fn=send_tg, ws_client=ws_client)

    tg_app.add_handler(CommandHandler(["start", "help"], cmd_help))
    tg_app.add_handler(CommandHandler("status", cmd_status))
    tg_app.add_handler(CommandHandler("report", cmd_report))
    tg_app.add_handler(CommandHandler("stop", cmd_stop))
    tg_app.add_handler(CommandHandler("login", cmd_login))
    tg_app.add_handler(CommandHandler("trail", cmd_trail))
    for param in ["lots", "offset", "sl", "target", "ref", "timeout", "cutoff"]:
        tg_app.add_handler(CommandHandler(param, cmd_set_param))
    tg_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_option_input))

    scheduler = AsyncIOScheduler(timezone=IST)
    scheduler.add_job(bootstrap_session, "cron", day_of_week="mon-fri", hour=8, minute=45)
    scheduler.start()

    await bootstrap_session()
    asyncio.create_task(ws_client.run_forever())

    await tg_app.initialize()
    await tg_app.start()
    await tg_app.updater.start_polling()

    # Clear all registered Telegram "/" menu commands across scopes
    await tg_app.bot.delete_my_commands()

    # Send online status + full command guide
    await send_tg("🟢 **Flattrade Scalper Online**\n\n" + build_detailed_guide())

    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
