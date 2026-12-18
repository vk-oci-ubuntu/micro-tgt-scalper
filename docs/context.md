markdown
# Flattrade Micro-Scalper (`mini-no-nonsense-trader`) — Complete Context Handoff

## 1. Executive Summary & Current Status
* **System Purpose:** Headless, single-process `asyncio` Python options micro-scalper connected to **Flattrade Pi API v2.0** (`piconnect.flattrade.in/PiConnectAPI/`) and controlled 100% via **Telegram** (`@Flattrade65920_bot`).
* **Deployment Status:** Live and running in Docker (`flattrade-scalper`) on your Ubuntu server (`vivek-dev-server`), with SQLite WAL persistence (`./data/trades.db`), FY 2026–27 NSE statutory tax calculation, Fixed-Target scalping mode, and `/trail` breakeven + tick-by-tick trailing stop-loss mode.
* **Pending Security Action:** Revoke/regenerate the Telegram bot token in `@BotFather` (`/revoke`) and update `TELEGRAM_BOT_TOKEN` in `/home/ubuntu/keys/.env` because the token appeared in terminal logs during setup.

---

## 2. Server Environment & File Paths
* **Host OS:** Ubuntu 24.04 (`vivek-dev-server`), Timezone locked to `Asia/Kolkata` (IST).
* **Project Root:** `/home/ubuntu/virtual_vs_code/books-and-some-data/mini-no-nonsense-trader`
* **External Secrets File:** `/home/ubuntu/keys/.env` (no quotes around values, LF line endings)
  * `USER_ID` (e.g., `FZ65920`)
  * `PASSWORD`, `TOTP_SECRET`, `API_KEY`, `API_SECRET`
  * `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`
  * `AUTH_BASE_URL=https://flattrade.in`
  * `PI_HOST=https://flattrade.in`
  * `PI_WEBSOCKET=wss://piconnect.flattrade.in/PiConnectWSAPI/`
* **Persistent Volume:** `./data:/app/data` -> stores `/app/data/trades.db` (SQLite WAL database).

---

