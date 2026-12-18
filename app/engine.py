import asyncio
import logging
from datetime import datetime
from zoneinfo import ZoneInfo
from app.config import bot_state
from app.broker import get_ltp, place_order, modify_order, cancel_order, get_order_status, round_tick
from app.charges import calculate_nse_option_pnl
from app.journal import log_trade_to_db

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")

class ScalpEngine:
    def __init__(self, notify_fn, ws_client):
        self.notify = notify_fn
        self.ws = ws_client
        self._lock = asyncio.Lock()
        self._entry_placed_at: float = 0.0
        self._last_sl_mod_at: float = 0.0

    def _notify_async(self, text: str):
        asyncio.create_task(self.notify(text))

    async def start_scalping(self, inst: dict, trail_mode: bool = False):
        async with self._lock:
            bot_state.active_symbol = inst["tsym"]
            bot_state.active_token = inst["token"]
            bot_state.lot_size = inst["lotsize"]
            bot_state.config.tick_size = inst["ticksize"]
            bot_state.trail_mode = trail_mode
            bot_state.trail_activated = False
            bot_state.peak_ltp = 0.0
            bot_state.trades_won = 0
            bot_state.session_points = 0.0
            bot_state.session_gross_inr = 0.0
            bot_state.session_taxes_inr = 0.0
            bot_state.session_net_inr = 0.0
            bot_state.running = True
            bot_state.state = "PLACING_ENTRY"

        await self.ws.subscribe(bot_state.exchange, bot_state.active_token)
        await self._execute_next_entry()

    async def stop_scalping(self, reason: str = "Stopped by user"):
        async with self._lock:
            was_active = bot_state.running
            bot_state.running = False
            bot_state.state = "IDLE"
            bot_state.trail_activated = False

            if bot_state.entry_order_id:
                await cancel_order(bot_state.entry_order_id)
                bot_state.entry_order_id = None

            if bot_state.sl_order_id:
                await cancel_order(bot_state.sl_order_id)
                bot_state.sl_order_id = None

        await self.ws.unsubscribe()
        if was_active:
            self._notify_async(
                f"🛑 **SCALPER HALTED**\n"
                f"Reason: {reason}\n"
                f"Wins: `{bot_state.trades_won}` | Gross: `{bot_state.session_points:+.2f}` pts (`₹{bot_state.session_gross_inr:+.2f}`)\n"
                f"Taxes: `-₹{bot_state.session_taxes_inr:.2f}` | 💵 **Session Net: `₹{bot_state.session_net_inr:+.2f}`**\n"
                f"Waiting for next option input..."
            )

    async def _execute_next_entry(self):
        if not bot_state.running:
            return

        now_ist = datetime.now(IST).strftime("%H:%M")
        if now_ist >= bot_state.config.square_off_time:
            await self.stop_scalping(f"Reached intraday cutoff ({bot_state.config.square_off_time} IST)")
            return

        cfg = bot_state.config
        ltp = await get_ltp(bot_state.exchange, bot_state.active_token)
        bot_state.current_ltp = ltp
        bot_state.trail_activated = False
        bot_state.peak_ltp = 0.0

        buy_price = round_tick(ltp - cfg.entry_offset, cfg.tick_size)
        sl_price = round_tick(buy_price - cfg.sl_points, cfg.tick_size)
        ref_price = ltp if cfg.target_from_ltp else buy_price
        target_price = round_tick(ref_price + (cfg.trail_trigger if bot_state.trail_mode else cfg.target_points), cfg.tick_size)

        qty = cfg.lots * bot_state.lot_size
        mode_tag = "🧲 **TRAIL MODE**" if bot_state.trail_mode else "🎯 **FIXED TARGET MODE**"
        goal_label = f"Trail Trigger: `{target_price:.2f}` (+{cfg.trail_trigger:.2f} -> Breakeven)" if bot_state.trail_mode else f"Target: `{target_price:.2f}` (+{cfg.target_points:.2f})"

        self._notify_async(
            f"{mode_tag}\n"
            f"📊 **{bot_state.active_symbol}** --> `{ltp:.2f}`\n"
            f"Placing Buy: `{buy_price:.2f}` | Qty: `{qty}` ({cfg.lots} lot)\n"
            f"Initial SL: `{sl_price:.2f}` (-{cfg.sl_points:.2f}) | {goal_label}"
        )

        order_id = await place_order(
            exchange=bot_state.exchange,
            tsym=bot_state.active_symbol,
            qty=qty,
            side="B",
            order_type="LMT",
            price=buy_price,
            remarks="SCALP_ENTRY"
        )

        bot_state.entry_order_id = order_id
        bot_state.sl_price = sl_price
        bot_state.target_price = target_price
        bot_state.state = "WAITING_ENTRY"
        self._entry_placed_at = asyncio.get_event_loop().time()

    async def on_order_update(self, msg: dict):
        if not bot_state.running:
            return

        try:
            ord_id = str(msg.get("norenordno", ""))
            status = msg.get("status", "").upper()

            # 1. Entry Limit Order Filled
            if bot_state.state == "WAITING_ENTRY" and ord_id == bot_state.entry_order_id:
                if status == "COMPLETE":
                    async with self._lock:
                        fill_price = float(msg.get("flprc") or msg.get("avgprc") or msg.get("prc") or bot_state.current_ltp)
                        bot_state.entry_price = fill_price
                        bot_state.entry_order_id = None
                        bot_state.trail_activated = False
                        bot_state.peak_ltp = fill_price

                        cfg = bot_state.config
                        bot_state.sl_price = round_tick(fill_price - cfg.sl_points, cfg.tick_size)
                        if not cfg.target_from_ltp:
                            trig = cfg.trail_trigger if bot_state.trail_mode else cfg.target_points
                            bot_state.target_price = round_tick(fill_price + trig, cfg.tick_size)

                        sl_trigger = bot_state.sl_price
                        sl_limit = round_tick(sl_trigger - (cfg.tick_size * 2), cfg.tick_size)
                        qty = cfg.lots * bot_state.lot_size

                        sl_ord_id = await place_order(
                            exchange=bot_state.exchange,
                            tsym=bot_state.active_symbol,
                            qty=qty,
                            side="S",
                            order_type="SL-LMT",
                            price=sl_limit,
                            trigger_price=sl_trigger,
                            remarks="SCALP_SL"
                        )
                        bot_state.sl_order_id = sl_ord_id
                        bot_state.state = "IN_POSITION"

                    watch_txt = f"🧲 Trail Trigger @ `{bot_state.target_price:.2f}`" if bot_state.trail_mode else f"🎯 Target Watching @ `{bot_state.target_price:.2f}`"
                    self._notify_async(
                        f"✅ **BOUGHT** `{bot_state.active_symbol}` @ `{fill_price:.2f}`\n"
                        f"🛡 Exchange SL Active @ `{bot_state.sl_price:.2f}`\n"
                        f"{watch_txt}"
                    )

                elif status in ("REJECTED", "CANCELLED"):
                    await self.stop_scalping(f"Entry order {status}: {msg.get('rejreason', '')}")

            # 2. Stop-Loss Order Filled (Handles both Fixed SL and Trailing SL exits)
            elif bot_state.state == "IN_POSITION" and ord_id == bot_state.sl_order_id:
                if status == "COMPLETE":
                    exit_price = float(msg.get("flprc") or msg.get("avgprc") or bot_state.sl_price)
                    qty = bot_state.config.lots * bot_state.lot_size
                    pnl = calculate_nse_option_pnl(bot_state.entry_price, exit_price, qty)

                    bot_state.session_points = round(bot_state.session_points + pnl.gross_points, 2)
                    bot_state.session_gross_inr = round(bot_state.session_gross_inr + pnl.gross_inr, 2)
                    bot_state.session_taxes_inr = round(bot_state.session_taxes_inr + pnl.total_taxes_inr, 2)
                    bot_state.session_net_inr = round(bot_state.session_net_inr + pnl.net_inr, 2)
                    bot_state.sl_order_id = None

                    is_profitable_trail = bot_state.trail_mode and exit_price > bot_state.entry_price
                    reason_tag = "TRAIL_SL_WIN" if is_profitable_trail else ("TRAIL_SL_EXIT" if bot_state.trail_mode else "STOP_LOSS")
                    log_trade_to_db(bot_state.active_symbol, pnl, reason_tag)

                    if is_profitable_trail:
                        bot_state.trades_won += 1
                        self._notify_async(
                            f"🧲💰 **TRAILING SL BOOKED PROFIT**\n"
                            f"Entry: `{pnl.entry_price:.2f}` -> Trail Exit: `{pnl.exit_price:.2f}` (`{pnl.gross_points:+.2f}` pts)\n"
                            f"Gross: `₹{pnl.gross_inr:+.2f}` | Taxes: `-₹{pnl.total_taxes_inr:.2f}`\n"
                            f"💵 **Net Trade P&L: `₹{pnl.net_inr:+.2f}` (`{pnl.net_points:+.2f}` net pts)**\n"
                            f"📈 Session Net: `₹{bot_state.session_net_inr:+.2f}` (Wins: `{bot_state.trades_won}`)\n"
                            f"🔄 Repeating next trail entry..."
                        )
                        bot_state.state = "PLACING_ENTRY"
                        await self._execute_next_entry()
                    else:
                        header = "🧲🛑 **TRAILING SL HIT (Breakeven/Loss)**" if bot_state.trail_mode else "💥 **STOP-LOSS HIT**"
                        self._notify_async(
                            f"{header} `{bot_state.active_symbol}`\n"
                            f"Entry: `{pnl.entry_price:.2f}` -> Exit: `{pnl.exit_price:.2f}` (`{pnl.gross_points:+.2f}` pts)\n"
                            f"Gross: `₹{pnl.gross_inr:+.2f}` | Taxes: `-₹{pnl.total_taxes_inr:.2f}` (STT `₹{pnl.stt:.0f}`)\n"
                            f"💸 **Net Trade P&L: `₹{pnl.net_inr:+.2f}` (`{pnl.net_points:+.2f}` net pts)**\n"
                            f"Halting loop as configured."
                        )
                        await self.stop_scalping("Stop-Loss hit (Non-profitable trade)")
        except Exception as e:
            logger.exception("Error in on_order_update")
            self._notify_async(f"⚠️ **Order Error:** `{e}`")
            await self.stop_scalping(f"Order error: {e}")

    async def on_tick(self, ltp: float):
        if not bot_state.running:
            return

        try:
            # Re-quote entry if unfilled past entry_timeout_sec
            if bot_state.state == "WAITING_ENTRY" and bot_state.entry_order_id:
                elapsed = asyncio.get_event_loop().time() - self._entry_placed_at
                if elapsed >= bot_state.config.entry_timeout_sec:
                    async with self._lock:
                        if bot_state.state == "WAITING_ENTRY" and bot_state.entry_order_id:
                            await cancel_order(bot_state.entry_order_id)
                            bot_state.entry_order_id = None
                            bot_state.state = "PLACING_ENTRY"
                    await self._execute_next_entry()
                    return

            if bot_state.state != "IN_POSITION":
                return

            # =========================================================
            # BRANCH A: TRAILING STOP-LOSS MODE (/trail <option>)
            # =========================================================
            if bot_state.trail_mode:
                cfg = bot_state.config
                async with self._lock:
                    if bot_state.state != "IN_POSITION" or not bot_state.sl_order_id:
                        return

                    # Step 1: Activate breakeven SL once LTP reaches trigger (+0.50 pts)
                    if not bot_state.trail_activated and ltp >= bot_state.target_price:
                        new_sl = round_tick(bot_state.entry_price, cfg.tick_size)
                        new_sl_limit = round_tick(new_sl - (cfg.tick_size * 2), cfg.tick_size)
                        qty = cfg.lots * bot_state.lot_size

                        await modify_order(
                            order_id=bot_state.sl_order_id,
                            exchange=bot_state.exchange,
                            tsym=bot_state.active_symbol,
                            qty=qty,
                            order_type="SL-LMT",
                            price=new_sl_limit,
                            trigger_price=new_sl
                        )
                        bot_state.trail_activated = True
                        bot_state.sl_price = new_sl
                        bot_state.peak_ltp = ltp
                        self._last_sl_mod_at = asyncio.get_event_loop().time()

                        self._notify_async(
                            f"🧲 **TRAIL ACTIVATED** (`LTP {ltp:.2f}` >= `{bot_state.target_price:.2f}`)\n"
                            f"🛡 SL moved to Breakeven: `{bot_state.sl_price:.2f}`\n"
                            f"📈 Trailing `{cfg.trail_step:.2f}` tick for every `{cfg.trail_step:.2f}` up!"
                        )
                        return

                    # Step 2: Trail SL upward by exact tick increments as LTP makes new highs
                    if bot_state.trail_activated and ltp > bot_state.peak_ltp:
                        gain = round_tick(ltp - bot_state.peak_ltp, cfg.tick_size)
                        if gain >= cfg.trail_step:
                            new_sl = round_tick(bot_state.sl_price + gain, cfg.tick_size)
                            # Keep SL at least 1 tick below live LTP so ModifyOrder isn't rejected
                            max_allowed_sl = round_tick(ltp - cfg.tick_size, cfg.tick_size)
                            new_sl = min(new_sl, max_allowed_sl)

                            if new_sl > bot_state.sl_price:
                                new_sl_limit = round_tick(new_sl - (cfg.tick_size * 2), cfg.tick_size)
                                qty = cfg.lots * bot_state.lot_size
                                await modify_order(
                                    order_id=bot_state.sl_order_id,
                                    exchange=bot_state.exchange,
                                    tsym=bot_state.active_symbol,
                                    qty=qty,
                                    order_type="SL-LMT",
                                    price=new_sl_limit,
                                    trigger_price=new_sl
                                )
                                bot_state.sl_price = new_sl
                                bot_state.peak_ltp = ltp
                                self._last_sl_mod_at = asyncio.get_event_loop().time()
                                logger.info(f"Trailed SL -> {new_sl:.2f} (Peak LTP={ltp:.2f})")
                return

            # =========================================================
            # BRANCH B: FIXED TARGET MODE (<option>)
            # =========================================================
            if ltp >= bot_state.target_price:
                async with self._lock:
                    if bot_state.state != "IN_POSITION":
                        return
                    bot_state.state = "EXITING_TARGET"

                    if bot_state.sl_order_id:
                        await cancel_order(bot_state.sl_order_id)
                        bot_state.sl_order_id = None

                    qty = bot_state.config.lots * bot_state.lot_size
                    sell_limit_prc = max(
                        bot_state.config.tick_size,
                        round_tick(ltp - 0.50, bot_state.config.tick_size)
                    )
                    exit_ord_id = await place_order(
                        exchange=bot_state.exchange,
                        tsym=bot_state.active_symbol,
                        qty=qty,
                        side="S",
                        order_type="LMT",
                        price=sell_limit_prc,
                        remarks="SCALP_TARGET"
                    )

                await asyncio.sleep(0.5)
                ord_info = await get_order_status(exit_ord_id)
                ord_status = ord_info.get("status", "").upper()

                if ord_status == "REJECTED":
                    raise RuntimeError(f"Target exit rejected: {ord_info.get('rejreason', '')}")

                exit_price = float(ord_info.get("avgprc") or ltp)
                qty = bot_state.config.lots * bot_state.lot_size
                pnl = calculate_nse_option_pnl(bot_state.entry_price, exit_price, qty)

                bot_state.trades_won += 1
                bot_state.session_points = round(bot_state.session_points + pnl.gross_points, 2)
                bot_state.session_gross_inr = round(bot_state.session_gross_inr + pnl.gross_inr, 2)
                bot_state.session_taxes_inr = round(bot_state.session_taxes_inr + pnl.total_taxes_inr, 2)
                bot_state.session_net_inr = round(bot_state.session_net_inr + pnl.net_inr, 2)
                log_trade_to_db(bot_state.active_symbol, pnl, "TARGET")

                self._notify_async(
                    f"💰 **TARGET BOOKED**\n"
                    f"Entry: `{pnl.entry_price:.2f}` -> Exit: `{pnl.exit_price:.2f}` (`{pnl.gross_points:+.2f}` pts)\n"
                    f"Gross: `₹{pnl.gross_inr:+.2f}` | Taxes: `-₹{pnl.total_taxes_inr:.2f}` (`{pnl.tax_points_per_qty:.2f}` pts)\n"
                    f"💵 **Net Trade P&L: `₹{pnl.net_inr:+.2f}` (`{pnl.net_points:+.2f}` net pts)**\n"
                    f"📈 Session Net: `₹{bot_state.session_net_inr:+.2f}` (Wins: `{bot_state.trades_won}` | Taxes: `₹{bot_state.session_taxes_inr:.2f}`)\n"
                    f"🔄 Repeating next entry..."
                )

                bot_state.state = "PLACING_ENTRY"
                await self._execute_next_entry()
        except Exception as e:
            logger.exception("Error in on_tick")
            self._notify_async(f"⚠️ **Execution Error:** `{e}`")
            await self.stop_scalping(f"Execution error: {e}")