## 3. Project Structure & Module Responsibilities
```text
mini-no-nonsense-trader/
├── dockerfile                  # Python 3.12-slim, TZ=Asia/Kolkata, CMD ["python", "-m", "app.telegram_bot"]
├── docker-compose.yml          # env_file: /home/ubuntu/keys/.env, volumes: ./data:/app/data, restart: unless-stopped
├── requirements.txt            # httpx, pyotp, websockets, python-telegram-bot, pydantic-settings, apscheduler
├── data/
│   └── trades.db               # SQLite (WAL mode) persistent trade ledger with itemized NSE statutory taxes
└── app/
    ├── __init__.py             # Empty package marker
    ├── config.py               # Pydantic Settings (auto-strips whitespace/quotes) + ScalperConfig + BotState
    ├── auth.py                 # Automated TOTP + SHA256 OAuth flow + UserDetails Pi session activation
    ├── scrip_master.py         # Live SearchScrip resolver ("nifty 29dec 26400 ce" -> NIFTY29DEC26C26400)
    ├── broker.py               # Persistent httpx keep-alive connection pool for GetQuotes, PlaceOrder, ModifyOrder, CancelOrder, OrderBook
    ├── ws_feed.py              # Concurrent 200ms market-data & 250ms order-status asyncio tasks + IPv4 WS client
    ├── engine.py               # Deterministic FSM handling both Fixed-Target & Trailing SL loops
    ├── charges.py              # FY 2026-27 NSE Options statutory tax & net INR P&L calculator
    ├── journal.py              # SQLite WAL trade logger, SQL aggregator (/report), & in-memory CSV exporter
    └── telegram_bot.py         # Telegram command handlers, startup guide, delete_my_commands(), 08:45 AM cron login
Use code with caution.

4. Trading Modes & Execution State Machine (app/engine.py)


Finite State Machine States

• IDLE -> PLACING_ENTRY -> WAITING_ENTRY -> IN_POSITION -> EXITING_TARGET (or ModifyOrder trail) -> repeats PLACING_ENTRY on win, or halts to IDLE on loss/breakeven.

Mode A: Fixed-Target Mode (Send plain text: nifty 29dec 26400 ce)

1. Resolves contract token, tsym, lot size (65 for Nifty), and tick size (0.05) via SearchScrip.
2. Fetches live LTP and places Limit Buy (LMT) at LTP - entry_offset (0.05 below LTP).
3. If entry remains unfilled past entry_timeout_sec (15s), cancels and re-quotes at fresh LTP - entry_offset.
4. Once entry fills (COMPLETE), immediately places exchange SL-LMT at entry_price - sl_points (1.00 below entry, limit 2 ticks below trigger).
5. Watches live LTP: when LTP >= target_price (ref_price + 0.50), cancels exchange SL-LMT first, then exits via Marketable Limit Sell (LMT at max(tick_size, ltp - 0.50)).
6. Computes post-tax Net INR P&L (app/charges.py), writes row to SQLite (app/journal.py), sends non-blocking Telegram alert (_notify_async), and repeats next entry automatically.
7. Stop-on-Loss Rule: If exchange SL-LMT fills (COMPLETE), logs loss to SQLite, sends post-tax loss receipt, and halts to IDLE.

Mode B: Breakeven + Tick-by-Tick Trailing Stop-Loss (/trail nifty 29dec 26400 ce)

1. Places Limit Buy (LTP - 0.05) and initial exchange SL-LMT (entry_price - 1.00) identically to Mode A.
2. Breakeven Activation: Once LTP >= entry_price + trail_trigger (+0.50 pts), does not sell; calls ModifyOrder to raise exchange SL-LMT to entry_price (breakeven) and locks peak_ltp = ltp.
3. Tick-by-Tick Trailing: For every 0.05 tick LTP moves above peak_ltp, calls ModifyOrder to move exchange SL-LMT upward by the exact tick gain (new_sl = min(old_sl + gain, ltp - tick_size)).
4. Post-Exit Rule: If trailing SL fills above entry_price (exit_price > entry_price), logs TRAIL_SL_WIN, sends profit receipt, and repeats next trail entry; if it exits at breakeven or initial SL (<= entry_price), logs exit and halts to IDLE.

## 5. Telegram Commands & Dynamic Configuration (`app/telegram_bot.py`)

* **Telegram `/` Menu:** Cleared on startup via `await tg_app.bot.delete_my_commands()`; full plain-English usage guide is sent automatically on boot and via `/help` or `/start`.
* **Execution Commands:**
  * `nifty 29dec 26400 ce` — Start Fixed-Target scalping loop.
  * `/trail nifty 29dec 26400 ce` — Start Breakeven + Tick-by-Tick Trailing SL scalping loop.
  * `/stop` — Cancel any pending entry/SL orders and halt loop to `IDLE`.
* **Runtime Configuration Commands (Modifiable Live):**
  * `/lots <int>` — Lots per trade (default `1`).
  * `/offset <float>` — Entry limit discount below LTP (default `0.05`).
  * `/sl <float>` — Initial stop-loss distance in points (default `1.00`).
  * `/target <float>` — Fixed target distance in points (default `0.50`).
  * `/ref <ltp|fill>` — Reference price for target/trigger (`ltp` = pre-entry LTP, `fill` = actual buy fill; default `ltp`).
  * `/timeout <sec>` — Cancel & re-quote unfilled limit buy after X seconds (default `15`).
  * `/cutoff <HH:MM>` — Mandatory intraday auto-halt time in IST (default `15:15`).
* **Monitoring & Admin Commands:**
  * `/status` — Show live state (`IDLE`, `WAITING_ENTRY`, `IN_POSITION`), mode (`FIXED`/`TRAIL`), LTP, SL, Target, and session post-tax INR P&L.
  * `/report` — Query SQLite (`trades.db`) for Today & All-Time Gross, Statutory Taxes, and Net INR P&L, plus attach a fresh `trades.csv` download.
  * `/login` — Manually refresh daily Flattrade `jKey` session (also runs automatically Mon–Fri at `08:45 AM IST` via `AsyncIOScheduler`).

---

## 6. FY 2026–27 NSE Options Statutory Tax Formula (`app/charges.py`)
Computed automatically on every closed trade (`entry_price`, `exit_price`, `qty`):
* **Brokerage:** `₹0.00` (Flattrade zero-brokerage plan).
* **STT (Securities Transaction Tax):** `0.15%` on sell-side turnover (`round(sell_val * 0.0015)` — rounded to nearest integer rupee per NSE contract note rules).
* **NSE Exchange Transaction Charges:** `0.03553%` on total turnover (`buy_val + sell_val`).
* **SEBI Turnover Fee + NSE IPFT:** `0.0006%` (`0.0001%` SEBI + `0.0005%` IPFT) on total turnover.
* **Stamp Duty:** `0.003%` on buy-side turnover only.
* **GST:** `18%` on `(Brokerage + Exchange Txn + SEBI + IPFT)`.
* **Breakeven Note:** For 1 lot of Nifty (`65` qty) around `₹29`, statutory taxes cost ~`₹3.60` per round trip (~`0.055` pts, just over 1 tick), so a `+0.50` pt (`+₹32.50` gross) scalp nets ~`+₹28.90` after all taxes.

---

## 7. Critical Technical Quirks Resolved (Do Not Regress)
1. **Flattrade Automated OAuth Flow (`app/auth.py`):**
   * Must follow exact 5-step sequence with browser `User-Agent`/`Origin`/`Referer` headers:
     1) `GET https://flattrade.in{API_KEY}`
     2) `POST https://flattrade.in` with `{"app_key": API_KEY}` -> returns plain-text `sid`
     3) `GET https://flattrade.in{API_KEY}&sid={sid}`
     4) `POST https://flattrade.in` with SHA-256 password + `pyotp` TOTP -> returns `RedirectURL` with `code`
     5) `POST https://flattrade.in` with `sha256(API_KEY + code + API_SECRET)` -> returns `jKey`
   * Immediately call `POST {PI_HOST}/UserDetails` (`verify_pi_session()`) so Flattrade's OMS activates `jKey`.
2. **Raw Unencoded `jData` Payload (`app/broker.py`):**
   * Flattrade Pi endpoints (`GetQuotes`, `SearchScrip`, `PlaceOrder`, `ModifyOrder`, `CancelOrder`, `OrderBook`) require raw `jData={...}&jKey=...` with `Content-Type: application/json`. Never URL-encode `jData` (causes `"Invalid Input : jData is not valid json object"`).
3. **NSE Option `MKT` Orders Rejected:**
   * NSE rejects `prctyp="MKT"` on index options. Always exit positions via **Marketable Limit Sell (`prctyp="LMT"` at `max(tick_size, ltp - 0.50)`)**.
4. **Concurrent `asyncio` Architecture (Instead of OS Threads):**
   * `broker.py` maintains a persistent `httpx.AsyncClient` keep-alive connection pool (~25–35 ms latency).
   * `ws_feed.py` runs `_market_data_task` (`200 ms` `GetQuotes` loop) and `_order_status_task` (`250 ms` `OrderBook` loop) as separate concurrent `asyncio` tasks (bypassing Flattrade's `PiConnectWSAPI` static-IP `ck: NOT_OK` quirk seamlessly).
   * `engine.py` dispatches Telegram alerts via non-blocking `_notify_async` (`asyncio.create_task`) so order placement never waits on Telegram HTTP latency.
5. **Single Bot Instance Rule:**
   * Only one container/process may poll `getUpdates` for the Telegram bot token (`409 Conflict` if a second instance runs).

---

## 8. Daily Server Operations Cheat Sheet
```bash
cd ~/virtual_vs_code/books-and-some-data/mini-no-nonsense-trader

# View live logs
docker logs -f flattrade-scalper

# Rebuild & restart after code edits
docker compose up -d --build

# Inspect SQLite trade journal directly on host
sqlite3 -header -column data/trades.db "SELECT id, timestamp_ist, symbol, entry_price, exit_price, gross_inr, total_taxes_inr, net_inr, exit_reason FROM trades ORDER BY id DESC LIMIT 10;"
Use code with caution.

9. Planned Next Enhancements (Resume Here Tomorrow)

1. Emergency /kill Command: One-tap panic command that cancels all open orders, fetches live LTP, immediately flattens any open position via marketable limit sell (LMT at max(tick_size, ltp - 1.00)), logs the exit to SQLite, and halts to IDLE.
2. /trailtrigger <float> & /trailstep <float> Commands: Make the +0.50 trail activation threshold and 0.05 step size configurable live from Telegram.
3. Top-of-Book Bid/Ask Pricing (bp1/sp1): Read bp1 (Best Bid) and sp1 (Best Ask) from GetQuotes for smarter limit entries and guaranteed instant marketable exits during fast spikes.
4. Daily Max-Loss Circuit Breaker (/maxloss <inr>): Query today's cumulative net_inr from trades.db before every entry and auto-halt for the day if losses reach the configured INR threshold.

----------------------------------------------------------------------------------------------------------------
markdown
# Flattrade Micro-Scalper (`mini-no-nonsense-trader`) — Complete System Documentation & Context Handoff

## 1. Executive Summary & Current Status
* **System Purpose:** Headless, single-process `asyncio` Python options micro-scalper connected to **Flattrade Pi API v2.0** (`https://flattrade.in`) and controlled 100% via **Telegram** (`@Flattrade65920_bot`).
* **Deployment Status:** Live and running in Docker (`flattrade-scalper`) on your Ubuntu server (`vivek-dev-server`), featuring:
  * **Fixed-Target Scalping Mode** (auto-repeats until a Stop-Loss hits).
  * **Trailing Stop-Loss Mode (`/trail`)** (moves SL to breakeven at `+0.50` pts, then trails tick-by-tick by `0.05` pts).
  * **Post-Tax Net INR P&L Calculation** using FY 2026–27 NSE Options statutory charge rates.
  * **Persistent SQLite WAL Trade Journal (`./data/trades.db`)** with on-demand CSV export (`/report`).
  * **Low-Latency Concurrent `asyncio` Architecture** (persistent HTTP keep-alive connection pool + separate `200 ms` market-data and `250 ms` order-status tasks + fire-and-forget Telegram alerts).
* **Pending Security Action:** Revoke/regenerate the Telegram bot token in `@BotFather` (`/revoke`) and update `TELEGRAM_BOT_TOKEN` in `/home/ubuntu/keys/.env` because the token appeared in terminal logs during setup.

---

## 2. Server Environment & File Paths
* **Host OS:** Ubuntu 24.04 (`vivek-dev-server`), Timezone locked to `Asia/Kolkata` (IST).
* **Project Root:** `/home/ubuntu/virtual_vs_code/books-and-some-data/mini-no-nonsense-trader`
* **External Secrets File:** `/home/ubuntu/keys/.env` (no quotes around values, LF line endings)
  * `USER_ID` (e.g., `FZ65920`)
  * `PASSWORD`, `TOTP_SECRET`, `API_KEY`, `API_SECRET`
  * `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`
  * `AUTH_BASE_URL=https://flattrade.in`
  * `PI_HOST=https://flattrade.in`
  * `PI_WEBSOCKET=wss://piconnect.flattrade.in/PiConnectWSAPI/`
* **Persistent Volume:** `./data:/app/data` -> stores `/app/data/trades.db` (SQLite WAL database).

---

## 3. Project Structure & Module Responsibilities
```text
mini-no-nonsense-trader/
├── dockerfile                  # Python 3.12-slim, TZ=Asia/Kolkata, CMD ["python", "-m", "app.telegram_bot"]
├── docker-compose.yml          # env_file: /home/ubuntu/keys/.env, volumes: ./data:/app/data, restart: unless-stopped
├── requirements.txt            # httpx, pyotp, websockets, python-telegram-bot, pydantic-settings, apscheduler
├── data/
│   └── trades.db               # SQLite (WAL mode) persistent trade ledger with itemized NSE statutory taxes
└── app/
    ├── __init__.py             # Empty package marker
    ├── config.py               # Pydantic Settings (auto-strips whitespace/quotes) + ScalperConfig + BotState
    ├── auth.py                 # Automated TOTP + SHA256 OAuth flow + UserDetails Pi session activation
    ├── scrip_master.py         # Live SearchScrip resolver ("nifty 29dec 26400 ce" -> NIFTY29DEC26C26400)
    ├── broker.py               # Persistent httpx keep-alive connection pool for GetQuotes, PlaceOrder, ModifyOrder, CancelOrder, OrderBook
    ├── ws_feed.py              # Concurrent 200ms market-data & 250ms order-status asyncio tasks + IPv4 WS client
    ├── engine.py               # Deterministic FSM handling both Fixed-Target & Trailing SL loops
    ├── charges.py              # FY 2026-27 NSE Options statutory tax & net INR P&L calculator
    ├── journal.py              # SQLite WAL trade logger, SQL aggregator (/report), & in-memory CSV exporter
    └── telegram_bot.py         # Telegram command handlers, startup guide, delete_my_commands(), 08:45 AM cron login
Use code with caution.

4. Trading Modes & Execution State Machine (app/engine.py)


Finite State Machine States

IDLE -> PLACING_ENTRY -> WAITING_ENTRY -> IN_POSITION -> EXITING_TARGET (or ModifyOrder trail) -> repeats PLACING_ENTRY on win, or halts to IDLE on loss/breakeven.

Mode A: Fixed-Target Mode (Send plain text: nifty 29dec 26400 ce)

1. Resolves contract token, tsym, lot size (65 for Nifty), and tick size (0.05) via SearchScrip.
2. Fetches live LTP and places Limit Buy (LMT) at LTP - entry_offset (0.05 below LTP).
3. If entry remains unfilled past entry_timeout_sec (15s), cancels and re-quotes at fresh LTP - entry_offset.
4. Once entry fills (COMPLETE), immediately places exchange SL-LMT at entry_price - sl_points (1.00 below entry, limit 2 ticks below trigger).
5. Watches live LTP: when LTP >= target_price (ref_price + 0.50), cancels exchange SL-LMT first, then exits via Marketable Limit Sell (LMT at max(tick_size, ltp - 0.50)).
6. Computes post-tax Net INR P&L (app/charges.py), writes row to SQLite (app/journal.py), sends non-blocking Telegram alert (_notify_async), and repeats next entry automatically.
7. Stop-on-Loss Rule: If exchange SL-LMT fills (COMPLETE), logs loss to SQLite, sends post-tax loss receipt, and halts to IDLE.

Mode B: Breakeven + Tick-by-Tick Trailing Stop-Loss (/trail nifty 29dec 26400 ce)

1. Places Limit Buy (LTP - 0.05) and initial exchange SL-LMT (entry_price - 1.00) identically to Mode A.
2. Breakeven Activation: Once LTP >= entry_price + trail_trigger (+0.50 pts), does not sell; calls ModifyOrder to raise exchange SL-LMT to entry_price (breakeven) and locks peak_ltp = ltp.
3. Tick-by-Tick Trailing: For every 0.05 tick LTP moves above peak_ltp, calls ModifyOrder to move exchange SL-LMT upward by the exact tick gain (new_sl = min(old_sl + gain, ltp - tick_size)).
4. Post-Exit Rule: If trailing SL fills above entry_price (exit_price > entry_price), logs TRAIL_SL_WIN, sends profit receipt, and repeats next trail entry; if it exits at breakeven or initial SL (<= entry_price), logs exit and halts to IDLE.

5. Telegram Commands & Dynamic Configuration (app/telegram_bot.py)

• Telegram / Menu: Cleared on startup via await tg_app.bot.delete_my_commands(); full plain-English usage guide is sent automatically on boot and via /help or /start.
• Execution Commands:
	• nifty 29dec 26400 ce — Start Fixed-Target scalping loop.
	• /trail nifty 29dec 26400 ce — Start Breakeven + Tick-by-Tick Trailing SL scalping loop.
	• /stop — Cancel any pending entry/SL orders and halt loop to IDLE.
• Runtime Configuration Commands (Modifiable Live):
	• /lots <int> — Lots per trade (default 1).
	• /offset <float> — Entry limit discount below LTP (default 0.05).
	• /sl <float> — Initial stop-loss distance in points (default 1.00).
	• /target <float> — Fixed target distance in points (default 0.50).
	• /ref <ltp|fill> — Reference price for target/trigger (ltp = pre-entry LTP, fill = actual buy fill; default ltp).
	• /timeout <sec> — Cancel & re-quote unfilled limit buy after X seconds (default 15).
	• /cutoff <HH:MM> — Mandatory intraday auto-halt time in IST (default 15:15).
• Monitoring & Admin Commands:
	• /status — Show live state (IDLE, WAITING_ENTRY, IN_POSITION), mode (FIXED/TRAIL), LTP, SL, Target, and session post-tax INR P&L.
	• /report — Query SQLite (trades.db) for Today & All-Time Gross, Statutory Taxes, and Net INR P&L, plus attach a fresh trades.csv download.
	• /login — Manually refresh daily Flattrade jKey session (also runs automatically Mon–Fri at 08:45 AM IST via AsyncIOScheduler).

6. FY 2026–27 NSE Options Statutory Tax Formula (app/charges.py)

Computed automatically on every closed trade (entry_price, exit_price, qty):
• Brokerage: ₹0.00 (Flattrade zero-brokerage plan).
• STT (Securities Transaction Tax): 0.15% on sell-side turnover (round(sell_val * 0.0015) — rounded to nearest integer rupee per NSE contract note rules).
• NSE Exchange Transaction Charges: 0.03553% on total turnover (buy_val + sell_val).
• SEBI Turnover Fee + NSE IPFT: 0.0006% (0.0001% SEBI + 0.0005% IPFT) on total turnover.
• Stamp Duty: 0.003% on buy-side turnover only.
• GST: 18% on (Brokerage + Exchange Txn + SEBI + IPFT).
• Breakeven Note: For 1 lot of Nifty (65 qty) around ₹29, statutory taxes cost ~₹3.60 per round trip (~0.055 pts, just over 1 tick), so a +0.50 pt (+₹32.50 gross) scalp nets ~+₹28.90 after all taxes.

7. Critical Technical Quirks Resolved (Do Not Regress)

1. Flattrade Automated OAuth Flow (app/auth.py):
	• Must follow exact 5-step sequence with browser User-Agent/Origin/Referer headers:
		1. GET https://flattrade.in{API_KEY}
		2. POST https://flattrade.in with {"app_key": API_KEY} -> returns plain-text sid
		3. GET https://flattrade.in{API_KEY}&sid={sid}
		4. POST https://flattrade.in with SHA-256 password + pyotp TOTP -> returns RedirectURL with code
		5. POST https://flattrade.in with sha256(API_KEY + code + API_SECRET) -> returns jKey
	• Immediately call POST {PI_HOST}/UserDetails (verify_pi_session()) so Flattrade's OMS activates jKey.
2. Raw Unencoded jData Payload (app/broker.py):
	• Flattrade Pi endpoints (GetQuotes, SearchScrip, PlaceOrder, ModifyOrder, CancelOrder, OrderBook) require raw jData={...}&jKey=... with Content-Type: application/json. Never URL-encode jData (causes "Invalid Input : jData is not valid json object").
3. NSE Option MKT Orders Rejected:
	• NSE rejects prctyp="MKT" on index options. Always exit positions via Marketable Limit Sell (prctyp="LMT" at max(tick_size, ltp - 0.50)).
4. Concurrent asyncio Architecture (Instead of OS Threads):
	• broker.py maintains a persistent httpx.AsyncClient keep-alive connection pool (~25–35 ms latency).
	• ws_feed.py runs _market_data_task (200 ms GetQuotes loop) and _order_status_task (250 ms OrderBook loop) as separate concurrent asyncio tasks (bypassing Flattrade's PiConnectWSAPI static-IP ck: NOT_OK quirk seamlessly).
	• engine.py dispatches Telegram alerts via non-blocking _notify_async (asyncio.create_task) so order placement never waits on Telegram HTTP latency.
5. Single Bot Instance Rule:
	• Only one container/process may poll getUpdates for the Telegram bot token (409 Conflict if a second instance runs).

8. Daily Server Operations Cheat Sheet

bash
cd ~/virtual_vs_code/books-and-some-data/mini-no-nonsense-trader

# View live logs
docker logs -f flattrade-scalper

# Rebuild & restart after code edits
docker compose up -d --build

# Inspect SQLite trade journal directly on host
sqlite3 -header -column data/trades.db "SELECT id, timestamp_ist, symbol, entry_price, exit_price, gross_inr, total_taxes_inr, net_inr, exit_reason FROM trades ORDER BY id DESC LIMIT 10;"
Use code with caution.

9. Planned Next Enhancements (Resume Here)

1. Emergency /kill Command: One-tap panic command that cancels all open orders, fetches live LTP, immediately flattens any open position via marketable limit sell (LMT at max(tick_size, ltp - 1.00)), logs the exit to SQLite, and halts to IDLE.
2. /trailtrigger <float> & /trailstep <float> Commands: Make the +0.50 trail activation threshold and 0.05 step size configurable live from Telegram.
3. Top-of-Book Bid/Ask Pricing (bp1/sp1): Read bp1 (Best Bid) and sp1 (Best Ask) from GetQuotes for smarter limit entries and guaranteed instant marketable exits during fast spikes.
4. Daily Max-Loss Circuit Breaker (/maxloss <inr>): Query today's cumulative net_inr from trades.db before every entry and auto-halt for the day if losses reach the configured INR threshold.

